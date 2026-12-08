from datetime import date
import hashlib
import re

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import Settings
from app.crm.models import CRMAudit, CRMCompany, CRMContact, CRMImport, CRMProposal
from app.crm.routes import router as crm_router
from app.db import SessionLocal
from app.main import app
from app.models import Client, ClientCampaignContact, Proposal, ServiceCall, User
from app.security.auth import configure_authentication
from app.security.passwords import hash_password
from app.security.routes import router as auth_router


ORIGIN = {"Origin": "http://testserver"}
BASE = "/web/crm"


@pytest.fixture
def http():
    return TestClient(app, follow_redirects=False)


def _company(http, name="Balanças & Cia", **fields):
    response = http.post(
        f"{BASE}/companies/new", headers=ORIGIN, data={"name": name, **fields}
    )
    assert response.status_code == 303, response.text
    return response.headers["location"]


def _authenticated_client(db, data_dir):
    password = "Senha-ficticia-para-CRM456!"
    user = User(nome="Operador CRM", email="operator@example.test", senha_hash=hash_password(password))
    db.add(user)
    db.commit()

    application = FastAPI()
    settings = Settings(auth_enabled=True, auth_session_secret="test-secret-for-crm-web-client-456", crm_data_dir=data_dir)
    application.state.settings = settings
    application.state.templates = app.state.templates
    application.state.auth_session_factory = SessionLocal
    application.state.login_rate_limiter = configure_authentication(application, settings, session_factory=SessionLocal)
    application.include_router(auth_router)
    application.include_router(crm_router)
    client = TestClient(application, follow_redirects=False)
    assert client.get(f"{BASE}/review").status_code == 302

    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text)
    assert token
    login = client.post("/login", headers=ORIGIN, data={
        "email": user.email, "password": password, "csrf_token": token[1],
    })
    assert login.status_code == 303
    return client


def test_register_search_and_confirm_classification(http, db):
    assert http.get(BASE).status_code == 200
    company = _company(http, city="Recife", segment="Logística", status="Cliente ativo")
    other = _company(http, name="Balanças Pernambuco", city="Olinda")

    detail = http.get(company)
    assert detail.status_code == 200
    assert "A revisar" in detail.text
    search = http.get(
        f"{BASE}/companies", params={"q": "CIA", "city": "Recife", "status": "A revisar"}
    )
    assert "Balanças &amp; Cia" in search.text
    assert "Balanças Pernambuco" not in search.text

    queue = http.get(f"{BASE}/review")
    assert company in queue.text and other not in queue.text
    assert http.post(f"{company}/classify", headers=ORIGIN, data={"status": ""}).status_code == 400
    response = http.post(
        f"{company}/classify", headers=ORIGIN, data={"status": "Cliente ativo"}
    )
    assert response.status_code == 303
    assert company not in http.get(f"{BASE}/review").text
    assert "Cliente ativo" in http.get(company).text

    saved = db.get(CRMCompany, int(company.rsplit("/", 1)[-1]))
    assert saved.reviewed_at
    events = db.scalars(select(CRMAudit.event).where(CRMAudit.company_id == saved.id)).all()
    assert any("Classificação" in event for event in events)


def test_guided_review_saves_one_company_and_confirms_it_once(db, tmp_path):
    http = _authenticated_client(db, tmp_path)
    review_url = f"{BASE}/review"
    first = _company(http, name="Primeira Balança", notes="Conferir após a calibração.")
    second = _company(http, name="Segunda Balança")
    confirmation = "Classificação salva"

    queue = http.get(review_url)
    assert queue.status_code == 200
    assert "2 empresas a revisar" in queue.text
    assert f'action="{first}/classify"' in queue.text
    assert f'action="{second}/classify"' not in queue.text
    assert "Segunda Balança" not in queue.text
    assert "Conferir após a calibração." in queue.text
    assert "Salvar e revisar a próxima" in queue.text
    assert confirmation not in queue.text

    invalid = http.post(f"{first}/classify", headers=ORIGIN, data={"return_to": "review"})
    assert invalid.status_code == 400
    unchanged = http.get(review_url).text
    assert f'action="{first}/classify"' in unchanged
    assert confirmation not in unchanged

    saved = http.post(f"{first}/classify", headers=ORIGIN, data={
        "status": "Cliente ativo", "return_to": "review",
    })
    assert saved.status_code == 303
    assert saved.headers["location"] == review_url
    next_record = http.get(saved.headers["location"]).text
    assert confirmation in next_record
    assert "1 empresa a revisar" in next_record
    assert f'action="{second}/classify"' in next_record
    assert f'action="{first}/classify"' not in next_record
    assert "Segunda Balança" in next_record
    assert "A revisar" in next_record
    assert confirmation not in http.get(review_url).text
    assert dict(db.execute(select(CRMCompany.name, CRMCompany.status)).all()) == {
        "Primeira Balança": "Cliente ativo",
        "Segunda Balança": "A revisar",
    }

    stale = http.post(f"{first}/classify", headers=ORIGIN, data={
        "status": "Não prospectar", "return_to": "review",
    })
    assert stale.status_code == 409
    assert 'href="/web/crm/review">Voltar à fila' in stale.text
    assert f'href="{first}#classificacao">Abrir ficha e corrigir' in stale.text
    assert confirmation not in http.get(review_url).text

    last = http.post(f"{second}/classify", headers=ORIGIN, data={
        "status": "Não prospectar", "return_to": "review",
    })
    assert last.status_code == 303
    empty = http.get(review_url).text
    assert "Fila de revisão concluída" in empty
    assert confirmation in empty
    assert '/classify"' not in empty
    assert confirmation not in http.get(review_url).text


