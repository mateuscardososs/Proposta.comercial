from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
import re
from threading import Barrier, local
from zoneinfo import ZoneInfo

import pytest
from fastapi import FastAPI
from fastapi.templating import Jinja2Templates
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings, get_settings
from app.db import Base, get_db
from app.main import app
from app.models import (
    AssistantAction,
    AssistantConversation,
    Client,
    Proposal,
    ServiceCall,
    ServiceEvent,
    ServiceTaskLink,
    ServiceWorkflowStep,
    ServiceWorkflowTransition,
    Task,
    User,
)
from app.routers import services
from app.security.auth import configure_authentication
from app.security.passwords import hash_password
from app.security.routes import router as auth_router


@pytest.fixture(autouse=True)
def reset_database():
    """Keep this route suite off the shared test database."""
    yield


@pytest.fixture
def route_db(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'service-routes.sqlite3'}")
    Base.metadata.create_all(engine)

    def override_db():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    try:
        with Session(engine) as session:
            yield session
    finally:
        app.dependency_overrides.pop(get_db, None)
        engine.dispose()


def _count_selects(engine, request):
    statements = []

    def collect(_connection, _cursor, statement, _parameters, _context, _executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            statements.append(statement)

    event.listen(engine, "before_cursor_execute", collect)
    try:
        response = request()
    finally:
        event.remove(engine, "before_cursor_execute", collect)
    return response, statements


def _call(db, name, summary, opened_on, *, execution="not_started", administration="open"):
    client = Client(razao_social=name)
    db.add(client)
    db.flush()
    call = ServiceCall(
        client_id=client.id,
        summary=summary,
        opened_on=opened_on,
        execution_status=execution,
        administrative_status=administration,
    )
    db.add(call)
    db.flush()
    for kind in ("report", "proposal", "proposal_sent", "invoice", "receipt"):
        db.add(ServiceWorkflowStep(service_call_id=call.id, step_type=kind))
    db.flush()
    return call


def _action(db, conversation, number):
    action = AssistantAction(
        conversation_id=conversation.id,
        request_id=f"route-{number}",
        confirmation_token_hash=f"route-hash-{number}",
        action_type="register_service_event",
        status="confirmed",
    )
    db.add(action)
    db.flush()
    return action


def test_service_list_shows_current_independent_states_and_detail_links(route_db):
    older = _call(route_db, "Cliente Alfa", "Calibrar balanca", date(2026, 9, 20))
    newer = _call(
        route_db,
        "Cliente Beta",
        "Verificar bancada",
        date(2026, 10, 1),
        execution="completed",
        administration="open",
    )
    for number in range(4):
        _call(
            route_db,
            f"Cliente Extra {number}",
            f"Servico {number}",
            date(2026, 9, 10 + number),
        )
    older_id, newer_id = older.id, newer.id
    route_db.commit()

    response, selects = _count_selects(route_db.get_bind(), lambda: TestClient(app).get("/web/services"))

    assert response.status_code == 200
    assert response.text.index("Cliente Beta") < response.text.index("Cliente Alfa")
    assert "Execucao tecnica" in response.text
    assert "Situacao administrativa" in response.text
    assert "Concluida" in response.text
    assert "Aberta" in response.text
    assert f'href="/web/services/{older_id}"' in response.text
    assert f'href="/web/services/{newer_id}"' in response.text
    assert 'href="/web/services" aria-label="Serviços" title="Serviços" aria-current="page" class="active"' in response.text
    assert 'href="/web/services/new"' in response.text
    assert "<form" not in response.text.split("<main", 1)[1].split("</main>", 1)[0]
    assert len(selects) <= 4, f"Lista executou {len(selects)} SELECTs para seis chamados"


def test_service_list_pages_all_calls_with_stable_order_and_full_count(route_db):
    customer = Client(razao_social="Cliente sintético com muitos chamados")
    route_db.add(customer)
    route_db.flush()
    for index in range(54):
        route_db.add(ServiceCall(
            client_id=customer.id,
            summary=f"Chamado de paginação {index:02d}",
            opened_on=date(2026, 10, 1),
        ))
    route_db.commit()

    with TestClient(app) as browser:
        first = browser.get("/web/services")
        second = browser.get("/web/services?page=2")
        after_last = browser.get("/web/services?page=100")

    assert first.status_code == second.status_code == after_last.status_code == 200
    assert "54 chamados" in first.text
    assert "54 chamados" in second.text
    assert "Página 1 de 2" in first.text
    assert "Página 2 de 2" in second.text
    assert 'href="?page=2"' in first.text
    assert 'href="?page=1"' in second.text
    assert re.findall(r"Chamado de paginação (\d+)", first.text) == [
        f"{index:02d}" for index in range(53, 3, -1)
    ]
    assert re.findall(r"Chamado de paginação (\d+)", second.text) == ["03", "02", "01", "00"]
    assert re.findall(r"Chamado de paginação (\d+)", after_last.text) == ["03", "02", "01", "00"]


def test_service_detail_shows_projection_original_correction_and_transition_history(
    route_db,
):
    call = _call(
        route_db,
        "Cliente Historico",
        "Inspecao de equipamento",
        date(2026, 10, 1),
        execution="in_progress",
    )
    conversation = AssistantConversation()
    route_db.add(conversation)
    route_db.flush()
    first_action = _action(route_db, conversation, 1)
    second_action = _action(route_db, conversation, 2)
    correction_action = _action(route_db, conversation, 3)
    first = ServiceEvent(
        service_call_id=call.id,
        assistant_action_id=first_action.id,
        conversation_id=conversation.id,
        event_type="inspection",
        occurred_on=date(2026, 10, 1),
        description="Fato inicial registrado",
    )
    later = ServiceEvent(
        service_call_id=call.id,
        assistant_action_id=second_action.id,
        conversation_id=conversation.id,
        event_type="execution_completed",
        occurred_on=date(2026, 10, 3),
        description="Conclusao original registrada",
    )
    route_db.add_all([first, later])
    route_db.flush()
    correction = ServiceEvent(
        service_call_id=call.id,
        assistant_action_id=correction_action.id,
        conversation_id=conversation.id,
        event_type="correction",
        occurred_on=date(2026, 10, 4),
        description="Motivo da correcao",
        correction_reason="Motivo da correcao",
        supersedes_event_id=later.id,
        corrected_event_type="execution_started",
        corrected_description="Execucao iniciada corretamente",
    )
    route_db.add(correction)
    report = next(step for step in call.workflow_steps if step.step_type == "report")
    report.status = "waiting_customer"
    route_db.add_all(
        [
            ServiceWorkflowTransition(
                service_call_id=call.id,
                step_type="report",
                previous_status="unknown",
                new_status="pending",
                observation="Preparar relatorio",
                service_event_id=first.id,
                assistant_action_id=first_action.id,
            ),
            ServiceWorkflowTransition(
                service_call_id=call.id,
                step_type="report",
                previous_status="pending",
                new_status="waiting_customer",
                observation="Aguardar aprovacao",
                service_event_id=later.id,
                assistant_action_id=second_action.id,
            ),
        ]
    )
    task = Task(titulo="Retornar ao cliente", status="a_fazer", ordem=0)
    extra_tasks = [Task(titulo=f"Lembrete {number}", status="a_fazer", ordem=number) for number in (1, 2)]
    route_db.add_all([task, *extra_tasks])
    route_db.flush()
    route_db.add_all(
        ServiceTaskLink(
            service_call_id=call.id,
            task_id=item.id,
            assistant_action_id=first_action.id,
        )
        for item in [task, *extra_tasks]
    )
    call_id, first_id, later_id = call.id, first.id, later.id
    first_action_id, second_action_id, task_id = (
        first_action.id,
        second_action.id,
        task.id,
    )
    route_db.commit()

    response, selects = _count_selects(route_db.get_bind(), lambda: TestClient(app).get(f"/web/services/{call_id}"))

    assert response.status_code == 200
    assert "Cliente Historico" in response.text
    assert "Execucao tecnica" in response.text
    assert "Em andamento" in response.text
    assert "Situacao administrativa" in response.text
    assert "Aberta" in response.text
    for label in ("Relatorio", "Proposta", "Proposta enviada", "Nota fiscal", "Recibo"):
        assert label in response.text
    assert "Aguardando cliente" in response.text
    assert response.text.index("Fato inicial registrado") < response.text.index("Conclusao original registrada")
    assert response.text.index("Conclusao original registrada") < response.text.index("Motivo da correcao")
    assert "Execucao iniciada corretamente" in response.text
    assert f"#{later_id}" in response.text
    transition_table = response.text.split('<h2 class="card-title">Historico das etapas</h2>', 1)[1].split("</table>", 1)[0]
    rows = re.findall(r"<tr>(.*?)</tr>", transition_table.split("<tbody>", 1)[1], flags=re.S)
    assert len(rows) == 2
    for row, previous, new, observation, action_id, event_id in (
        (
            rows[0],
            "Desconhecida",
            "Pendente",
            "Preparar relatorio",
            first_action_id,
            first_id,
        ),
        (
            rows[1],
            "Pendente",
            "Aguardando cliente",
            "Aguardar aprovacao",
            second_action_id,
            later_id,
        ),
    ):
        cells = re.findall(r"<td>(.*?)</td>", row, flags=re.S)
        assert len(cells) == 6
        assert cells[1].strip() == "Relatorio"
        assert cells[2].strip() == previous
        assert cells[3].strip() == new
        assert cells[4].strip() == observation
        assert cells[5].strip() == f"Acao confirmada #{action_id} · Evento #{event_id}"
    assert f'href="/web/board/{task_id}/edit"' in response.text
    assert "<form" not in response.text.split("<main", 1)[1].split("</main>", 1)[0]
    assert len(selects) <= 7, f"Detalhe executou {len(selects)} SELECTs para tres lembretes"


def test_service_detail_returns_404_for_unknown_call(route_db):
    response = TestClient(app).get("/web/services/9999")
    assert response.status_code == 404


@pytest.fixture
def authenticated_service_app(route_db):
    test_app = FastAPI()
    test_app.state.templates = Jinja2Templates(
        directory=str(Path(__file__).parents[1] / "app" / "templates_web")
    )
    factory = sessionmaker(bind=route_db.get_bind())
    test_app.state.auth_session_factory = factory
    test_app.state.auth_login_window_seconds = 3600
    test_app.state.login_rate_limiter = configure_authentication(
        test_app,
        Settings(
            auth_enabled=True,
            auth_session_secret="synthetic-session-secret-for-service-form-tests",
        ),
        session_factory=factory,
    )
    test_app.dependency_overrides[get_db] = app.dependency_overrides[get_db]
    test_app.include_router(auth_router)
    test_app.include_router(services.router)
    user = User(
        nome="Operador sintético",
        email="servico@example.test",
        senha_hash=hash_password("Synthetic-Service-Password-42!"),
        ativo=True,
    )
    route_db.add(user)
    route_db.commit()
    return test_app, user.id


def _hidden_field(text, name):
    match = re.search(fr'name="{name}" value="([^"]+)"', text)
    assert match, f"Campo oculto ausente: {name}"
    return match.group(1)


def _open_manual_service_form(client):
    login = client.get("/login")
    signed_in = client.post(
        "/login",
        headers={"origin": "http://testserver"},
        data={
            "email": "servico@example.test",
            "password": "Synthetic-Service-Password-42!",
            "csrf_token": _hidden_field(login.text, "csrf_token"),
        },
    )
    assert signed_in.status_code == 303
    form = client.get("/web/services/new")
    assert form.status_code == 200
    return form


def _service_fields(form, client_id):
    today = datetime.now(ZoneInfo(get_settings().assistant_timezone)).date()
    return {
        "csrf_token": _hidden_field(form, "csrf_token"),
        "submission_id": _hidden_field(form, "submission_id"),
        "client_id": str(client_id),
        "summary": "Inspeção da balança rodoviária",
        "equipment": "Balança sintética 40 t",
        "description": "Cliente relatou oscilação na leitura.",
        "occurred_on": today.isoformat(),
        "confirm": "yes",
    }


def test_new_manual_service_saves_initial_event_and_audit_without_proposal(
    route_db, authenticated_service_app,
):
    customer = Client(razao_social="Cliente sintético sem proposta")
    route_db.add(customer)
    route_db.commit()
    test_app, user_id = authenticated_service_app
    client = TestClient(test_app, follow_redirects=False)

    form = _open_manual_service_form(client)
    assert "Cliente sintético sem proposta" in form.text
    assert "Novo serviço" in form.text
    assert "Confirme os dados" in form.text
    assert route_db.query(ServiceCall).count() == 0
    fields = _service_fields(form.text, customer.id)
    headers = {"origin": "http://testserver"}
    created = client.post("/web/services/new", data=fields, headers=headers)
    repeated = client.post("/web/services/new", data=fields, headers=headers)
    changed = client.post(
        "/web/services/new", data={**fields, "summary": "Outra descrição"}, headers=headers
    )

    assert created.status_code == repeated.status_code == 303
    call = route_db.query(ServiceCall).one()
    initial = route_db.query(ServiceEvent).one()
    action = route_db.query(AssistantAction).one()
    assert created.headers["location"] == repeated.headers["location"] == f"/web/services/{call.id}"
    assert changed.status_code == 409
    assert f'href="/web/services/{call.id}"' in changed.text
    assert call.summary == fields["summary"]
    assert call.client_id == customer.id
    assert call.execution_status == "not_started"
    assert call.administrative_status == "open"
    assert initial.assistant_action_id == action.id
    assert initial.service_call_id == call.id
    assert initial.event_type == "call_received"
    assert initial.occurred_on.isoformat() == fields["occurred_on"]
    assert fields["equipment"] in initial.description
    assert fields["description"] in initial.description
    assert action.status == "executed"
    assert action.arguments_json["origin"] == "web_manual"
    assert action.arguments_json["actor_user_id"] == user_id
    assert action.result_json == {"service_call_id": call.id, "service_event_id": initial.id}
    assert {step.step_type for step in call.workflow_steps} == {
        "report", "proposal", "proposal_sent", "invoice", "receipt",
    }
    assert route_db.query(Proposal).count() == 0
    assert fields["description"] in client.get(created.headers["location"]).text


def test_manual_service_validates_customer_confirmation_and_session_security(
    route_db, authenticated_service_app,
):
    customer = Client(razao_social="Cliente sintético conhecido")
    route_db.add(customer)
    route_db.commit()
    test_app, _ = authenticated_service_app
    url = "/web/services/new"
    headers = {"origin": "http://testserver"}
    with TestClient(test_app, follow_redirects=False) as anonymous:
        assert anonymous.get(url).status_code == 302
        assert anonymous.post(url, headers=headers).status_code == 302
    with TestClient(app, follow_redirects=False) as no_session:
        assert no_session.post(url, headers=headers).status_code == 403

    with TestClient(test_app, follow_redirects=False) as client:
        form = _open_manual_service_form(client)
        fields = _service_fields(form.text, customer.id)
        unknown = client.post(url, data={**fields, "client_id": "99999"}, headers=headers)
        unconfirmed = client.post(url, data={**fields, "confirm": ""}, headers=headers)
        blank = client.post(url, data={**fields, "description": "  "}, headers=headers)
        no_token = client.post(url, data={**fields, "csrf_token": ""}, headers=headers)
        foreign = client.post(url, data=fields, headers={"origin": "https://foreign.example"})
        missing_origin = client.post(url, data=fields)
        missing_submission = client.post(url, data={**fields, "submission_id": ""}, headers=headers)

        assert unknown.status_code == unconfirmed.status_code == blank.status_code == 422
        assert "Selecione um cliente cadastrado" in unknown.text
        assert fields["description"] in unknown.text
        assert "Confirme os dados" in unconfirmed.text
        assert "Descreva o serviço" in blank.text
        assert no_token.status_code == foreign.status_code == missing_origin.status_code == 403
        assert missing_submission.status_code == 400
        assert route_db.query(ServiceCall).count() == 0
        assert route_db.query(ServiceEvent).count() == 0
        assert route_db.query(AssistantAction).count() == 0
        assert route_db.query(AssistantConversation).count() == 0

        corrected = client.post(url, data=fields, headers=headers)
        assert corrected.status_code == 303


def test_simultaneous_manual_submissions_reconcile_one_saved_service(route_db, authenticated_service_app):
    customer = Client(razao_social="Cliente sintético para duplo envio")
    route_db.add(customer)
    route_db.commit()
    test_app, _ = authenticated_service_app
    browser = TestClient(test_app, follow_redirects=False)
    form = _open_manual_service_form(browser)
    fields = _service_fields(form.text, customer.id)
    engine = route_db.get_bind()
    lookups = Barrier(2, timeout=5)
    thread = local()

    def synchronize_first_lookup(_connection, _cursor, statement, _params, _context, _executemany):
        if "WHERE assistant_actions.request_id" in statement and not getattr(thread, "looked_up", False):
            thread.looked_up = True
            lookups.wait()

    def submit():
        return browser.post(
            "/web/services/new", data=fields, headers={"origin": "http://testserver"}
        )

    event.listen(engine, "after_cursor_execute", synchronize_first_lookup)
    try:
        with ThreadPoolExecutor(max_workers=2) as workers:
            first, second = [job.result(timeout=10) for job in [workers.submit(submit), workers.submit(submit)]]
    finally:
        event.remove(engine, "after_cursor_execute", synchronize_first_lookup)

    assert first.status_code == second.status_code == 303
    assert first.headers["location"] == second.headers["location"]
    assert route_db.query(ServiceCall).count() == 1
    assert route_db.query(ServiceEvent).count() == 1
    assert route_db.query(AssistantAction).count() == 1
    assert route_db.query(AssistantConversation).count() == 1
