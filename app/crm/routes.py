from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import FormData

from app.crm.domain import INTERACTION_KINDS, PROPOSAL_STATUSES, STATUSES, VALIDATIONS, today, utc_timestamp, warnings_for
from app.crm.models import CRMAudit, CRMCompany, CRMContact, CRMImport, CRMInteraction, CRMProposal
from app.crm.service import (
    COMPANY_FIELDS as STORED_COMPANY_FIELDS,
    CONTACT_FIELDS,
    INTERACTION_FIELDS,
    PROPOSAL_FIELDS,
    create_company,
    link_company_to_client,
    record_audit,
    validate_company,
    validate_contact,
    validate_interaction,
    validate_proposal,
)
from app.db import get_db
from app.models import Client, Proposal, ServiceCall
from app.routers.web_rendering import render_template
from app.security.auth import _same_origin

PREFIX = "/web/crm"
PENDING = "A revisar"
PAGE_SIZE = 50
REVIEW_PAGE_SIZE = 1
REVIEW_NOTICE_KEY = "crm_review_notice"
COMPANY_FIELDS = tuple(field for field in STORED_COMPANY_FIELDS if field != "status")
STORED_PROPOSAL_FIELDS = tuple(field for field in PROPOSAL_FIELDS if field != "amount") + ("amount_cents",)

router = APIRouter(prefix=PREFIX, tags=["crm"])


def _page(request: Request, template: str, title: str, *, status_code: int = 200, **context: object):
    return render_template(request, f"crm/{template}.html", {
        "title": title, "full_width": True, **context,
    }, status_code=status_code)


def _company_url(company_id: int) -> str:
    return f"{PREFIX}/companies/{company_id}"


def _redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=303)


def _company(db: Session, company_id: int, *, lock: bool = False) -> CRMCompany:
    query = select(CRMCompany).where(CRMCompany.id == company_id)
    if lock:
        query = query.with_for_update()
    company = db.scalar(query)
    if company is None:
        raise HTTPException(404, "Empresa não encontrada.")
    return company


async def _form(request: Request) -> FormData:
    try:
        valid_origin = _same_origin(request)
    except ValueError:
        valid_origin = False
    if not valid_origin:
        raise HTTPException(403, "Falha na validação de segurança da solicitação.")
    return await request.form()


def _form_values(form: FormData, fields: tuple[str, ...], defaults: dict) -> dict:
    return {key: str(form.get(key, defaults.get(key) or "")).strip() for key in fields}


def _values(record: object, fields: tuple[str, ...]) -> dict:
    return {key: getattr(record, key) for key in fields}


def _pretty_json(value: str | None) -> str:
    if not value:
        return ""
    try:
        decoded = json.loads(value)
    except ValueError:
        return value
    if decoded in ({}, [], None):
        return ""
    return json.dumps(decoded, ensure_ascii=False, indent=2)


def _contact_context(db: Session, companies: list[CRMCompany]) -> dict[int, list[dict]]:
    contacts = db.scalars(
        select(CRMContact).where(CRMContact.company_id.in_([company.id for company in companies]))
        .order_by(CRMContact.id)
    ).all()
    email_keys = {item.email.lower() for item in contacts if item.email}
    repeated = defaultdict(list)
    if email_keys:
        rows = db.execute(
            select(func.lower(CRMContact.email), CRMContact.id, CRMCompany.id, CRMCompany.name)
            .join(CRMCompany, CRMCompany.id == CRMContact.company_id)
            .where(func.lower(CRMContact.email).in_(email_keys))
            .order_by(CRMCompany.name, CRMCompany.id)
        )
        for email, contact_id, company_id, name in rows:
            repeated[email].append((contact_id, company_id, name))

    notes = {company.id: company.notes or "" for company in companies}
    grouped = defaultdict(list)
    for contact in contacts:
        duplicates = dict(
            (company_id, name)
            for contact_id, company_id, name in repeated.get((contact.email or "").lower(), [])
            if contact_id != contact.id
        )
        warnings = warnings_for(
            contact.email or "", f"{contact.notes or ''} {notes[contact.company_id]}", contact.validation or ""
        )
        grouped[contact.company_id].append({"data": contact, "duplicates": duplicates, "warnings": warnings})
    return grouped


