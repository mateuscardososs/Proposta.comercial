from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import re
from threading import Barrier
import time

import pytest
from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient
from filelock import FileLock
from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.worksheet.hyperlink import Hyperlink
from sqlalchemy import func, select

from app.config import Settings
from app.crm import import_routes
from app.crm.models import CRMCompany, CRMContact, CRMImport
from app.db import SessionLocal
from app.models import ClientCampaignContact

IMPORT = "/web/crm/import"
SHEETS = ("Empresas e e-mails", "Sem e-mail confirmado")


def _workbook(*rows, no_email=(), headers=("Empresa", "E-mail", "Detalhe extra"), preamble=()):
    workbook = Workbook()
    first = workbook.active
    first.title = SHEETS[0]
    second = workbook.create_sheet(SHEETS[1])
    for sheet, records, setup in ((first, rows, preamble), (second, no_email, ())):
        for row in setup:
            sheet.append(row)
        sheet.append(headers)
        for row in records:
            sheet.append(row)
    if rows and headers[-1] == "Detalhe extra":
        cell = first.cell(len(preamble) + 2, len(headers))
        cell.comment = Comment("Comentário original", "Planilha de teste")
        cell.hyperlink = Hyperlink(
            ref=cell.coordinate, target="https://example.test/planilha", location="A1",
        )
    stream = BytesIO()
    workbook.save(stream)
    return stream.getvalue()


def _hidden(response, name):
    found = re.search(rf'name="{name}" value="([^"]+)"', response.text)
    assert found, response.text
    return found.group(1)


@pytest.fixture
def crm_client(tmp_path, monkeypatch):
    application = FastAPI()
    application.state.templates = Jinja2Templates(
        directory=str(Path(__file__).resolve().parents[1] / "app" / "templates_web")
    )
    settings = Settings(
        auth_enabled=False,
        auth_session_secret="assinatura-isolada-para-o-teste-do-crm",
        crm_data_dir=tmp_path / "crm-private",
        output_dir=tmp_path / "output",
    )
    monkeypatch.setattr(import_routes, "get_settings", lambda: settings)
    application.include_router(import_routes.router)
    with TestClient(application, follow_redirects=False) as client:
        yield client, settings.crm_data_dir


def _upload(client, payload):
    response = client.post(IMPORT, files={"file": ("Ficticio.xlsx", payload)})
    assert response.status_code == 303, response.text
    location = response.headers["location"]
    assert location.startswith(f"{IMPORT}/mapping?")
    return location, _hidden(client.get(location), "stage_token")


def _map(client, stage, **values):
    response = client.post(f"{IMPORT}/mapping", data={"stage_token": stage, **values})
    assert response.status_code == 303, response.text
    return response.headers["location"]


def _confirm(client, stage, revision, **kwargs):
    return client.post(
        f"{IMPORT}/confirm",
        data={"stage_token": stage, "revision_token": revision, "confirm": "yes", **kwargs},
    )


def test_import_previews_and_preserves_contact_warnings_cells_and_workbook(crm_client, db):
    client, data_dir = crm_client
    payload = _workbook(
        ("Empresa Alfa", "CONTATO@example.test", "Texto e vínculo preservados"),
        ("Empresa Beta", "contato@example.test", "=1+1"),
        ("Empresa Gama", "joão@example.test", "Revisar por inteiro"),
        no_email=(("Empresa Delta", None, "Origem sem e-mail"),),
    )
    _, stage = _upload(client, payload)
    preview = client.get(_map(client, stage))
    assert preview.status_code == 200
    assert "E-mail repetido" in preview.text
    assert "sem endereço reconhecido" in preview.text
    assert "Fórmula preservada" in preview.text
    assert "Origem sem e-mail" in preview.text
    assert db.scalar(select(func.count(CRMCompany.id))) == 0
    revision = _hidden(preview, "revision_token")
    assert _confirm(client, stage, revision, confirm="no").status_code == 400
    response = _confirm(client, stage, revision)
    assert response.status_code == 303
    assert response.headers["location"] == "/web/crm/review"
    assert _confirm(client, stage, revision).status_code == 303

    companies = list(db.scalars(select(CRMCompany).order_by(CRMCompany.id)))
    assert [company.name for company in companies] == [
        "Empresa Alfa", "Empresa Beta", "Empresa Gama", "Empresa Delta",
    ]
    assert {company.status for company in companies} == {"A revisar"}
    assert {company.client_id for company in companies} == {None}
    contacts = list(db.scalars(select(CRMContact).order_by(CRMContact.id)))
    assert [(contact.email.lower(), contact.validation) for contact in contacts] == [
        ("contato@example.test", "A validar"), ("contato@example.test", "A validar"),
    ]
    assert db.scalar(select(func.count(ClientCampaignContact.id))) == 0
    extra = json.loads(companies[0].original_json)["cells"][2]
    assert extra["header"] == "Detalhe extra"
    assert extra["coordinate"] == "C2"
    assert extra["comment"] == "Comentário original"
    assert extra["hyperlink"] == "https://example.test/planilha"
    assert json.loads(companies[1].original_json)["cells"][2]["value"] == "=1+1"
    archived = db.scalar(select(CRMImport))
    checksum = hashlib.sha256(payload).hexdigest()
    assert archived.checksum == checksum
    assert (data_dir / "originals" / f"{checksum}.xlsx").read_bytes() == payload

    history = client.get(IMPORT)
    assert f"/web/crm/originals/{archived.id}" in history.text


