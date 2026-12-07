from __future__ import annotations

import hashlib
import re
import secrets
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.models import AssistantAction, AssistantConversation, Client, ServiceCall
from app.routers.web_rendering import render_template
from app.schemas import ServiceCallQuery, ServiceEventCreate, ServiceTechnicalReportFields
from app.security.auth import _same_origin
from app.services import service_record_service, service_report_service

router = APIRouter(tags=["services"])

SERVICES_PAGE_SIZE = 50
MANUAL_SERVICE_ACTION = "create_manual_service"
FORM_SECURITY_ERROR = "Falha na validação de segurança da solicitação."


@router.get("/web/services", name="web_services")
def services_page(
    request: Request, page: int = Query(default=1, ge=1), db: Session = Depends(get_db),
) -> object:
    total = db.scalar(select(func.count()).select_from(ServiceCall))
    pages = max(1, (total + SERVICES_PAGE_SIZE - 1) // SERVICES_PAGE_SIZE)
    page = min(page, pages)
    calls = service_record_service.list_service_calls(
        db, ServiceCallQuery(limit=SERVICES_PAGE_SIZE), offset=(page - 1) * SERVICES_PAGE_SIZE,
    )
    service_rows = []
    pending_statuses = {"unknown", "pending", "waiting_customer"}
    for call in calls:
        pending_step = next(
            (step for step in call.workflow_steps if step.status in pending_statuses),
            None,
        )
        service_rows.append({
            "call": call,
            "next_step": pending_step,
            "last_event": max(call.events, key=lambda item: (item.occurred_on, item.id), default=None),
        })
    return render_template(
        request,
        "services.html",
        {
            "service_rows": service_rows,
            "total": total,
            "page": page,
            "pages": pages,
            "full_width": True,
        },
    )


def _manual_service_session(request: Request) -> tuple[int, str]:
    session = request.scope.get("session", {})
    user_id = session.get("auth_user_id")
    csrf_token = session.get("csrf_token")
    if not isinstance(user_id, int) or not csrf_token or getattr(request.state, "user", None) is None:
        raise HTTPException(status_code=403, detail=FORM_SECURITY_ERROR)
    return user_id, csrf_token


def _manual_service_form(
    request: Request,
    db: Session,
    *,
    csrf_token: str,
    submission_id: str,
    values: dict[str, str],
    errors: dict[str, str] | None = None,
    existing_service_id: int | None = None,
    status_code: int = 200,
) -> object:
    customers = db.execute(
        select(Client.id, Client.razao_social, Client.cnpj).order_by(Client.razao_social, Client.id)
    ).all()
    return render_template(request, "service_form.html", {
        "title": "Novo serviço",
        "full_width": True,
        "customers": customers,
        "csrf_token": csrf_token,
        "submission_id": submission_id,
        "values": values,
        "errors": errors or {},
        "existing_service_id": existing_service_id,
    }, status_code=status_code)


@router.get("/web/services/new", name="web_service_new")
def new_service_page(request: Request, db: Session = Depends(get_db)) -> object:
    _, csrf_token = _manual_service_session(request)
    today = datetime.now(ZoneInfo(get_settings().assistant_timezone)).date()
    return _manual_service_form(
        request, db, csrf_token=csrf_token, submission_id=uuid4().hex,
        values={"occurred_on": today.isoformat()},
    )


@router.post("/web/services/new", name="web_service_new_submit")
def new_service_submit(
    request: Request,
    db: Session = Depends(get_db),
    csrf_token: str = Form(default=""),
    submission_id: str = Form(default=""),
    client_id: str = Form(default=""),
    summary: str = Form(default=""),
    equipment: str = Form(default=""),
    description: str = Form(default=""),
    occurred_on: str = Form(default=""),
    confirm: str = Form(default=""),
) -> object:
    user_id, expected_csrf = _manual_service_session(request)
    if not _same_origin(request) or not secrets.compare_digest(csrf_token.encode(), expected_csrf.encode()):
        raise HTTPException(status_code=403, detail=FORM_SECURITY_ERROR)
    if not re.fullmatch(r"[a-f0-9]{32}", submission_id):
        raise HTTPException(status_code=400, detail="Abra um novo formulário para salvar o serviço.")

    values = {
        "client_id": client_id,
        "summary": summary.strip(),
        "equipment": equipment.strip(),
        "description": description.strip(),
        "occurred_on": occurred_on,
    }
    messages = {
        "client_id": "Selecione um cliente cadastrado.",
        "summary": "Informe um título de até 500 caracteres.",
        "equipment": "Use até 255 caracteres para o equipamento.",
        "description": "Descreva o serviço em até 4.000 caracteres.",
        "occurred_on": "Informe uma data válida.",
    }
    errors = {}
    try:
        payload = ServiceEventCreate(
            **values, event_type="call_received", force_new_call=True,
        )
    except ValidationError as exc:
        errors.update({error["loc"][0]: messages[error["loc"][0]] for error in exc.errors()})
    if confirm != "yes":
        errors["confirm"] = "Confirme os dados antes de salvar."
    if not errors and (payload.client_id > 2_147_483_647 or db.get(Client, payload.client_id) is None):
        errors["client_id"] = messages["client_id"]
    if errors:
        return _manual_service_form(
            request, db, csrf_token=expected_csrf, submission_id=submission_id,
            values=values, errors=errors, status_code=422,
        )

    action_hash = hashlib.sha256(f"{expected_csrf}:{submission_id}".encode()).hexdigest()
    request_id = f"web-service:{action_hash}"
    arguments = {
        "origin": "web_manual",
        "actor_user_id": user_id,
        "client_id": payload.client_id,
        "summary": payload.summary,
        "equipment": payload.equipment,
        "description": payload.description,
        "occurred_on": payload.occurred_on.isoformat(),
    }
    existing_action = select(AssistantAction).where(
        AssistantAction.request_id == request_id,
        AssistantAction.action_type == MANUAL_SERVICE_ACTION,
    )
    action = db.scalar(existing_action)
    if action is None:
        # The event requires an action and a conversation for its existing audit chain.
        # A separate conversation keeps manual records independent of assistant chat.
        conversation = AssistantConversation()
        try:
            db.add(conversation)
            db.flush()
            action = AssistantAction(
                conversation_id=conversation.id,
                request_id=request_id,
                confirmation_token_hash=action_hash,
                action_type=MANUAL_SERVICE_ACTION,
                status="executed",
                arguments_json=arguments,
            )
            db.add(action)
            db.flush()
            result = service_record_service.register_event(
                db, payload, conversation_id=conversation.id, assistant_action_id=action.id, commit=False,
            )
            action.result_json = {
                "service_call_id": result.service_call.id,
                "service_event_id": result.event.id,
            }
            db.commit()
        except IntegrityError:
            # A concurrent submission may have committed the same unique key.
            db.rollback()
            action = db.scalar(existing_action)
            if action is None:
                raise

    service_id = action.result_json["service_call_id"]
    if action.arguments_json != arguments:
        return _manual_service_form(
            request, db, csrf_token=expected_csrf, submission_id=submission_id,
            values=values, existing_service_id=service_id, status_code=409,
        )
    return RedirectResponse(url=f"/web/services/{service_id}", status_code=status.HTTP_303_SEE_OTHER)


@router.get("/web/services/{service_call_id}", name="web_service_detail")
def service_detail_page(service_call_id: int, request: Request, db: Session = Depends(get_db)) -> object:
    call = service_record_service.get_service_call(db, service_call_id)
    if call is None:
        raise HTTPException(status_code=404, detail="Chamado nao encontrado")
    events = sorted(call.events, key=lambda event: (event.occurred_on, event.id))
    effective = service_record_service.effective_service_events(call.events)
    transitions = sorted(call.workflow_transitions, key=lambda item: (item.created_at, item.id))
    next_step = next(
        (
            step for step in call.workflow_steps
            if step.status in {"unknown", "pending", "waiting_customer"}
        ),
        None,
    )
    return render_template(request, "service_detail.html", {
        "call": call,
        "events": events,
        "effective_by_source": {event.source_event_id: event for event in effective},
        "superseded_ids": {event.supersedes_event_id for event in call.events if event.supersedes_event_id},
        "steps": {step.step_type: step for step in call.workflow_steps},
        "transitions": transitions,
        "next_step": next_step,
        "reports": service_report_service.list_reports(db, call.id),
        "full_width": True,
    })


@router.get("/web/services/{service_call_id}/relatorio/previa", name="web_service_report_preview")
def service_report_preview_page(
    service_call_id: int, request: Request, db: Session = Depends(get_db),
) -> object:
    try:
        preview = service_report_service.build_preview(db, service_call_id)
    except service_report_service.ServiceReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except service_report_service.ServiceReportNotReady as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return render_template(request, "service_report_preview.html", {
        "preview": preview,
        "fields": preview.fields,
        "missing_fields": set(preview.missing_fields),
        "field_labels": service_report_service.FIELD_LABELS,
        "idempotency_key": secrets.token_urlsafe(24),
        "error": None,
        "full_width": True,
    })


@router.post("/web/services/{service_call_id}/relatorio/gerar", name="web_service_report_generate")
def generate_service_report(
    service_call_id: int,
    request: Request,
    db: Session = Depends(get_db),
    client_name: str = Form(default="", max_length=255),
    client_cnpj: str = Form(default="", max_length=32),
    client_phone: str = Form(default="", max_length=50),
    client_address: str = Form(default="", max_length=1000),
    equipment: str = Form(default="", max_length=1000),
    completion_date: str = Form(default="", max_length=10),
    reported_problem: str = Form(default="", max_length=4000),
    analysis: str = Form(default="", max_length=4000),
    work_performed: str = Form(default="", max_length=4000),
    verification_result: str = Form(default="", max_length=4000),
    idempotency_key: str = Form(min_length=1, max_length=100),
    source_fingerprint: str = Form(min_length=64, max_length=64),
    confirmed: str | None = Form(default=None),
) -> object:
    try:
        fields = ServiceTechnicalReportFields(
            client_name=client_name,
            client_cnpj=client_cnpj,
            client_phone=client_phone,
            client_address=client_address,
            equipment=equipment,
            completion_date=completion_date,
            reported_problem=reported_problem,
            analysis=analysis,
            work_performed=work_performed,
            verification_result=verification_result,
        )
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Revise os campos do relatório e tente novamente.") from exc

    if confirmed != "yes":
        try:
            preview = service_report_service.build_preview(db, service_call_id)
        except service_report_service.ServiceReportNotFound as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except service_report_service.ServiceReportNotReady as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return render_template(request, "service_report_preview.html", {
            "preview": preview,
            "fields": fields,
            "missing_fields": set(preview.missing_fields) | {
                name for name in service_report_service.FIELD_LABELS
                if not getattr(fields, name).strip()
            },
            "field_labels": service_report_service.FIELD_LABELS,
            "idempotency_key": idempotency_key,
            "error": "Marque a confirmação explícita para gerar os arquivos.",
            "full_width": True,
        })

    settings = get_settings()
    generation_settings = service_report_service.ReportGenerationSettings(
        output_dir=settings.output_dir,
        template_path=settings.technical_report_template_path,
        libreoffice_cmd=settings.libreoffice_cmd,
        timezone=settings.assistant_timezone,
        libreoffice_docker_image=getattr(settings, "technical_report_pdf_converter_image", ""),
    )
    try:
        result = service_report_service.generate_report(
            db,
            service_call_id,
            fields,
            idempotency_key=idempotency_key,
            settings=generation_settings,
            confirmed=True,
            expected_fingerprint=source_fingerprint,
        )
    except service_report_service.ServiceReportNotFound as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (service_report_service.ServiceReportNotReady,
            service_report_service.ReportPreviewOutdated) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (service_report_service.ReportConfirmationRequired,
            service_report_service.ReportGenerationError) as exc:
        try:
            preview = service_report_service.build_preview(db, service_call_id)
        except service_report_service.ServiceReportError:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return render_template(request, "service_report_preview.html", {
            "preview": preview,
            "fields": fields,
            "missing_fields": set(preview.missing_fields) | {
                name for name in service_report_service.FIELD_LABELS
                if not getattr(fields, name).strip()
            },
            "field_labels": service_report_service.FIELD_LABELS,
            "idempotency_key": idempotency_key,
            "error": str(exc),
            "full_width": True,
        }, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)
    return RedirectResponse(
        url=f"/web/services/{service_call_id}?report={result.report.id}", status_code=303
    )


@router.get("/web/services/relatorios/{report_id}/{file_kind}", name="web_service_report_file")
def service_report_file(
    report_id: int, file_kind: str, db: Session = Depends(get_db),
) -> FileResponse:
    report = db.get(service_report_service.ServiceTechnicalReport, report_id)
    if report is None or file_kind not in {"docx", "pdf"}:
        raise HTTPException(status_code=404, detail="Relatório não encontrado.")
    relative_path = report.docx_path if file_kind == "docx" else report.pdf_path
    suffix = ".docx" if file_kind == "docx" else ".pdf"
    try:
        path = service_report_service.resolve_report_file(relative_path, get_settings().output_dir, suffix)
    except service_report_service.ReportGenerationError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    media_type = (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if file_kind == "docx" else "application/pdf"
    )
    return FileResponse(path, media_type=media_type, filename=path.name)