@router.get("", name="crm_dashboard")
def dashboard(request: Request, db: Session = Depends(get_db)):
    counts = dict(db.execute(select(CRMCompany.status, func.count()).group_by(CRMCompany.status)).all())
    day = today()
    cutoff = day + timedelta(days=7)
    actions = db.scalars(
        select(CRMCompany)
        .where(CRMCompany.next_action != "", CRMCompany.follow_up_date != "",
               CRMCompany.follow_up_date <= cutoff.isoformat())
        .order_by(CRMCompany.follow_up_date, CRMCompany.id)
    ).all()
    return _page(
        request, "dashboard", "CRM comercial",
        statuses=STATUSES, counts=counts, total=sum(counts.values()), actions=actions,
        overdue=sum(company.follow_up_date < day.isoformat() for company in actions), today=day.isoformat(),
    )


@router.get("/companies", name="crm_companies")
def companies(request: Request, page: int = 1, db: Session = Depends(get_db)):
    page = max(1, page)
    filters = {
        key: request.query_params.get(key, "").strip()
        for key in ("q", "status", "city", "state", "segment", "action", "next_action")
    }
    query = select(CRMCompany)
    if filters["q"]:
        term = filters["q"]
        matching_contact = (
            select(CRMContact.id)
            .where(CRMContact.company_id == CRMCompany.id,
                   or_(CRMContact.email.icontains(term, autoescape=True),
                       CRMContact.name.icontains(term, autoescape=True)))
            .exists()
        )
        query = query.where(or_(
            CRMCompany.name.icontains(term, autoescape=True),
            CRMCompany.trade_name.icontains(term, autoescape=True),
            CRMCompany.cnpj.icontains(term, autoescape=True),
            matching_contact,
        ))
    for field in ("status", "city", "state", "segment"):
        if filters[field]:
            query = query.where(getattr(CRMCompany, field) == filters[field])
    if filters["next_action"]:
        query = query.where(CRMCompany.next_action.icontains(filters["next_action"], autoescape=True))
    action = filters["action"]
    day = today()
    if action == "overdue":
        query = query.where(CRMCompany.next_action != "", CRMCompany.follow_up_date != "",
                            CRMCompany.follow_up_date < day.isoformat())
    elif action == "upcoming":
        query = query.where(CRMCompany.next_action != "",
                            CRMCompany.follow_up_date.between(day.isoformat(), (day + timedelta(days=7)).isoformat()))
    elif action == "none":
        query = query.where(or_(func.coalesce(CRMCompany.next_action, "") == "",
                                func.coalesce(CRMCompany.follow_up_date, "") == ""))

    total = db.scalar(select(func.count()).select_from(query.subquery()))
    pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(page, pages)
    rows = db.scalars(
        query.order_by(func.lower(CRMCompany.name), CRMCompany.id)
        .offset((page - 1) * PAGE_SIZE).limit(PAGE_SIZE)
    ).all()
    choices = {
        key: db.scalars(select(column).where(column != "").distinct().order_by(column)).all()
        for key, column in {"city": CRMCompany.city, "state": CRMCompany.state, "segment": CRMCompany.segment}.items()
    }
    contacts = _contact_context(db, rows)
    return _page(
        request, "companies", "Empresas de prospecção", companies=rows, contacts=contacts,
        total=total, page=page, pages=pages, filters=filters, choices=choices, statuses=STATUSES,
    )