def test_editing_preserves_original_and_requires_separate_classification(http, db):
    company = _company(http)
    company_id = int(company.rsplit("/", 1)[-1])
    saved = db.get(CRMCompany, company_id)
    source = '{"source_cell":"Original irrepetível <script>"}'
    saved.original_json = source
    db.commit()

    response = http.post(
        f"{company}/edit",
        headers=ORIGIN,
        data={"name": "Razão corrigida", "city": "Olinda", "status": "Cliente ativo"},
    )
    assert response.status_code == 303
    db.refresh(saved)
    assert saved.name == "Razão corrigida"
    assert saved.status == "A revisar"
    assert saved.original_json == source
    detail = http.get(company).text
    assert "Original irrepetível &lt;script&gt;" in detail
    assert f'action="/web/crm/companies/{company_id}/classify"' in detail
    assert "Razão corrigida" in http.get(f"{BASE}/review").text


@pytest.mark.parametrize("origin", [{}, {"Origin": "http://outside.example"}])
def test_crm_form_rejects_missing_or_cross_origin(http, origin):
    response = http.post(f"{BASE}/companies/new", headers=origin, data={"name": "Invasão"})
    assert response.status_code == 403


def test_register_contact_proposal_and_interactions(http, db):
    company = _company(http)
    other = _company(http, name="Outra empresa")
    for path in (company, other):
        form = {"name": "Contato Comercial", "email": "comercial@example.test"}
        response = http.post(f"{path}/contacts/new", headers=ORIGIN, data=form)
        assert response.status_code == 303, response.text

    contact_id = db.scalar(select(CRMContact.id).where(CRMContact.company_id == int(company.rsplit("/", 1)[-1])))
    response = http.post(
        f"{other}/contacts/{contact_id}/edit", headers=ORIGIN, data={"name": "Errado"}
    )
    assert response.status_code == 404
    detail = http.get(company).text
    assert "Outra empresa" in detail and "E-mail repetido" in detail
    assert int(db.scalar(select(func.count()).select_from(ClientCampaignContact))) == 0

    response = http.post(
        f"{company}/proposals/new",
        headers=ORIGIN,
        data={"description": "Calibração legada", "amount": "1.250,50", "kind": "Proposta"},
    )
    assert response.status_code == 303, response.text
    assert db.scalar(select(CRMProposal.amount_cents)) == 125050

    for kind, day, note in [
        ("Contato feito", "2026-11-17", "Falou com a equipe"),
        ("Nota interna", "2026-11-18", "Organizar visita"),
    ]:
        response = http.post(
            f"{company}/interactions/new", headers=ORIGIN,
            data={"kind": kind, "date": day, "notes": note, "next_action": "Ligar", "follow_up_date": "2026-12-03"},
        )
        assert response.status_code == 303, response.text
    saved = db.get(CRMCompany, int(company.rsplit("/", 1)[-1]))
    assert saved.last_contact == "2026-11-17"
    assert saved.next_action == "Ligar"
    detail = http.get(company).text
    assert "Calibração legada" in detail and "Organizar visita" in detail


