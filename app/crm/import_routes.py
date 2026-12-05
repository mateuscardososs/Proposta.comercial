from __future__ import annotations

import hashlib
import json
import re
import secrets
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from filelock import FileLock
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import FormData, UploadFile

from app.config import get_settings
from app.crm.excel import (
    COMPANY_FIELDS,
    CONTACT_FIELDS,
    FIELDS,
    MAX_UPLOAD_BYTES,
    flag_duplicates,
    original_matches,
    prepare_rows,
    read_workbook,
    save_import,
)
from app.crm.models import CRMImport
from app.db import get_db

BASE = "/web/crm/import"
REVIEW = "/web/crm/review"
PREVIEW_TTL = 24 * 60 * 60
PAGE_SIZE = 50
_STAGE_NAME = re.compile(r"[a-f0-9]{32}")
_DEV_SECRET = secrets.token_hex(32)
_PRIVATE = {"Cache-Control": "no-store", "Referrer-Policy": "same-origin"}
router = APIRouter(prefix=BASE, tags=["crm"])


def _render(request: Request, template: str, title: str, *, error: str = "", **context):
    return request.app.state.templates.TemplateResponse(
        request=request,
        name=f"crm/import_{template}.html",
        context={
            "title": title,
            "full_width": True,
            "error": error,
            "base": BASE,
            "review": REVIEW,
            **context,
        },
        headers=_PRIVATE,
        status_code=400 if error else 200,
    )


def _error(request: Request, message: str):
    return _render(request, "upload", "Importar planilha", error=message, imports=None)


def _redirect(location: str):
    return RedirectResponse(location, status_code=303, headers=_PRIVATE)


def _step_url(step: str, stage_token: str, **params) -> str:
    return f"{BASE}/{step}?{urlencode({'stage_token': stage_token, **params})}"


def _directory() -> Path:
    settings = get_settings()
    directory = settings.crm_data_dir.resolve()
    if directory.is_relative_to(settings.output_dir.resolve()):
        raise ValueError("O diretório do CRM precisa estar fora da pasta de arquivos publicados.")
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def _serializer() -> URLSafeTimedSerializer:
    settings = get_settings()
    secret = settings.auth_session_secret.get_secret_value()
    return URLSafeTimedSerializer(
        secret or _DEV_SECRET, salt="crm-excel-preview", signer_kwargs={"digest_method": hashlib.sha256},
    )


def _owner_id(request: Request) -> int | None:
    return getattr(getattr(request.state, "user", None), "id", None)


def _token_id(request: Request, token: str) -> str:
    try:
        payload = _serializer().loads(token, max_age=PREVIEW_TTL)
    except BadSignature as exc:
        raise ValueError("Prévia inválida ou expirada. Selecione a planilha novamente.") from exc
    stage_id = payload["stage"]
    if not _STAGE_NAME.fullmatch(stage_id) or payload["owner"] != _owner_id(request):
        raise ValueError("Prévia inválida para este usuário. Selecione a planilha novamente.")
    return stage_id


def _save_stage(folder: Path, stage: dict) -> None:
    pending = folder / "metadata.tmp"
    pending.write_text(json.dumps(stage, ensure_ascii=False), encoding="utf-8")
    pending.replace(folder / "metadata.json")


