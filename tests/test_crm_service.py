import json

import pytest
from sqlalchemy import select

from app.crm.domain import STATUSES, extract_emails, validate_date, warnings_for
from app.crm.models import CRMAudit, CRMCompany, CRMContact
from app.crm.service import (
    create_company,
    link_company_to_client,
    record_audit,
    validate_company,
    validate_contact,
    validate_interaction,
    validate_proposal,
)
from app.models import Client, ClientCampaignContact


def test_create_company_validates_classification_and_audits_without_autolinking(db):
    client = Client(razao_social="AD Balanças", cnpj="00012")
    db.add(client)
    db.flush()
    company = create_company(db, {"name": " AD Balanças ", "cnpj": "00012", "status": "Cliente ativo", "client_id": client.id})
    db.flush()

    assert company.name == "AD Balanças"
    assert company.reviewed_at
    assert company.client_id is None
    assert company.source_company_id is None
    audit = db.scalar(select(CRMAudit).where(CRMAudit.company_id == company.id))
    assert audit.event == "Empresa cadastrada"
    assert json.loads(audit.changes_json)["after"]["status"] == "Cliente ativo"
    db.rollback()
    assert db.scalars(select(CRMCompany)).all() == []


def test_status_must_be_chosen_and_review_is_independent_of_contact_validation():
    with pytest.raises(ValueError, match="Relacionamento"):
        validate_company({"name": "Empresa"})
    for status in STATUSES:
        assert validate_company({"name": "Empresa", "status": status})["status"] == status
    assert validate_company({"name": "Empresa", "status": "A revisar"})["reviewed_at"] is None


def test_rejects_invalid_follow_up_and_company_name():
    with pytest.raises(ValueError, match="nome da empresa"):
        validate_company({"name": " ", "status": "A revisar"})
    with pytest.raises(ValueError, match="próxima ação"):
        validate_company({"name": "Empresa", "status": "A revisar", "follow_up_date": "2026-12-30"})
    with pytest.raises(ValueError, match="data válida"):
        validate_company({"name": "Empresa", "status": "A revisar", "last_contact": "20261230"})


def test_contact_validation_and_email_warning_follow_legacy_rules():
    assert validate_contact({"email": " vendas@empresa.invalid ", "validation": "Antigo"})["email"] == "vendas@empresa.invalid"
    with pytest.raises(ValueError, match="Informe um e-mail"):
        validate_contact({"email": "contato@empresa.invalid; teste@empresa.invalid", "validation": "A validar"})
    with pytest.raises(ValueError, match="Informe ao menos"):
        validate_contact({"validation": "A validar"})
    assert extract_emails("joão@empresa.invalid; Vendas@empresa.invalid vendas@empresa.invalid") == ["Vendas@empresa.invalid"]
    assert "Endereço genérico — confirmar destinatário" in warnings_for("vendas@empresa.invalid")


def test_proposal_preserves_optional_date_and_converts_display_amount():
    data = {"kind": "Proposta", "description": "Produto", "status": "A confirmar"}
    assert validate_proposal(data | {"amount": "R$ 1.250,50"})["amount_cents"] == 125050
    assert validate_proposal(data)["amount_cents"] is None
    with pytest.raises(ValueError, match="Valor"):
        validate_proposal(data | {"amount": "99,999"})
    with pytest.raises(ValueError, match="serviço ou equipamento"):
        validate_proposal(data | {"description": ""})


def test_interaction_validates_required_date_notes_and_next_action():
    data = {"kind": "Nota interna", "date": "2026-12-04", "notes": "Anotação"}
    assert validate_interaction(data)["date"] == "2026-12-04"
    assert validate_date("2024-02-29") == "2024-02-29"
    with pytest.raises(ValueError, match="relato"):
        validate_interaction(data | {"notes": ""})
    with pytest.raises(ValueError, match="próxima ação"):
        validate_interaction(data | {"follow_up_date": "2026-12-14"})


def test_explicit_link_is_audited_and_creates_no_promotional_contacts(db):
    client = Client(razao_social="Prospecção")
    db.add(client)
    company = create_company(db, {"name": "Prospecção", "status": "Prospect novo"})
    db.add(CRMContact(company_id=company.id, email="teste@empresa.invalid"))
    db.flush()

    with pytest.raises(ValueError, match="Confirme"):
        link_company_to_client(db, company, client.id, confirmed=False)
    assert company.client_id is None

    link_company_to_client(db, company, client.id, confirmed=True)
    second_company = create_company(db, {"name": "Prospecção", "status": "A revisar"})
    with pytest.raises(ValueError, match="vinculado"):
        link_company_to_client(db, second_company, client.id, confirmed=True)
    db.flush()

    assert company.client_id == client.id
    assert second_company.client_id is None
    entries = db.scalars(select(CRMAudit).where(CRMAudit.company_id == company.id).order_by(CRMAudit.id)).all()
    assert json.loads(entries[-1].changes_json) == {"before": {"client_id": None}, "after": {"client_id": client.id}}
    assert db.scalars(select(ClientCampaignContact)).all() == []


def test_audit_preserves_before_and_after_unicode(db):
    company = create_company(db, {"name": "Empresa", "status": "A revisar"})
    entry = record_audit(db, company.id, "Alteração", {"notes": "Inicial"}, {"notes": "Revisão"})
    db.flush()
    assert json.loads(entry.changes_json) == {"before": {"notes": "Inicial"}, "after": {"notes": "Revisão"}}
    assert entry.source_audit_id is None