def test_header_and_mapping_changes_invalidate_confirmation(crm_client, db):
    client, _ = crm_client
    payload = _workbook(("Exemplo", "filial@example.test", "Aposta"), preamble=(("Relatório interno",),))
    location, stage = _upload(client, payload)
    raw = client.get(location)
    assert "Relatório interno" in raw.text
    assert client.post(f"{IMPORT}/mapping", data={"stage_token": stage}).status_code == 400

    mapped_location = _map(client, stage, change_headers="yes", header_row_0="2")
    assert mapped_location == location
    preview = client.get(_map(client, stage))
    assert "Exemplo" in preview.text
    first_revision = _hidden(preview, "revision_token")

    assert client.post(
        f"{IMPORT}/mapping", data={"stage_token": stage, "0_name": "999"}
    ).status_code == 400
    assert client.post(
        f"{IMPORT}/mapping",
        data={"stage_token": stage, "change_headers": "yes", "header_row_0": "55"},
    ).status_code == 400
    remapped = client.get(_map(client, stage, **{"0_name": "2"}))
    second_revision = _hidden(remapped, "revision_token")
    assert first_revision != second_revision
    assert _confirm(client, stage, first_revision).status_code == 400
    assert db.scalar(select(func.count(CRMCompany.id))) == 0
    assert _confirm(client, stage, second_revision).status_code == 303
    assert db.scalar(select(CRMCompany.name)) == "Aposta"


def test_headerless_selection_keeps_the_first_row_and_paginates(crm_client):
    client, _ = crm_client
    payload = _workbook(
        *((f"Companhia {number:03}", f"contato{number}@example.test", None) for number in range(2, 54)),
        headers=("Companhia 001", "contato1@example.test", "Identificação"),
    )
    _, stage = _upload(client, payload)
    _map(client, stage, change_headers="yes", header_row_0="0")
    preview_url = _map(client, stage, **{"0_name": "0", "0_email": "1"})
    first = client.get(preview_url)
    last = client.get(f"{preview_url}&page=2")
    assert "Companhia 001" in first.text
    assert "Companhia 051" not in first.text
    assert "Companhia 051" in last.text
    assert "Companhia 053" in last.text
    assert "Companhia 001" not in last.text


def test_stage_and_revision_cannot_be_mixed_and_source_is_verified(crm_client, db):
    client, data_dir = crm_client
    first = _workbook(("Primeira", "primeira@example.test", None))
    second = _workbook(("Segunda", "segunda@example.test", None))
    _, stage_a = _upload(client, first)
    _, stage_b = _upload(client, second)
    revision_a = _hidden(client.get(_map(client, stage_a)), "revision_token")
    revision_b = _hidden(client.get(_map(client, stage_b)), "revision_token")
    assert _confirm(client, stage_b, revision_a).status_code == 400
    assert _confirm(client, stage_a + "modificado", revision_a).status_code == 400
    source = next(path for path in (data_dir / "previews").rglob("*.xlsx") if path.read_bytes() == first)
    source.write_bytes(second)
    changed = _confirm(client, stage_a, revision_a)
    assert changed.status_code == 400
    assert "arquivo de origem foi alterado" in changed.text
    assert db.scalar(select(func.count(CRMCompany.id))) == 0
    assert _confirm(client, stage_b, revision_b).status_code == 303
    assert db.scalar(select(CRMCompany.name)) == "Segunda"