@contextmanager
def _locked_stage(request: Request, token: str) -> Iterator[tuple[Path, dict]]:
    directory = _directory()
    folder = directory / "previews" / _token_id(request, token)
    with FileLock(directory / ".import.lock"):
        try:
            if (folder / "lock").stat().st_mtime < time.time() - PREVIEW_TTL:
                raise ValueError("Prévia expirada. Selecione a planilha novamente.")
            stage = json.loads((folder / "metadata.json").read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ValueError("Prévia expirada. Selecione a planilha novamente.") from exc
        yield folder, stage


def _remove_expired_previews(root: Path) -> None:
    cutoff = time.time() - PREVIEW_TTL
    for folder in root.iterdir():
        if not _STAGE_NAME.fullmatch(folder.name):
            continue
        try:
            if (folder / "lock").stat().st_mtime < cutoff:
                shutil.rmtree(folder)
        except FileNotFoundError:
            continue


def _source(folder: Path, stage: dict) -> bytes:
    try:
        payload = (folder / "source.xlsx").read_bytes()
    except FileNotFoundError as exc:
        raise ValueError("Arquivo da prévia indisponível. Selecione a planilha novamente.") from exc
    if hashlib.sha256(payload).hexdigest() != stage["checksum"]:
        raise ValueError("O arquivo de origem foi alterado. Gere uma nova prévia.")
    return payload


def _mapped_workbook(payload: bytes, stage: dict) -> dict:
    workbook = read_workbook(payload, stage["filename"], stage["headers"])
    if stage.get("mapping"):
        for sheet in workbook["sheets"]:
            sheet["mapping"] = stage["mapping"][sheet["name"]]
    return workbook


def _create_stage(request: Request, uploaded: UploadFile) -> str:
    filename = Path((uploaded.filename or "").replace(chr(92), "/")).name
    if not filename.lower().endswith(".xlsx"):
        raise ValueError("Selecione o arquivo Excel no formato .xlsx.")
    payload = uploaded.file.read(MAX_UPLOAD_BYTES + 1)
    workbook = read_workbook(payload, filename)
    directory = _directory()
    with FileLock(directory / ".import.lock"):
        previews = directory / "previews"
        previews.mkdir(mode=0o700, exist_ok=True)
        _remove_expired_previews(previews)
        stage_id = secrets.token_hex(16)
        folder = previews / stage_id
        folder.mkdir(mode=0o700)
        try:
            # Keep the original creation-time marker for previews already on disk.
            (folder / "lock").touch(mode=0o600)
            (folder / "source.xlsx").write_bytes(payload)
            _save_stage(folder, {
                "filename": filename,
                "checksum": hashlib.sha256(payload).hexdigest(),
                "headers": {sheet["name"]: sheet["header_row"] for sheet in workbook["sheets"]},
            })
        except OSError:
            shutil.rmtree(folder)
            raise
    return _serializer().dumps({"stage": stage_id, "owner": _owner_id(request)})


@router.get("", response_class=HTMLResponse)
def import_upload(request: Request, db: Session = Depends(get_db)):
    imports = list(db.scalars(select(CRMImport).order_by(CRMImport.id.desc())))
    return _render(request, "upload", "Importar planilha", imports=imports)


@router.post("", response_class=HTMLResponse)
async def upload_workbook(request: Request):
    try:
        content_length = int(request.headers.get("content-length", "0"))
        if content_length > MAX_UPLOAD_BYTES + 64 * 1024:
            raise ValueError("Arquivo muito grande. O limite é 15 MB.")
        async with request.form(max_files=1, max_fields=2) as form:
            uploaded = form.get("file")
            if not isinstance(uploaded, UploadFile):
                raise ValueError("Selecione o arquivo Excel no formato .xlsx.")
            stage = await run_in_threadpool(_create_stage, request, uploaded)
    except ValueError as exc:
        return _error(request, str(exc))
    return _redirect(_step_url("mapping", stage))


@router.get("/mapping", response_class=HTMLResponse)
def import_mapping(request: Request, stage_token: str = ""):
    try:
        with _locked_stage(request, stage_token) as (folder, stage):
            if stage.get("confirmed"):
                return _redirect(REVIEW)
            workbook = _mapped_workbook(_source(folder, stage), stage)
    except ValueError as exc:
        return _error(request, str(exc))
    return _render(request, "mapping", "Conferir colunas", workbook=workbook, fields=FIELDS, stage_token=stage_token)


def _update_mapping(request: Request, form: FormData):
    stage_token = str(form.get("stage_token", ""))
    workbook = None
    try:
        with _locked_stage(request, stage_token) as (folder, stage):
            if stage.get("confirmed"):
                return _redirect(REVIEW)
            workbook = _mapped_workbook(_source(folder, stage), stage)
            if form.get("change_headers") == "yes":
                try:
                    selected = {
                        sheet["name"]: int(form.get(f"header_row_{index}", sheet["header_row"]))
                        for index, sheet in enumerate(workbook["sheets"])
                    }
                except (TypeError, ValueError) as exc:
                    raise ValueError("Linha de cabeçalho inválida.") from exc
                read_workbook(_source(folder, stage), stage["filename"], selected)
                stage["headers"] = selected
                stage.pop("mapping", None)
                stage.pop("revision", None)
                _save_stage(folder, stage)
                return _redirect(_step_url("mapping", stage_token))
            if not workbook["count"]:
                raise ValueError("Nenhum registro abaixo dos cabeçalhos. Confira as linhas selecionadas.")
            for number, sheet in enumerate(workbook["sheets"]):
                choices = {str(index) for index in range(len(sheet["headers"]))}
                for field, previous in sheet["mapping"].items():
                    index = form.get(f"{number}_{field}", previous)
                    if index != "" and index not in choices:
                        raise ValueError("Coluna selecionada inválida.")
                    sheet["mapping"][field] = index
                if sheet["rows"] and sheet["mapping"]["name"] == "":
                    raise ValueError(f"Escolha a coluna Empresa na aba “{sheet['name']}”.")
            stage["mapping"] = {sheet["name"]: sheet["mapping"] for sheet in workbook["sheets"]}
            stage["revision"] = secrets.token_hex(16)
            _save_stage(folder, stage)
    except ValueError as exc:
        if workbook is None:
            return _error(request, str(exc))
        return _render(request, "mapping", "Conferir colunas", error=str(exc),
                       workbook=workbook, fields=FIELDS, stage_token=stage_token)
    return _redirect(_step_url("preview", stage_token))


@router.post("/mapping", response_class=HTMLResponse)
async def save_mapping(request: Request):
    async with request.form(max_files=0, max_fields=40) as form:
        return await run_in_threadpool(_update_mapping, request, form)


@router.get("/preview", response_class=HTMLResponse)
def import_preview(request: Request, stage_token: str = "", page: str = "1", db: Session = Depends(get_db)):
    try:
        with _locked_stage(request, stage_token) as (folder, stage):
            if stage.get("confirmed"):
                return _redirect(REVIEW)
            if not stage.get("revision"):
                return _redirect(_step_url("mapping", stage_token))
            workbook = _mapped_workbook(_source(folder, stage), stage)
    except ValueError as exc:
        return _error(request, str(exc))

    rows = prepare_rows(workbook)
    flag_duplicates(db, rows)
    already_imported = db.scalar(select(CRMImport.id).where(CRMImport.checksum == stage["checksum"]))
    original_available = bool(already_imported) and original_matches(_directory() / "originals", stage["checksum"])
    pages = (len(rows) + PAGE_SIZE - 1) // PAGE_SIZE
    try:
        current_page = min(pages, max(1, int(page)))
    except ValueError:
        current_page = 1
    return _render(
        request, "preview", "Prévia da importação",
        workbook=workbook,
        rows=rows[(current_page - 1) * PAGE_SIZE : current_page * PAGE_SIZE],
        duplicates=sum(bool(row["duplicates"]) for row in rows),
        without_email=sum(not row["emails"] for row in rows),
        already_imported=already_imported,
        original_available=original_available,
        company_fields=COMPANY_FIELDS,
        contact_fields=CONTACT_FIELDS,
        fields=FIELDS,
        page=current_page,
        pages=pages,
        previous_url=_step_url("preview", stage_token, page=current_page - 1),
        next_url=_step_url("preview", stage_token, page=current_page + 1),
        mapping_url=_step_url("mapping", stage_token),
        stage_token=stage_token,
        revision_token=stage["revision"],
    )


@router.post("/confirm", response_class=HTMLResponse)
def confirm_import(
    request: Request, stage_token: str = Form(""), revision_token: str = Form(""),
    confirm: str = Form(""), db: Session = Depends(get_db),
):
    if confirm != "yes":
        return _error(request, "Confirme a importação antes de gravar os registros.")
    try:
        with _locked_stage(request, stage_token) as (folder, stage):
            if not stage.get("revision") or not secrets.compare_digest(
                stage["revision"].encode(), revision_token.encode(),
            ):
                raise ValueError("O mapeamento mudou. Abra e confira a prévia atual antes de confirmar.")
            if stage.get("confirmed"):
                return _redirect(REVIEW)
            payload = _source(folder, stage)
            workbook = _mapped_workbook(payload, stage)
            save_import(
                session=db, workbook=workbook, rows=prepare_rows(workbook),
                payload=payload, directory=_directory() / "originals",
            )
            db.commit()
            stage["confirmed"] = True
            _save_stage(folder, stage)
            (folder / "source.xlsx").unlink(missing_ok=True)
    except ValueError as exc:
        db.rollback()
        return _error(request, str(exc))
    return _redirect(REVIEW)
