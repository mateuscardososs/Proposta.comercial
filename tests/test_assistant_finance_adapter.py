from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.assistant.finance import FinanceAdapter, FinanceClarification
from app.models import Lancamento, LancamentoHistorico


TODAY = date(2026, 12, 7)


def payable(adapter):
    command = SimpleNamespace(
        tool="preparar_lancamento",
        tipo="pagar",
        descricao="Peças",
        contraparte="Oficina",
        valor="150,20",
        vencimento="amanhã",
    )
    return adapter.prepare(
        command, "Conta a pagar Oficina por Peças R$ 150,20 amanhã", None
    )


def test_create_settle_and_rollback(db):
    adapter = FinanceAdapter(db, TODAY)
    payload = payable(adapter)
    assert db.query(Lancamento).count() == 0
    assert "08/12/2026" in adapter.preview(payload)
    entry, _ = adapter.execute(payload, 81, 10)
    db.commit()
    query = SimpleNamespace(periodo="amanha", status="pendente", tipo="pagar")
    assert "150,20" in adapter.query(query, "A pagar amanhã", None)
    cmd = SimpleNamespace(
        tool="registrar_recebimento_pagamento",
        lancamento_id=entry.id,
        data_pagamento="hoje",
        tipo="pagar",
    )
    settle = adapter.prepare(cmd, f"Paguei a conta #{entry.id} hoje", None)
    paid, _ = adapter.execute(settle, 82, 10)
    assert paid.valor == Decimal("150.20") and paid.data_pagamento == TODAY
    db.flush()
    assert (
        "82"
        in db.query(LancamentoHistorico)
        .order_by(LancamentoHistorico.id.desc())
        .first()
        .observacao
    )
    db.rollback()
    assert entry.status == "pendente"
    entry.valor = Decimal("125")
    db.commit()
    with pytest.raises(FinanceClarification):
        adapter.execute(settle, 83, 10)


def test_missing_and_invented_values_do_not_prepare(db):
    adapter = FinanceAdapter(db, TODAY)
    cmd = SimpleNamespace(
        tool="preparar_lancamento",
        tipo="pagar",
        valor="100",
        descricao="Aluguel",
        vencimento="hoje",
        contraparte="Agência",
    )
    with pytest.raises(FinanceClarification):
        adapter.prepare(cmd, "Conta a pagar aluguel hoje para Agência", None)
    assert db.query(Lancamento).count() == 0


def test_ambiguous_settlement_lists_candidates(db):
    adapter = FinanceAdapter(db, TODAY)
    for action in (1, 2):
        adapter.execute(payable(adapter), action, 7)
    cmd = SimpleNamespace(
        tool="registrar_recebimento_pagamento",
        tipo="pagar",
        contraparte="Oficina",
        data_pagamento="hoje",
    )
    with pytest.raises(FinanceClarification, match="#"):
        adapter.prepare(cmd, "Paguei Oficina hoje", None)


def test_omitted_filters_remain_bound_to_text(db):
    adapter = FinanceAdapter(db, TODAY)
    entry, _ = adapter.execute(payable(adapter), 21, 7)
    db.commit()
    query = SimpleNamespace()
    assert "Nenhum" in adapter.query(query, "Contas a pagar hoje", None)
    assert "Nenhum" in adapter.query(
        query, "Contas a pagar para o fornecedor Inexistente", None
    )
    assert "Oficina" in adapter.query(query, f"Consulte a conta #{entry.id}", None)
    assert "Nenhum" in adapter.query(query, "Consulte a conta #912", None)
    cmd = SimpleNamespace(tool="registrar_recebimento_pagamento", data_pagamento="hoje")
    with pytest.raises(FinanceClarification):
        adapter.prepare(
            cmd,
            "Paguei hoje ao fornecedor Inexistente",
            SimpleNamespace(lancamento_id=entry.id),
        )
    with pytest.raises(FinanceClarification):
        adapter.prepare(cmd, f"Paguei R$ 99,00 na conta #{entry.id} hoje", None)


def test_partial_correction_and_unchanged_value(db):
    adapter = FinanceAdapter(db, TODAY)
    cmd = SimpleNamespace(
        tool="preparar_lancamento",
        descricao="Peças",
        contraparte="Oficina",
        vencimento="amanhã",
        tipo="pagar",
    )
    with pytest.raises(FinanceClarification) as result:
        adapter.prepare(cmd, "Conta a pagar Peças para Oficina amanhã", None)
    amended = adapter.prepare(
        SimpleNamespace(tool="corrigir_lancamento", valor="75"),
        "o valor é 75 reais",
        None,
        result.value.payload,
    )
    assert amended["valor"] == "75.00" and amended["contraparte"] == "Oficina"


def test_cannot_relabel_baixa_or_hide_an_amount_change(db):
    adapter = FinanceAdapter(db, TODAY)
    entry, _ = adapter.execute(payable(adapter), 1, 2)
    db.commit()
    cmd = SimpleNamespace(tool="registrar_recebimento_pagamento", data_pagamento="hoje")
    with pytest.raises(FinanceClarification):
        adapter.prepare(cmd, f"Paguei R$ 100,00 na conta #{entry.id} hoje.", None)
    with pytest.raises(FinanceClarification):
        adapter.prepare(cmd, f"Recebi a conta #{entry.id} hoje.", None)


def test_selection_preserves_payment_date_and_filters(db):
    adapter = FinanceAdapter(db, TODAY)
    for action in (1, 2):
        adapter.execute(payable(adapter), action, 7)
    cmd = SimpleNamespace(
        tool="registrar_recebimento_pagamento",
        tipo="pagar",
        contraparte="Oficina",
        data_pagamento="ontem",
    )
    with pytest.raises(FinanceClarification) as result:
        adapter.prepare(cmd, "Paguei Oficina ontem", None)
    selected = adapter.prepare(
        SimpleNamespace(tool="corrigir_lancamento", lancamento_id=1),
        "#1",
        None,
        result.value.payload,
    )
    assert selected["data_pagamento"] == "2026-12-06"