def test_duplicate_confirmations_from_two_uploads_only_create_one_batch(crm_client):
    client, _ = crm_client
    payload = _workbook(("Disputada", "duplicada@example.test", None))
    _, stage_a = _upload(client, payload)
    _, stage_b = _upload(client, payload)
    revision_a = _hidden(client.get(_map(client, stage_a)), "revision_token")
    revision_b = _hidden(client.get(_map(client, stage_b)), "revision_token")
    ready = Barrier(2)

    def confirm(stage, revision):
        ready.wait(timeout=5)
        return _confirm(client, stage, revision).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(confirm, stage_a, revision_a)
        second = executor.submit(confirm, stage_b, revision_b)
        assert first.result(timeout=15) == second.result(timeout=15) == 303

    with SessionLocal() as session:
        assert session.scalar(select(func.count(CRMImport.id))) == 1
        assert session.scalar(select(func.count(CRMCompany.id))) == 1


def test_preview_flags_existing_email_regardless_of_case(crm_client, db):
    company = CRMCompany(name="Original")
    db.add(company)
    db.flush()
    db.add(CRMContact(company_id=company.id, email="Anterior@Example.test"))
    db.commit()
    client, _ = crm_client
    _, stage = _upload(client, _workbook(("Separada", "anterior@example.test", None)))
    preview = client.get(_map(client, stage))
    assert "E-mail repetido" in preview.text
    assert "Original" in preview.text
    assert f"/web/crm/companies/{company.id}" in preview.text


def test_rejects_invalid_xlsx_and_requires_both_sheets(crm_client):
    client, _ = crm_client
    invalid = client.post(IMPORT, files={"file": ("Inválido.xlsx", b"not an xlsx")})
    assert invalid.status_code == 400
    assert ".xlsx válida" in invalid.text
    workbook = Workbook()
    workbook.active.title = SHEETS[0]
    stream = BytesIO()
    workbook.save(stream)
    missing = client.post(IMPORT, files={"file": ("Incompleto.xlsx", stream.getvalue())})
    assert missing.status_code == 400
    assert "Sem e-mail confirmado" in missing.text


def test_archive_collision_rolls_back_without_replacing_the_stored_file(crm_client, db):
    client, data_dir = crm_client
    payload = _workbook(("Empresa teste", "teste@example.test", None))
    _, stage = _upload(client, payload)
    revision = _hidden(client.get(_map(client, stage)), "revision_token")
    directory = data_dir / "originals"
    directory.mkdir()
    stored = directory / f"{hashlib.sha256(payload).hexdigest()}.xlsx"
    stored.write_bytes(b"arquivo anterior divergente")

    response = _confirm(client, stage, revision)
    assert response.status_code == 400
    assert "arquivo original divergente" in response.text
    assert stored.read_bytes() == b"arquivo anterior divergente"
    assert db.scalar(select(func.count(CRMImport.id))) == 0
    assert db.scalar(select(func.count(CRMCompany.id))) == 0