def test_existing_client_history_requires_explicit_link(http, db):
    client = Client(razao_social="Balanças & Cia", cnpj="CNPJ existente")
    stranger = Client(razao_social="Cliente sem vínculo")
    user = User(nome="Equipe CRM", email="crm@example.test", senha_hash="unused")
    db.add_all([client, stranger, user])
    db.flush()
    proposal = Proposal(client_id=client.id, user_id=user.id, numero=318, objeto_texto="Objeto técnico único")
    unrelated = Proposal(client_id=stranger.id, user_id=user.id, numero=319, objeto_texto="Histórico alheio")
    service = ServiceCall(client_id=client.id, opened_on=date(2026, 12, 2), summary="Atendimento técnico único")
    db.add_all([proposal, unrelated, service])
    db.commit()

    company = _company(http, cnpj="CNPJ do CRM")
    assert 'label="Mesmo nome ou CNPJ"' in http.get(company).text
    assert "Atendimento técnico único" not in http.get(company).text
    assert http.post(f"{company}/link-client", headers=ORIGIN, data={"client_id": client.id}).status_code == 400
    response = http.post(
        f"{company}/link-client", headers=ORIGIN, data={"client_id": client.id, "confirmed": "yes"}
    )
    assert response.status_code == 303, response.text
    detail = http.get(company).text
    assert f'/web/proposals/{proposal.id}"' in detail
    assert f'/web/proposals/new?client_id={client.id}"' in detail
    assert f'/web/services/{service.id}"' in detail
    assert "Histórico alheio" not in detail
    db.refresh(client)
    assert client.cnpj == "CNPJ existente"

    other = _company(http, name="Outra empresa")
    conflict = http.post(
        f"{other}/link-client", headers=ORIGIN, data={"client_id": client.id, "confirmed": "yes"}
    )
    assert conflict.status_code in {400, 409}


def test_new_master_client_is_created_once_without_campaign_contact(http, db):
    company = _company(http, city="Recife", state="PE", cnpj="00.111.111/0001-22")
    assert http.post(f"{company}/create-client", headers=ORIGIN).status_code == 400
    for _ in range(2):
        response = http.post(f"{company}/create-client", headers=ORIGIN, data={"confirmed": "yes"})
        assert response.status_code == 303, response.text

    client = db.scalars(select(Client)).one()
    saved = db.get(CRMCompany, int(company.rsplit("/", 1)[-1]))
    assert saved.client_id == client.id
    assert client.razao_social == "Balanças & Cia" and client.cidade_uf == "Recife/PE"
    assert int(db.scalar(select(func.count()).select_from(ClientCampaignContact))) == 0


def test_add_existing_client_to_crm_from_client_record(http, db):
    client = Client(razao_social="Cliente histórico", cnpj="1299", cidade_uf="Recife/PE", telefone="9999")
    db.add(client)
    db.commit()
    form_url = f"{BASE}/companies/new?client_id={client.id}"
    form = http.get(form_url)
    assert form.status_code == 200
    assert 'value="Cliente histórico"' in form.text and 'value="9999"' in form.text

    assert db.scalar(select(func.count()).select_from(CRMCompany)) == 0
    fields = {"client_id": client.id, "name": client.razao_social, "contact_phone": "9999"}
    response = http.post(f"{BASE}/companies/new", headers=ORIGIN, data=fields)
    assert response.status_code == 400
    assert db.scalar(select(func.count()).select_from(CRMCompany)) == 0
    response = http.post(f"{BASE}/companies/new", headers=ORIGIN, data={**fields, "confirmed": "yes"})
    assert response.status_code == 303, response.text
    assert db.scalars(select(CRMCompany)).one().client_id == client.id
    assert db.scalars(select(CRMContact)).one().phone == "9999"
    follow = http.get(form_url)
    assert follow.status_code == 303 and follow.headers["location"] == response.headers["location"]


def test_download_originals_requires_session_and_uses_archive_checksum(db, tmp_path):
    checksum = hashlib.sha256(b"original workbook bytes").hexdigest()
    originals = tmp_path / "originals"
    originals.mkdir()
    original = originals / f"{checksum}.xlsx"
    original.write_bytes(b"original workbook bytes")
    item = CRMImport(filename="Lista original.xlsx", checksum=checksum, row_count=1)
    db.add(item)
    db.commit()

    download_url = f"{BASE}/originals/{item.id}"
    http = _authenticated_client(db, tmp_path)
    anonymous = TestClient(http.app, follow_redirects=False)
    assert anonymous.get(download_url).status_code == 302
    response = http.get(download_url)
    assert response.status_code == 200
    assert response.content == b"original workbook bytes"
    assert "Lista%20original.xlsx" in response.headers["content-disposition"]
    original.write_bytes(b"corrupted workbook")
    assert http.get(download_url).status_code == 409
    original.unlink()
    external = tmp_path / "external.xlsx"
    external.write_bytes(b"original workbook bytes")
    original.symlink_to(external)
    assert http.get(download_url).status_code == 409
    original.unlink()
    assert http.get(f"{BASE}/originals/{item.id}").status_code == 404


def test_stale_review_form_does_not_overwrite_an_existing_classification(http):
    company = _company(http)
    first = {"status": "Cliente ativo", "return_to": "review"}
    second = {"status": "Não prospectar", "return_to": "review"}
    assert http.post(f"{company}/classify", headers=ORIGIN, data=first).status_code == 303
    stale = http.post(f"{company}/classify", headers=ORIGIN, data=second)
    assert stale.status_code == 409
    assert 'primary">Cliente ativo</span>' in http.get(company).text