@router.get("/review", name="crm_review")
def review(request: Request, page: int = 1, db: Session = Depends(get_db)):
    pending = CRMCompany.status == PENDING
    total = db.scalar(select(func.count()).select_from(CRMCompany).where(pending))
    pages = max(1, (total + REVIEW_PAGE_SIZE - 1) // REVIEW_PAGE_SIZE)
    page = min(max(1, page), pages)
    records = db.scalars(select(CRMCompany).where(pending).order_by(CRMCompany.id)
                         .offset((page - 1) * REVIEW_PAGE_SIZE).limit(REVIEW_PAGE_SIZE)).all()
    contacts = _contact_context(db, records)
    notice = request.scope.get("session", {}).pop(REVIEW_NOTICE_KEY, None)
    response = _page(
        request, "review", "Revisar contatos", companies=records, contacts=contacts,
        statuses=STATUSES[1:], total=total, page=page, pages=pages,
        notice=notice,
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@router.get("/companies/new", name="crm_company_new")
@router.post("/companies/new", name="crm_company_create")
async def company_new(request: Request, client_id: int | None = None, db: Session = Depends(get_db)):
    form = await _form(request) if request.method == "POST" else None
    if form is not None:
        client_id = _requested_client_id(form.get("client_id"))
    client = db.get(Client, client_id) if client_id is not None else None
    values = {}
    if client_id is not None:
        if client is None:
            raise HTTPException(404, "Cliente não encontrado.")
        existing = db.scalar(select(CRMCompany.id).where(CRMCompany.client_id == client_id))
        if existing is not None:
            return _redirect(_company_url(existing))
        city, _, state = client.cidade_uf.partition("/")
        values.update(name=client.razao_social, cnpj=client.cnpj, city=city.strip(), state=state.strip())
        values["contact_phone"] = client.telefone
    error = None
    if form is not None:
        values = _form_values(form, COMPANY_FIELDS + ("contact_phone",), values)
        try:
            if client is not None and form.get("confirmed") != "yes":
                raise ValueError("Confirme a criação da empresa e o vínculo com o cliente indicado.")
            company = create_company(db, {**values, "status": PENDING})
            if client is not None:
                link_company_to_client(db, company, client.id, confirmed=True)
                if values["contact_phone"]:
                    contact = CRMContact(company_id=company.id, **validate_contact({
                        "phone": values["contact_phone"], "validation": "A validar", "source": "Cadastro de clientes",
                    }))
                    db.add(contact)
                    db.flush()
                    record_audit(db, company.id, "Contato cadastrado", after={"id": contact.id, "phone": contact.phone})
            company_id = company.id
            db.commit()
            return _redirect(_company_url(company_id))
        except ValueError as exc:
            db.rollback()
            if client is not None and form.get("confirmed") == "yes":
                existing = db.scalar(select(CRMCompany.id).where(CRMCompany.client_id == client_id))
                if existing is not None:
                    return _redirect(_company_url(existing))
            error = str(exc)
        except IntegrityError:
            db.rollback()
            existing = db.scalar(select(CRMCompany.id).where(CRMCompany.client_id == client_id)) if client_id else None
            if existing is not None:
                return _redirect(_company_url(existing))
            raise
    return _page(
        request, "company_form", "Nova empresa", values=values, error=error,
        target_client=client, status_code=400 if error else 200,
    )


@router.get("/companies/{company_id}/edit", name="crm_company_edit")
@router.post("/companies/{company_id}/edit", name="crm_company_update")
async def company_edit(company_id: int, request: Request, db: Session = Depends(get_db)):
    form = await _form(request) if request.method == "POST" else None
    company = _company(db, company_id, lock=form is not None)
    error = None
    values = _values(company, COMPANY_FIELDS)
    if form is not None:
        values = _form_values(form, COMPANY_FIELDS, values)
        try:
            checked = validate_company({**values, "status": PENDING})
            changes = {field: checked[field] for field in COMPANY_FIELDS}
            before = _values(company, COMPANY_FIELDS)
            for field, value in changes.items():
                setattr(company, field, value)
            record_audit(db, company.id, "Empresa atualizada", before, changes)
            db.commit()
            return _redirect(_company_url(company_id))
        except ValueError as exc:
            db.rollback()
            error = str(exc)
    return _page(
        request, "company_form", "Editar empresa", company=company,
        values=values, error=error, status_code=400 if error else 200,
    )


@router.get("/companies/{company_id}", name="crm_company_detail")
def company_detail(company_id: int, request: Request, db: Session = Depends(get_db)):
    return _company_detail(request, db, _company(db, company_id))


def _company_detail(
    request: Request, db: Session, company: CRMCompany, *, error: str | None = None, status_code: int = 200,
):
    contacts = _contact_context(db, [company]).get(company.id, [])
    proposals = db.scalars(select(CRMProposal).where(CRMProposal.company_id == company.id)
                           .order_by(CRMProposal.date.desc(), CRMProposal.id.desc())).all()
    interactions = db.scalars(select(CRMInteraction).where(CRMInteraction.company_id == company.id)
                              .order_by(CRMInteraction.date.desc(), CRMInteraction.id.desc())).all()
    audit = db.scalars(select(CRMAudit).where(CRMAudit.company_id == company.id).order_by(CRMAudit.id.desc())).all()
    client = db.get(Client, company.client_id) if company.client_id else None
    technical_proposals = []
    services = []
    candidates = []
    other_clients = []
    if client is not None:
        technical_proposals = db.scalars(
            select(Proposal).where(Proposal.client_id == client.id)
            .order_by(Proposal.data_geracao.desc(), Proposal.id.desc())
        ).all()
        services = db.scalars(
            select(ServiceCall).where(ServiceCall.client_id == client.id)
            .order_by(ServiceCall.opened_on.desc(), ServiceCall.id.desc())
        ).all()
    else:
        clients = db.scalars(
            select(Client).where(~select(CRMCompany.id).where(CRMCompany.client_id == Client.id).exists())
            .order_by(func.lower(Client.razao_social), Client.id)
        ).all()
        client_name = company.name.casefold()
        cnpj = re.sub(r"\D", "", company.cnpj or "")

        def is_candidate(item: Client) -> bool:
            same_name = item.razao_social.strip().casefold() == client_name
            return same_name or bool(cnpj and re.sub(r"\D", "", item.cnpj) == cnpj)

        for item in clients:
            (candidates if is_candidate(item) else other_clients).append(item)
    return _page(
        request, "company", company.name, company=company, contacts=contacts,
        proposals=proposals, interactions=interactions,
        audit=[(item, _pretty_json(item.changes_json)) for item in audit],
        original=_pretty_json(company.original_json),
        source_snapshot=_pretty_json(company.source_snapshot_json),
        import_record=db.get(CRMImport, company.import_id) if company.import_id else None,
        statuses=STATUSES, client=client, candidates=candidates, other_clients=other_clients,
        technical_proposals=technical_proposals,
        services=services, error=error, status_code=status_code,
    )


@router.post("/companies/{company_id}/classify", name="crm_company_classify")
async def classify(company_id: int, request: Request, db: Session = Depends(get_db)):
    form = await _form(request)
    company = _company(db, company_id, lock=True)
    new_status = str(form.get("status", ""))
    from_review = form.get("return_to") == "review"
    allowed = STATUSES[1:] if from_review else STATUSES
    if new_status not in allowed:
        raise HTTPException(400, "Escolha uma classificação para confirmar.")
    before = _values(company, ("status", "reviewed_at"))
    changes = {"status": new_status, "reviewed_at": None if new_status == PENDING else utc_timestamp()}
    query = update(CRMCompany).where(CRMCompany.id == company_id)
    if from_review:
        query = query.where(CRMCompany.status == PENDING)
    if db.execute(query.values(**changes)).rowcount == 0:
        if from_review:
            return _page(
                request, "review", "Empresa já revisada", status_code=409,
                conflict_company=company,
            )
        raise HTTPException(409, "Esta empresa já foi revisada. Abra a ficha para corrigir a classificação.")
    record_audit(db, company_id, "Classificação confirmada", before, changes)
    db.commit()
    if from_review:
        session = request.scope.get("session")
        if session is not None:
            session[REVIEW_NOTICE_KEY] = "Classificação salva."
        return _redirect(f"{PREFIX}/review")
    return _redirect(f"{_company_url(company_id)}#classificacao")


@router.get("/companies/{company_id}/contacts/new", name="crm_contact_new")
@router.post("/companies/{company_id}/contacts/new", name="crm_contact_create")
@router.get("/companies/{company_id}/contacts/{record_id}/edit", name="crm_contact_edit")
@router.post("/companies/{company_id}/contacts/{record_id}/edit", name="crm_contact_update")
async def contact_form(company_id: int, request: Request, record_id: int | None = None, db: Session = Depends(get_db)):
    form = await _form(request) if request.method == "POST" else None
    company = _company(db, company_id)
    contact = None
    if record_id is not None:
        contact = db.scalar(select(CRMContact).where(CRMContact.id == record_id, CRMContact.company_id == company_id))
        if contact is None:
            raise HTTPException(404, "Contato não encontrado.")
    values = _values(contact, CONTACT_FIELDS) if contact else {"validation": "A validar", "source": company.source}
    error = None
    if form is not None:
        values = _form_values(form, CONTACT_FIELDS, values)
        try:
            checked = validate_contact(values)
            before = _values(contact, CONTACT_FIELDS) if contact else None
            if contact is None:
                contact = CRMContact(company_id=company_id)
                db.add(contact)
            for key, value in checked.items():
                setattr(contact, key, value)
            db.flush()
            event = "Contato atualizado" if before is not None else "Contato cadastrado"
            record_audit(db, company_id, event, before, {"id": contact.id, **checked})
            db.commit()
            return _redirect(f"{_company_url(company_id)}#contatos")
        except ValueError as exc:
            db.rollback()
            error = str(exc)
    return _page(
        request, "record_form", "Editar contato" if contact else "Novo contato",
        company=company, values=values, error=error, kind="contact", validations=VALIDATIONS,
        status_code=400 if error else 200,
    )


@router.get("/companies/{company_id}/proposals/new", name="crm_proposal_new")
@router.post("/companies/{company_id}/proposals/new", name="crm_proposal_create")
@router.get("/companies/{company_id}/proposals/{record_id}/edit", name="crm_proposal_edit")
@router.post("/companies/{company_id}/proposals/{record_id}/edit", name="crm_proposal_update")
async def proposal_form(company_id: int, request: Request, record_id: int | None = None, db: Session = Depends(get_db)):
    form = await _form(request) if request.method == "POST" else None
    company = _company(db, company_id)
    proposal = None
    values = {"kind": "Proposta", "status": "A confirmar"}
    if record_id is not None:
        proposal = db.scalar(select(CRMProposal).where(CRMProposal.id == record_id, CRMProposal.company_id == company_id))
        if proposal is None:
            raise HTTPException(404, "Proposta ou serviço não encontrado.")
        values = _values(proposal, STORED_PROPOSAL_FIELDS)
        if proposal.amount_cents is not None:
            values["amount"] = f"{Decimal(proposal.amount_cents) / 100:.2f}".replace(".", ",")
    error = None
    if form is not None:
        values = _form_values(form, PROPOSAL_FIELDS, values)
        try:
            checked = validate_proposal(values)
            before = _values(proposal, STORED_PROPOSAL_FIELDS) if proposal else None
            if proposal is None:
                proposal = CRMProposal(company_id=company_id)
                db.add(proposal)
            for key, value in checked.items():
                setattr(proposal, key, value)
            db.flush()
            event = "Proposta ou serviço atualizado" if before is not None else "Proposta ou serviço cadastrado"
            record_audit(db, company_id, event, before, {"id": proposal.id, **checked})
            db.commit()
            return _redirect(f"{_company_url(company_id)}#propostas")
        except ValueError as exc:
            db.rollback()
            error = str(exc)
    return _page(
        request, "record_form", "Editar proposta ou serviço" if proposal else "Nova proposta ou serviço",
        company=company, values=values, error=error, kind="proposal", proposal_statuses=PROPOSAL_STATUSES,
        status_code=400 if error else 200,
    )


@router.get("/companies/{company_id}/interactions/new", name="crm_interaction_new")
@router.post("/companies/{company_id}/interactions/new", name="crm_interaction_create")
async def interaction_form(company_id: int, request: Request, db: Session = Depends(get_db)):
    form = await _form(request) if request.method == "POST" else None
    company = _company(db, company_id, lock=form is not None)
    values = {"kind": "Contato feito", "date": today().isoformat(), **_values(company, ("next_action", "follow_up_date"))}
    error = None
    if form is not None:
        values = _form_values(form, INTERACTION_FIELDS, values)
        try:
            checked = validate_interaction(values)
            interaction = CRMInteraction(company_id=company_id, **checked)
            db.add(interaction)
            fields = ("last_contact", "next_action", "follow_up_date")
            before = _values(company, fields)
            company.next_action = checked["next_action"]
            company.follow_up_date = checked["follow_up_date"]
            if checked["kind"] != "Nota interna":
                company.last_contact = max(company.last_contact or "", checked["date"])
            db.flush()
            record_audit(db, company_id, "Interação registrada", before, {
                **_values(company, fields), "interaction_id": interaction.id,
            })
            db.commit()
            return _redirect(f"{_company_url(company_id)}#interacoes")
        except ValueError as exc:
            db.rollback()
            error = str(exc)
    return _page(
        request, "record_form", "Registrar interação", company=company, values=values,
        error=error, kind="interaction", interaction_kinds=INTERACTION_KINDS,
        status_code=400 if error else 200,
    )


def _requested_client_id(value) -> int | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}", value):
        raise HTTPException(400, "Selecione um cliente válido.")
    client_id = int(value)
    if not 0 < client_id <= 2**31 - 1:
        raise HTTPException(400, "Selecione um cliente válido.")
    return client_id


def _claim_client_link(db: Session, company_id: int) -> CRMCompany:
    # This acquires a write lock on both PostgreSQL and SQLite before reading the link.
    db.execute(update(CRMCompany).where(CRMCompany.id == company_id, CRMCompany.client_id.is_(None))
               .values(client_id=None))
    return _company(db, company_id, lock=True)


@router.post("/companies/{company_id}/link-client", name="crm_link_client")
async def link_client(company_id: int, request: Request, db: Session = Depends(get_db)):
    form = await _form(request)
    company = _claim_client_link(db, company_id)
    client_id = _requested_client_id(form.get("client_id"))
    try:
        if client_id is None or form.get("confirmed") != "yes":
            raise ValueError("Selecione o cliente e confirme o vínculo.")
        if company.client_id is not None and company.client_id != client_id:
            raise ValueError("Esta empresa já está vinculada a outro cliente.")
        link_company_to_client(db, company, client_id, confirmed=True)
        db.commit()
    except ValueError as exc:
        db.rollback()
        return _company_detail(request, db, company, error=str(exc), status_code=400)
    except IntegrityError:
        db.rollback()
        return _company_detail(
            request, db, company, error="Este cliente já está vinculado a outra empresa do CRM.", status_code=409,
        )
    return _redirect(f"{_company_url(company_id)}#cliente")


@router.post("/companies/{company_id}/create-client", name="crm_create_client")
async def create_client(company_id: int, request: Request, db: Session = Depends(get_db)):
    form = await _form(request)
    company = _claim_client_link(db, company_id)
    try:
        if form.get("confirmed") != "yes":
            raise ValueError("Confirme a criação de um novo cadastro de cliente.")
        if company.client_id is not None:
            return _redirect(f"{_company_url(company_id)}#cliente")
        values = _form_values(form, ("razao_social", "cnpj", "cidade_uf"), {
            "razao_social": company.name, "cnpj": company.cnpj,
            "cidade_uf": "/".join(value for value in (company.city, company.state) if value),
        })
        if not values["razao_social"]:
            raise ValueError("Informe a razão social do cliente.")
        if any("\0" in value for value in values.values()):
            raise ValueError("Um dos campos contém um caractere inválido.")
        if any(len(values[key]) > size for key, size in {"razao_social": 255, "cnpj": 32, "cidade_uf": 80}.items()):
            raise ValueError("Revise o tamanho da razão social, do CNPJ e da cidade/UF.")
        client = Client(**values)
        db.add(client)
        db.flush()
        link_company_to_client(db, company, client.id, confirmed=True)
        record_audit(db, company_id, "Cadastro de cliente criado a partir do CRM", after={"client_id": client.id, **values})
        db.commit()
    except ValueError as exc:
        db.rollback()
        return _company_detail(request, db, company, error=str(exc), status_code=400)
    return _redirect(f"{_company_url(company_id)}#cliente")


@router.get("/originals/{import_id}", name="crm_download_original")
def download_original(import_id: int, request: Request, db: Session = Depends(get_db)):
    record = db.get(CRMImport, import_id)
    if record is None or not re.fullmatch(r"[0-9a-fA-F]{64}", record.checksum):
        raise HTTPException(404, "Planilha original não encontrada.")
    path = request.app.state.settings.crm_data_dir / "originals" / f"{record.checksum}.xlsx"
    if path.is_symlink():
        raise HTTPException(409, "O arquivo original não pode ser um link simbólico.")
    try:
        payload = path.read_bytes()
    except FileNotFoundError:
        raise HTTPException(404, "Planilha original não encontrada no arquivo local.")
    if hashlib.sha256(payload).hexdigest() != record.checksum.lower():
        raise HTTPException(409, "A integridade da planilha original não foi confirmada. Preserve o arquivo e confira o backup.")
    filename = Path(record.filename.replace("\\", "/")).name or "planilha.xlsx"
    return Response(
        content=payload, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff",
                 "Content-Disposition": f"attachment; filename*=utf-8''{quote(filename, safe='')}"},
    )