def test_import_requires_auth_and_same_origin_and_binds_stage_to_its_uploader(tmp_path, monkeypatch, db):
    from app.models import User
    from app.security.auth import configure_authentication
    from app.security.passwords import hash_password
    from app.security.routes import router as auth_router

    configured_secret = "assinatura-isolada-com-autenticacao-para-o-teste-do-crm"
    settings = Settings(
        auth_enabled=True,
        auth_session_secret=configured_secret,
        crm_data_dir=tmp_path / "crm-private",
        output_dir=tmp_path / "output",
    )
    monkeypatch.setattr(import_routes, "get_settings", lambda: settings)
    application = FastAPI()
    application.state.templates = Jinja2Templates(
        directory=str(Path(__file__).resolve().parents[1] / "app" / "templates_web")
    )
    application.state.auth_session_factory = SessionLocal
    application.state.auth_login_window_seconds = 60
    application.state.login_rate_limiter = configure_authentication(
        application, settings, session_factory=SessionLocal,
    )
    application.include_router(auth_router)
    application.include_router(import_routes.router)

    password = "Controle-CRM-ficticio-123!"
    password_hash = hash_password(password)
    db.add_all([
        User(nome="Operador 1", email="operador1@example.test", senha_hash=password_hash, ativo=True),
        User(nome="Operador 2", email="operador2@example.test", senha_hash=password_hash, ativo=True),
    ])
    db.commit()
    origin = {"Origin": "http://testserver"}
    payload = _workbook(("Empresa teste", "teste@example.test", None))

    def _login(client, email):
        csrf = _hidden(client.get("/login"), "csrf_token")
        response = client.post(
            "/login", headers=origin, data={"email": email, "password": password, "csrf_token": csrf},
        )
        assert response.status_code == 303

    with TestClient(application, follow_redirects=False) as uploader, TestClient(
        application, follow_redirects=False,
    ) as visitor:
        assert uploader.get(IMPORT).status_code == 302
        _login(uploader, "operador1@example.test")
        files = {"file": ("Ficticio.xlsx", payload)}
        assert uploader.post(IMPORT, files=files, headers={"Origin": "https://other.test"}).status_code == 403
        sent = uploader.post(IMPORT, files=files, headers=origin)
        assert sent.status_code == 303
        location = sent.headers["location"]
        stage = _hidden(uploader.get(location), "stage_token")
        assert visitor.get(location).status_code == 302

        _login(visitor, "operador2@example.test")
        assert visitor.get(location).status_code == 400
        assert visitor.post(f"{IMPORT}/mapping", headers=origin, data={"stage_token": stage}).status_code == 400
        mapped = uploader.post(f"{IMPORT}/mapping", headers=origin, data={"stage_token": stage})
        preview = uploader.get(mapped.headers["location"])
        revision = _hidden(preview, "revision_token")
        assert uploader.post(
            f"{IMPORT}/confirm", data={"stage_token": stage, "revision_token": revision, "confirm": "yes"},
        ).status_code == 403
        confirmed = uploader.post(
            f"{IMPORT}/confirm", headers=origin,
            data={"stage_token": stage, "revision_token": revision, "confirm": "yes"},
        )
        assert confirmed.status_code == 303


def test_single_headerless_row_remains_available_for_mapping(crm_client, db):
    client, _ = crm_client
    workbook = Workbook()
    workbook.active.title = SHEETS[0]
    workbook.active.append(("Empresa única", "unica@example.test"))
    workbook.create_sheet(SHEETS[1])
    stream = BytesIO()
    workbook.save(stream)

    _, stage = _upload(client, stream.getvalue())
    no_records = client.post(f"{IMPORT}/mapping", data={"stage_token": stage})
    assert no_records.status_code == 400
    assert "Nenhum registro" in no_records.text
    assert "Corrigir a linha de cabeçalho" in no_records.text
    _map(client, stage, change_headers="yes", header_row_0="0")
    preview = client.get(_map(client, stage, **{"0_name": "0", "0_email": "1"}))
    assert "Empresa única" in preview.text
    assert _confirm(client, stage, _hidden(preview, "revision_token")).status_code == 303
    assert db.scalar(select(CRMCompany.name)) == "Empresa única"


def test_preview_labels_effective_mapped_values_and_normalized_date(crm_client):
    client, _ = crm_client
    headers = (
        "Empresa", "Nome fantasia", "CNPJ", "Segmento", "Cidade", "UF", "Origem", "Observações",
        "Cargo", "Telefone", "WhatsApp", "Observações do contato", "Último contato", "Próxima ação",
        "Data de acompanhamento",
    )
    payload = _workbook(
        (
            "Comércio A", "Com A", "123", "Balanças", "Recife", "PE", "Catálogo", "Anotar observação",
            "Compras", "8144445555", "81911112222", "Checar horário", "2026-12-01T14:45:00", "Retornar",
            "data inválida",
        ),
        headers=headers,
    )
    _, stage = _upload(client, payload)
    preview = client.get(_map(client, stage))
    mapped = preview.text.split("Ver valores originais")[0]
    assert re.search(r"<dt>CNPJ</dt>\s*<dd>123</dd>", mapped)
    assert re.search(r"<dt>Observações da empresa</dt>\s*<dd>Anotar observação</dd>", mapped)
    assert re.search(r"<dt>Observações do contato</dt>\s*<dd>Checar horário</dd>", mapped)
    assert re.search(r"<dt>Último contato</dt>\s*<dd>2026-12-01</dd>", mapped)
    assert re.search(r"<dt>Próxima ação</dt>\s*<dd>Retornar</dd>", mapped)
    assert re.search(r"<dt>Data de acompanhamento</dt>\s*<dd>—</dd>", mapped)
    assert "linha 2 · Catálogo" in mapped
    assert "2026-12-01T14:45:00" in preview.text


