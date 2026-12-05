"""Fixed whole-HTML baselines, updated only for the approved CRM navigation."""
from hashlib import sha256
from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app.main import app


@pytest.fixture(autouse=True)
def reset_database():
    """Rendering uses synthetic context and never needs schema operations."""
    yield


def render_case(case):
    authenticated = case != "shell_anonymous"
    request = Request({
        "type": "http", "scheme": "http", "server": ("test", 80),
        "path": "/web/proposals/new" if authenticated else "/",
        "query_string": b"", "headers": [], "app": app,
        "session": {"auth_user_id": 7, "csrf_token": 'synthetic<&"token'}
        if authenticated else {},
    })
    context = {"request": request, "title": "Proposta <sintética>",
               "full_width": case == "shell_anonymous"}
    template = "base.html"
    if case.startswith("proposal"):
        template = "proposal_form.html"
        revision = case == "proposal_revision"
        form_data = {
            "client_id": "3" if revision else "", "user_id": "7" if revision else "",
            "atencao": "Atenção & revisão" if revision else "", "ref_cliente": "REF-01",
            "objeto_tipo": "outro" if revision else "manutencao_calibracao",
            "objeto_texto": "Objeto <sintético>", "canal": "Email",
            "contato_nome": "Contato", "contato_datahora": "08/10/2026 10:00",
            "equipamento_nome": "Balança", "equipamento_texto": "Texto & detalhe",
            "local_servico": "Cidade/UF", "km_ida": "12.5", "km_volta": "12.5",
            "km_valor": "2.95", "alim_tecnicos": "2", "alim_refeicoes": "1",
            "alim_valor": "35", "condicao_pagamento_dias": "30", "imposto_percentual": "5",
            "itens": [{"descricao": "Serviço <A>", "unidade": "UN", "qtd": "2", "valor_unit": "125.50"},
                      {"descricao": "Peça & B", "unidade": "PC", "qtd": "1", "valor_unit": "50"}],
            "schedule_items": [{"dia_label": "Dia 1", "descricao": "Calibrar & revisar", "horas_servico": "8h"}],
        }
        context.update(
            form_data=form_data, create_mode="revision" if revision else "new",
            base_proposal_id=41 if revision else None,
            revision_source=SimpleNamespace(numero=12, revisao="01") if revision else None,
            warning="Aviso <sintético> & revisão" if revision else None,
            clients=[SimpleNamespace(id=3, razao_social="Cliente <sintético>")],
            users=[SimpleNamespace(id=7, nome="Pessoa & equipe", cargo="Engenharia"),
                   SimpleNamespace(id=8, nome="Outra pessoa", cargo="")],
        )
    return app.state.templates.get_template(template).render(context)


@pytest.mark.parametrize(("case", "expected"), [
    ("shell_anonymous", "ebbb6ee2356d5762093d553174335d96638f01c470d6d5ed789427b3708a38d8"),
    ("shell_authenticated", "d23b1bf86e09854fcbe9f0d6bc9a8a589662930cf2ccee5279f756b6da191465"),
    ("proposal_new", "611bdba23d7e4e947872e8afb206ceff337c12a35c72f9a38e040d90ede9b220"),
    ("proposal_revision", "f39b07a564b5fb46922f710937c0cf393b392ca1ed7fdcf195ddfd688063b41c"),
])
def test_integral_html_matches_pre_extraction_baseline(case, expected):
    assert sha256(render_case(case).encode("utf-8")).hexdigest() == expected
