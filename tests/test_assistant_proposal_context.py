from datetime import date, datetime
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models import Client, InboxEmail, Lancamento, Proposal, ServiceCall, User


@pytest.fixture
def records(db):
    first = Client(razao_social="Empresa Alfa", cnpj="1")
    second = Client(razao_social="Empresa Beta", cnpj="2")
    user = User(nome="Responsável", email="teste@example.invalid", senha_hash="test")
    db.add_all([first, second, user])
    db.flush()
    call = ServiceCall(client_id=first.id, summary="Inspeção da balança A", opened_on=date(2026, 12, 7))
    extra = ServiceCall(client_id=first.id, summary="Inspeção da balança B", opened_on=date(2026, 12, 7))
    other = ServiceCall(client_id=second.id, summary="Troca do indicador", opened_on=date(2026, 12, 7))
    proposal = Proposal(client_id=first.id, user_id=user.id, numero=1, objeto_texto="Objeto anterior")
    db.add_all([call, extra, other, proposal])
    db.flush()
    now = datetime(2026, 12, 7)
    email = InboxEmail(provider="fake", mailbox_key="fake", reference="note", received_at=now, last_seen_at=now, seen=False)
    item = Lancamento(tipo="receber", descricao="Conta", client_id=first.id, proposal_id=proposal.id, valor=100, data_vencimento=now.date())
    db.add_all([email, item])
    db.commit()
    return SimpleNamespace(first=first, second=second, call=call, extra=extra, other=other, proposal=proposal, item=item, email=email)


def test_service_form_prefills_verified_source_without_creating_proposal(db, records):
    with TestClient(app) as browser:
        response = browser.get(f"/web/proposals/new?service_call_id={records.call.id}")
    assert response.status_code == 200
    assert response.context["form_data"]["client_id"] == str(records.first.id)
    assert response.context["form_data"]["objeto_tipo"] == "outro"
    assert response.context["form_data"]["objeto_texto"] == records.call.summary
    assert response.context["service_source"].id == records.call.id
    assert f"Chamado #{records.call.id}" in response.text
    assert db.query(Proposal).count() == 1


def test_service_form_does_not_mix_clients_or_override_a_revision(records):
    with TestClient(app) as browser:
        wrong = browser.get(f"/web/proposals/new?service_call_id={records.call.id}&client_id={records.second.id}&load_last=1")
        same = browser.get(f"/web/proposals/new?service_call_id={records.call.id}&load_last=1")
        revision = browser.get(f"/web/proposals/new?service_call_id={records.other.id}&revision_from={records.proposal.id}")
    assert wrong.context["form_data"]["client_id"] == ""
    assert wrong.context["service_source"] is None
    assert same.context["form_data"]["objeto_texto"] == records.call.summary
    assert same.context["service_source"].id == records.call.id
    assert revision.context["create_mode"] == "revision"
    assert revision.context["form_data"]["objeto_texto"] == records.proposal.objeto_texto
    assert revision.context["service_source"] is None


def test_page_context_validates_existence_and_relation(db, records):
    from app.assistant.contracts import AssistantPageContext
    from app.assistant.page_context import validate_page_context

    context = AssistantPageContext(
        service_call_id=records.call.id, proposal_id=records.proposal.id,
        lancamento_id=records.item.id, email_id=records.email.id,
    )
    checked = validate_page_context(db, context)
    assert checked.client_id == records.first.id
    assert checked.email_id == records.email.id
    assert context.client_id is None
    with pytest.raises(ValueError, match="cliente"):
        validate_page_context(db, context.model_copy(update={"client_id": records.second.id}))
    with pytest.raises(ValueError, match="e-mail"):
        validate_page_context(db, context.model_copy(update={"email_id": records.email.id + 1}))