def test_rejects_invalid_dot_atoms_and_domains_without_discarding_original(crm_client, db):
    client, _ = crm_client
    invalid = "compras@empresa..test; compras..filial@empresa.test; compras@-empresa.test"
    payload = _workbook(
        ("Endereços inválidos", invalid, "Pessoa de contato"),
        ("Válido", "compras.filial@azul-pesagem.com.test", "Outro contato"),
    )
    _, stage = _upload(client, payload)
    preview = client.get(_map(client, stage, **{"0_contact_name": "2"}))
    assert "sem endereço reconhecido" in preview.text
    assert _confirm(client, stage, _hidden(preview, "revision_token")).status_code == 303
    assert [c.email for c in db.scalars(select(CRMContact).order_by(CRMContact.id))] == [
        "", "compras.filial@azul-pesagem.com.test",
    ]
    company = db.scalar(select(CRMCompany).where(CRMCompany.name == "Endereços inválidos"))
    assert json.loads(company.original_json)["cells"][1]["value"] == invalid


@pytest.mark.parametrize("damaged_archive", [False, True])
def test_reupload_recovers_missing_original_and_preserves_a_divergent_file(crm_client, db, damaged_archive):
    client, data_dir = crm_client
    payload = _workbook(("Empresa anterior", "anterior@example.test", None))
    _, first_stage = _upload(client, payload)
    first = client.get(_map(client, first_stage))
    assert _confirm(client, first_stage, _hidden(first, "revision_token")).status_code == 303
    stored = data_dir / "originals" / f"{hashlib.sha256(payload).hexdigest()}.xlsx"
    if damaged_archive:
        stored.write_bytes(b"arquivo divergente")
    else:
        stored.unlink()

    _, retry_stage = _upload(client, payload)
    retry = client.get(_map(client, retry_stage))
    assert "Recuperar original" in retry.text
    result = _confirm(client, retry_stage, _hidden(retry, "revision_token"))
    if damaged_archive:
        assert result.status_code == 400
        assert "arquivo original divergente" in result.text
        assert stored.read_bytes() == b"arquivo divergente"
    else:
        assert result.status_code == 303
        assert stored.read_bytes() == payload
    assert db.scalar(select(func.count(CRMImport.id))) == 1
    assert db.scalar(select(func.count(CRMCompany.id))) == 1


def test_source_json_preserves_comment_author_and_both_hyperlink_parts(crm_client, db):
    client, _ = crm_client
    payload = _workbook(("Empresa original", "original@example.test", "Detalhe"))
    _, stage = _upload(client, payload)
    preview = client.get(_map(client, stage))
    assert _confirm(client, stage, _hidden(preview, "revision_token")).status_code == 303
    original = json.loads(db.scalar(select(CRMCompany.original_json)))
    comment = original["cells"][2]
    assert comment["comment_author"] == "Planilha de teste"
    assert comment["hyperlink_target"] == "https://example.test/planilha"
    assert comment["hyperlink_location"] == "A1"


def test_upload_removes_only_expired_previews(crm_client):
    client, data_dir = crm_client
    payload = _workbook(("Empresa sintética", "contato@example.test", None))
    expired_url, _ = _upload(client, payload)
    expired_dir = next((data_dir / "previews").iterdir())
    fresh_url, _ = _upload(client, payload)
    expired_at = time.time() - import_routes.PREVIEW_TTL - 5
    os.utime(expired_dir / "lock", (expired_at, expired_at))

    assert "Prévia expirada" in client.get(expired_url).text
    _upload(client, payload)
    assert not expired_dir.exists()
    assert "Prévia expirada" in client.get(expired_url).text
    assert client.get(fresh_url).status_code == 200


def test_stage_reads_and_upload_cleanup_share_a_file_mutex(crm_client):
    client, data_dir = crm_client
    payload = _workbook(("Empresa sintética", "contato@example.test", None))
    mapping_url, _ = _upload(client, payload)
    barrier = Barrier(3)

    def read_preview():
        barrier.wait(timeout=5)
        return client.get(mapping_url).status_code

    def upload():
        barrier.wait(timeout=5)
        return client.post(IMPORT, files={"file": ("Ficticio.xlsx", payload)}).status_code

    with ThreadPoolExecutor(max_workers=2) as executor:
        with FileLock(data_dir / ".import.lock"):
            reading = executor.submit(read_preview)
            uploading = executor.submit(upload)
            barrier.wait(timeout=5)
            for pending in (reading, uploading):
                with pytest.raises(TimeoutError):
                    pending.result(timeout=0.2)
        assert reading.result(timeout=5) == 200
        assert uploading.result(timeout=5) == 303