def test_service_proposal_uses_explicit_grounded_identifiers_before_context(db, records):
    from app.assistant.contracts import AssistantPageContext, PrepareServiceProposalCommand
    from app.assistant.proposals import prepare_service_proposal

    context = AssistantPageContext(client_id=records.first.id, service_call_id=records.call.id)
    command = PrepareServiceProposalCommand(service_call_id=records.other.id)
    message, url = prepare_service_proposal(db, command, f"Prepare orçamento para o chamado #{records.other.id}.", context)
    assert url == f"/web/proposals/new?client_id={records.second.id}&service_call_id={records.other.id}"
    assert "formulário" in message and "preços" in message

    _, url = prepare_service_proposal(db, command, "Prepare a proposta deste chamado.", context)
    assert url == f"/web/proposals/new?client_id={records.first.id}&service_call_id={records.call.id}"

    command = PrepareServiceProposalCommand(client_name="Empresa Alfa")
    message, url = prepare_service_proposal(db, command, "Prepare proposta para Empresa Alfa.", AssistantPageContext())
    assert url is None
    assert f"#{records.call.id}" in message and f"#{records.extra.id}" in message


def test_service_proposal_subject_overrides_context_and_conflict_needs_choice(db, records):
    from app.assistant.contracts import AssistantPageContext, PrepareServiceProposalCommand
    from app.assistant.proposals import prepare_service_proposal

    context = AssistantPageContext(service_call_id=records.call.id)
    command = PrepareServiceProposalCommand(subject="troca do indicador")
    _, url = prepare_service_proposal(db, command, "Prepare proposta para troca do indicador", context)
    assert url == f"/web/proposals/new?client_id={records.second.id}&service_call_id={records.other.id}"

    command = PrepareServiceProposalCommand(client_name="Empresa Alfa")
    message, url = prepare_service_proposal(
        db, command, f"Prepare proposta para o chamado #{records.other.id} da Empresa Alfa", context,
    )
    assert url is None
    assert "cliente" in message


def test_service_form_rechecks_source_when_submitted(db, records):
    with TestClient(app) as browser:
        mismatch = browser.post(
            "/web/proposals/new",
            data={"client_id": records.second.id, "user_id": records.proposal.user_id, "service_call_id": records.call.id},
            follow_redirects=False,
        )
        correction = browser.post(
            "/web/proposals/new",
            data={"client_id": records.first.id, "user_id": "", "service_call_id": records.call.id},
        )
    assert mismatch.status_code == 303
    assert "chamado" in mismatch.headers["location"].lower()
    assert "service_call_id=" not in mismatch.headers["location"]
    assert correction.context["service_source"].id == records.call.id
    assert db.query(Proposal).count() == 1


def test_service_proposal_rejects_multiple_or_unrelated_identifiers(db, records):
    from app.assistant.contracts import PrepareServiceProposalCommand
    from app.assistant.proposals import prepare_service_proposal

    command = PrepareServiceProposalCommand(service_call_id=records.call.id)
    message, url = prepare_service_proposal(
        db, command, f"Prepare proposta para os chamados #{records.call.id} e #{records.extra.id}.", None,
    )
    assert url is None and "mencionados" in message
    _, url = prepare_service_proposal(db, command, f"Revise a proposta #{records.call.id}.", None)
    assert url is None


def test_rendered_service_form_retains_source_in_post_and_history_shortcut(db, records):
    from lxml import html

    with TestClient(app) as browser:
        response = browser.get(f"/web/proposals/new?service_call_id={records.call.id}")
        page = html.fromstring(response.content)
        form = page.forms[[element.get("id") for element in page.forms].index("proposalForm")]
        values = dict(form.form_values())
        assert values.get("service_call_id") == str(records.call.id)
        mismatch = browser.post(form.action, data=values | {"client_id": str(records.second.id)}, follow_redirects=False)
        assert mismatch.status_code == 303 and "chamado" in mismatch.headers["location"].lower()
        shortcut = page.get_element_by_id("btnLoadLast").get("href")
        last = browser.get(shortcut)
        assert last.context["service_source"].id == records.call.id
        assert last.context["form_data"]["objeto_texto"] == records.call.summary
        assert db.query(Proposal).count() == 1
