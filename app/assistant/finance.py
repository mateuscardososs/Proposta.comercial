"""Ground financial drafts in user input and execute only the frozen preview."""

from __future__ import annotations

import re
from datetime import date, timedelta
from decimal import Decimal

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.assistant.dates import WEEKDAYS, normalize_text, resolve_date_expression
from app.assistant.entity_resolution import AssistantEntityResolver
from app.assistant.intent_routing import asks_about_own_debt
from app.models import Client, Lancamento, Proposal
from app.schemas import LancamentoCreate, LancamentoMove
from app.services import lancamento_service
from app.utils.formatters import decimal_from_str


class FinanceClarification(ValueError):
    def __init__(self, message, payload=None):
        super().__init__(message)
        self.payload = payload


def _money(value):
    return "R$ " + format(Decimal(value), ",.2f").translate(str.maketrans(",.", ".,"))


def _display_date(value):
    return date.fromisoformat(value).strftime("%d/%m/%Y")


def _party(entry):
    return entry.fornecedor or (entry.client.razao_social if entry.client else "")


def _snapshot(entry):
    return dict(
        lancamento_id=entry.id,
        tipo=entry.tipo,
        descricao=entry.descricao,
        valor=format(entry.valor, ".2f"),
        data_vencimento=entry.data_vencimento.isoformat(),
        status=entry.status,
        contraparte=_party(entry),
        client_id=entry.client_id,
        proposal_id=entry.proposal_id,
        arquivado=entry.arquivado_em is not None,
    )


def _mentioned(value, text):
    return bool(
        re.search(r"(?<!\w)" + re.escape(normalize_text(str(value))) + r"(?!\w)", text)
    )


def _tipo(text):
    explicit = set(re.findall(r"\b(?:a|para) (pagar|receber)\b", text))
    if explicit:
        return explicit.pop() if len(explicit) == 1 else None
    pagar = re.search(
        r"\b(pagar|paguei|pagamentos?|pagamos|pag[oa]s?|despesas?)\b", text
    )
    receber = re.search(
        r"\b(receber|recebi|recebimentos?|recebemos|recebid[oa]s?|receitas?|cliente\s+pagou)\b",
        text,
    )
    if bool(pagar) != bool(receber):
        return "pagar" if pagar else "receber"
    return None


# Only currency, an explicit value field, or the sole outstanding amount can
# identify a price. Identifiers, quantities and date components are not prices.
_MONEY_NUMBER = r"(?:\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)"


def _ground_amount(text, *, answering_price=False):
    number_term = rf"{_MONEY_NUMBER}(?!\w|[.,/]\d)"
    marked = rf"(?:r\$\s*{number_term}|{number_term}\s+(?:reais|real)\b)"
    numeric_term = rf"(?:{marked}|{number_term})"
    value_label = r"\b(?:valor|preco|custo)(?:\s+(?:total|final|de|e|para))*\s*[:=]?\s*"
    separator = r"(?:\s+(?:a|ate|ou)\s+|\s*[-–—]\s*)"
    # Currency and value labels distinguish price ranges from quantities.
    if re.search(
        r"\d\s*(?:%|por cento\b)|"
        rf"\bentre\s+(?:{marked}\s+e\s+{numeric_term}|{numeric_term}\s+e\s+{marked})|"
        rf"{marked}{separator}{numeric_term}|{numeric_term}{separator}{marked}|"
        rf"{value_label}(?:entre\s+{numeric_term}\s+e\s+{numeric_term}|"
        rf"{numeric_term}{separator}{numeric_term})|"
        r"\b(?:cerca de|aproximadamente|em torno de|ate|pelo menos|no minimo|no maximo|"
        rf"a partir de|menos de|mais de|inferior a|superior a)\s+{marked}",
        text,
    ):
        raise FinanceClarification("Informe o valor final exato em reais.")
    magnitude = r"\d[\d.,]*\s*(?:mil|milhao|milhoes|bilhao|bilhoes)\b"
    if re.search(
        r"(?:r\$\s*|" + r"\b(?:valor|preco|custo)\b.{0,16})" + magnitude, text
    ) or re.search(magnitude + r"\s+(?:de\s+)?reais\b", text):
        raise FinanceClarification(
            "Informe o valor completo em reais usando algarismos."
        )
    number = rf"({_MONEY_NUMBER})(?!\w|[.,/-]\d)"
    amounts = re.findall(r"r\$\s*" + number, text)
    amounts += re.findall(r"(?<![\w#.,/-])" + number + r"\s+(?:real|reais)\b", text)
    amounts += re.findall(
        value_label + number
        + r"(?!\s+(?:caixas?|unidades?|itens|dias?)\b)",
        text,
    )
    if answering_price and re.fullmatch(_MONEY_NUMBER, text):
        amounts.append(text)
    values = set()
    for raw in amounts:
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", raw):
            raw = raw.replace(".", "")
        values.add(decimal_from_str(raw))
    if len(values) > 1:
        raise FinanceClarification("Informe um único valor em reais.")
    if not values:
        return None
    value = values.pop()
    if value <= 0:
        raise FinanceClarification("Qual é o valor exato em reais?")
    return format(value, ".2f")


def _ids(text):
    ids = set(
        re.findall(r"(?:#\s*|\b(?:id|conta|lancamento)\s+(?:n[º°.]?\s*)?)(\d+)\b", text)
    )
    if len(ids) > 1:
        raise FinanceClarification("Qual conta deseja usar? Informe um único ID.")
    if not ids:
        return None
    raw_id = ids.pop().lstrip("0")
    if not raw_id or len(raw_id) > 10 or int(raw_id) > 2_147_483_647:
        raise FinanceClarification("Informe um número de conta válido.")
    return int(raw_id)


def _query_filter(text, rules):
    matches = [key for key, expression in rules.items() if re.search(expression, text)]
    if len(matches) > 1:
        raise FinanceClarification(
            "Informe um único período ou estado para a consulta."
        )
    return matches[0] if matches else None


class FinanceAdapter:
    def __init__(self, db: Session, today: date):
        self.db = db
        self.today = today

    def _date(self, value, text):
        expression = normalize_text(str(value))
        if expression == "amanha" and "depois de amanha" in text:
            expression = "depois de amanha"
        if not _mentioned(expression, text):
            raise FinanceClarification("Informe a data por extenso ou em dia/mês/ano.")
        try:
            if expression == "ontem":
                return (self.today - timedelta(days=1)).isoformat()
            return resolve_date_expression(expression, today=self.today).isoformat()
        except (ValueError, AttributeError):
            raise FinanceClarification("Qual é a data em dia/mês/ano?") from None

    def _explicit_party(self, supplied, text):
        if supplied and not _mentioned(supplied, text):
            raise FinanceClarification("Informe o nome do cliente ou fornecedor.")
        # Recover explicit names when the provider omits a filter. A cue with
        # an unknown name must never fall through to the currently open record.
        cue = re.search(
            r"\b(?:cliente|fornecedor)\s+(?!selecionad|atual|da tela|pagou\b)([\w][\w .&-]*)",
            text,
        )
        names = {name for (name,) in self.db.query(Client.razao_social)}
        names.update(
            name for (name,) in self.db.query(Lancamento.fornecedor).distinct() if name
        )
        matches = [name for name in names if _mentioned(name, text)]
        if supplied:
            matches = [
                name
                for name in matches
                if normalize_text(supplied) not in normalize_text(name)
            ]
            if matches:
                raise FinanceClarification(
                    "Há mais de uma contraparte no pedido. Qual deseja usar?"
                )
            return supplied
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            raise FinanceClarification(
                "Há mais de uma contraparte no pedido. Qual deseja usar?"
            )
        if cue:
            return re.split(
                r"\s+(?:hoje|amanha|ontem|esta|nesta|no valor|no dia|por|venc)",
                cue.group(1),
            )[0].strip(" .")
        return None

    def query(self, command, text, context):
        text = normalize_text(text)
        debt_query = asks_about_own_debt(text)
        tipo = "pagar" if debt_query else _tipo(text)
        periodo = _query_filter(
            text,
            {
                "hoje": r"\bhoje\b",
                "amanha": r"\bamanha\b",
                "ontem": r"\bontem\b",
                "semana": r"\bsemana\b",
                "mes": r"\bmes\b",
            },
        )
        if re.search(
            r"\b(passad[oa]|proxim[oa]|depois de amanha|\d{1,4}[-/]\d{1,2})\b",
            text,
        ):
            raise FinanceClarification(
                "Posso consultar ontem, hoje, amanhã, esta semana ou este mês. Qual período deseja?"
            )
        status = _query_filter(
            text,
            {
                "pendente": r"\b(pendentes?|em aberto|abertas?)\b",
                "atrasado": r"\b(atrasad[oa]s?|vencid[oa]s?)\b",
                "pago": r"\b(pag[oa]s?|recebid[oa]s?|baixad[oa]s?|quitad[oa]s?)\b",
            },
        )
        if not status and re.search(
            r"\b(paguei|pagamos|pagou|recebi|recebemos|pagamentos?|recebimentos?)\b",
            text,
        ):
            status = "pago"
        if not status and (
            debt_query or re.search(r"\b(?:a|para) (?:pagar|receber)\b", text)
        ):
            status = "pendente"
        paid_history = status == "pago"
        effective_date = paid_history and not re.search(r"\bvenc\w*\b", text)
        date_column = (
            Lancamento.data_pagamento if effective_date else Lancamento.data_vencimento
        )
        party = self._explicit_party(getattr(command, "contraparte", None), text)
        wanted = _ids(text)
        records = self.db.query(Lancamento)
        if not paid_history:
            records = records.filter(Lancamento.arquivado_em.is_(None))
        if tipo:
            records = records.filter_by(tipo=tipo)
        if status == "atrasado":
            records = records.filter_by(status="pendente").filter(
                Lancamento.data_vencimento < self.today
            )
        elif status in ("pago", "pendente"):
            records = records.filter_by(status=status)
        if periodo in ("ontem", "hoje", "amanha"):
            day = self.today + timedelta(
                days={"ontem": -1, "hoje": 0, "amanha": 1}[periodo]
            )
            records = records.filter(date_column == day)
        if periodo == "semana":
            start = self.today - timedelta(days=self.today.weekday())
            records = records.filter(
                date_column.between(start, start + timedelta(days=6))
            )
        if periodo == "mes":
            start = self.today.replace(day=1)
            next_month = (start + timedelta(days=32)).replace(day=1)
            records = records.filter(
                date_column >= start,
                date_column < next_month,
            )
        if party:
            if not _mentioned(party, normalize_text(text)):
                raise FinanceClarification(
                    "De qual cliente ou fornecedor deseja consultar as contas?"
                )
        elif not wanted and getattr(context, "client_id", None):
            records = records.filter_by(client_id=context.client_id)
        if wanted or (getattr(context, "lancamento_id", None) and not party):
            records = records.filter_by(id=wanted or context.lancamento_id)
        entries = [
            e
            for e in records.order_by(date_column, Lancamento.id)
            if not party or normalize_text(party) in normalize_text(_party(e))
        ]
        if not entries:
            return "Nenhum lançamento encontrado para esses filtros."
        lines = []
        for kind in ("pagar", "receber"):
            subset = [e for e in entries if e.tipo == kind]
            if subset:
                label = (
                    ("Pago" if kind == "pagar" else "Recebido")
                    if paid_history
                    else f"A {kind}"
                )
                lines.append(
                    f"{label}: {_money(sum(e.valor for e in subset))} ({len(subset)})."
                )
        for entry in entries[:12]:
            date_info = f"vencimento {entry.data_vencimento:%d/%m/%Y}"
            if paid_history and entry.data_pagamento:
                date_info += f" • baixa {entry.data_pagamento:%d/%m/%Y}"
            lines.append(
                f"#{entry.id} • {entry.descricao} • {_party(entry)} • {_money(entry.valor)} • "
                f"{date_info} • {entry.status}"
            )
        if len(entries) > 12:
            lines.append(f"Exibindo 12 de {len(entries)} lançamentos.")
        return "\n".join(lines)

    def prepare(self, command, text, context, previous_payload=None):
        text = normalize_text(text)
        previous = dict(previous_payload or {})
        if (
            command.tool == "registrar_recebimento_pagamento"
            or previous.get("action_type") == "settle_lancamento"
        ):
            return self._settle(command, text, context, previous)
        draft = {
            k: v
            for k, v in previous.items()
            if k
            in (
                "tipo",
                "descricao",
                "contraparte",
                "valor",
                "data_vencimento",
                "client_id",
                "proposal_id",
                "data_emissao",
            )
        }
        draft.update(
            action_type="create_lancamento",
            data_emissao=draft.get("data_emissao", self.today.isoformat()),
        )
        tipo = _tipo(text)
        if tipo:
            draft["tipo"] = tipo
        for field in ("descricao", "contraparte"):
            supplied = getattr(command, field, None)
            if supplied:
                if not _mentioned(supplied, text):
                    raise FinanceClarification(
                        "Repita a descrição e o cliente ou fornecedor do lançamento."
                    )
                draft[field] = supplied
        only_price_missing = (
            previous
            and not previous.get("valor")
            and all(
                previous.get(field)
                for field in ("tipo", "descricao", "contraparte", "data_vencimento")
            )
        )
        if getattr(command, "vencimento", None):
            draft["data_vencimento"] = self._date(command.vencimento, text)
        elif previous and re.search(
            r"\b(vencimento|vence|amanha|hoje|ontem|segunda|terca|quarta|quinta|sexta|sabado|domingo|\d{1,4}[-/]\d{1,2})\b",
            text,
        ):
            draft.pop("data_vencimento", None)
            raise FinanceClarification("Qual é a nova data de vencimento?", draft)
        party = self._explicit_party(getattr(command, "contraparte", None), text)
        if party:
            draft["contraparte"] = party
        if draft.get("tipo") == "receber":
            client = None
            if draft.get("contraparte"):
                client, problem = AssistantEntityResolver(self.db).client(
                    draft["contraparte"]
                )
                if problem:
                    raise FinanceClarification(problem, draft)
            elif getattr(context, "client_id", None):
                client = self.db.get(Client, context.client_id)
            if client:
                draft.update(client_id=client.id, contraparte=client.razao_social)
        else:
            draft.pop("client_id", None)
        if getattr(context, "proposal_id", None):
            draft["proposal_id"] = context.proposal_id
        try:
            amount = _ground_amount(text, answering_price=only_price_missing)
        except FinanceClarification as exc:
            draft.pop("valor", None)
            raise FinanceClarification(str(exc), draft) from exc
        if amount:
            draft["valor"] = amount
        elif previous and (
            getattr(command, "valor", None)
            or re.search(r"\b(?:valor|preco)\b|r\$", text)
        ):
            draft.pop("valor", None)
        labels = {
            "tipo": "se é a pagar ou a receber",
            "descricao": "a descrição",
            "contraparte": "o cliente ou fornecedor",
            "valor": "o valor",
            "data_vencimento": "o vencimento",
        }
        missing = [label for key, label in labels.items() if not draft.get(key)]
        if missing:
            raise FinanceClarification("Informe " + ", ".join(missing) + ".", draft)
        self._create_schema(draft)
        return draft

    def _create_schema(self, draft):
        if draft.get("client_id"):
            client = self.db.get(Client, draft["client_id"], populate_existing=True)
            if not client or client.razao_social != draft["contraparte"]:
                raise FinanceClarification(
                    "O cadastro do cliente mudou. Confira o lançamento."
                )
        if draft.get("proposal_id"):
            proposal = self.db.get(
                Proposal, draft["proposal_id"], populate_existing=True
            )
            if not proposal or (
                draft.get("client_id") and proposal.client_id != draft["client_id"]
            ):
                raise FinanceClarification(
                    "Confira o cliente e a proposta selecionados."
                )
        try:
            return LancamentoCreate(
                tipo=draft["tipo"],
                descricao=draft["descricao"],
                valor=draft["valor"],
                fornecedor=draft["contraparte"] if draft["tipo"] == "pagar" else None,
                client_id=draft.get("client_id"),
                proposal_id=draft.get("proposal_id"),
                data_emissao=draft["data_emissao"],
                data_vencimento=draft["data_vencimento"],
            )
        except ValidationError:
            raise FinanceClarification(
                "Confira o valor, as datas e a descrição do lançamento."
            ) from None

    def _settlement_date(self, text, previous):
        # Only the user's evidence can select the effective date. The provider
        # may silently choose one alternative from an ambiguous utterance.
        weekday = "(?:" + "|".join(WEEKDAYS) + ")(?:-feira)?"
        expressions = re.findall(
            r"\b(?:depois de amanha|hoje|amanha|ontem|no dia seguinte|"
            r"(?:em|daqui a) \d{1,3} dias?|(?:esta|nesta) semana|ate o fim da semana|"
            rf"(?:ultim[oa]\s+{weekday}|{weekday}\s+passad[oa]|"
            rf"(?:(?:proxim[oa]|nest[ae])\s+)?{weekday})|"
            r"\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}(?:/\d{2,4})?)\b",
            text,
        )
        date_conflict = re.search(
            r"\b(?:ou|talvez|venceu|vence|vencimento|vencia)\b", text
        )
        if len(expressions) == 1 and not date_conflict:
            return self._date(expressions[0], text)
        if expressions or re.search(r"\b(data|dia|semana|mes)\b", text):
            return None
        return previous.get("data_pagamento")

    def _settle(self, command, text, context, previous):
        wanted = getattr(command, "lancamento_id", None)
        explicit = _ids(text)
        if wanted and wanted != explicit:
            if not (text.strip() == str(wanted) and previous):
                raise FinanceClarification("Informe o número da conta usando # e o ID.")
        prior_id = previous.get("lancamento_id")
        wanted = wanted or explicit or prior_id
        same_selection = not prior_id or wanted == prior_id
        party = self._explicit_party(getattr(command, "contraparte", None), text)
        kind = _tipo(text)
        if re.search(r"\bcliente pagou\b", text):
            if kind == "pagar":
                raise FinanceClarification(
                    "O cliente pagou uma conta a receber. Confira o tipo e o ID."
                )
            kind = "receber"
        elif re.search(r"\b(?:paguei|pagamos)\b", text):
            if kind == "receber":
                raise FinanceClarification(
                    "Foi um pagamento de conta a pagar? Confira o tipo e o ID."
                )
            kind = "pagar"
        amount = _ground_amount(text)
        if getattr(command, "valor", None) and not amount:
            raise FinanceClarification("Qual é o valor exato em reais?")
        if same_selection:
            party = party or previous.get("contraparte")
            kind = kind or previous.get("tipo")
            amount = amount or previous.get("valor")
        day = self._settlement_date(text, previous)
        selection = dict(
            action_type="settle_lancamento",
            lancamento_id=wanted,
            contraparte=party,
            tipo=kind,
            data_pagamento=day,
            valor=amount,
        )
        query = self.db.query(Lancamento).populate_existing()
        if not (wanted or party):
            wanted = getattr(context, "lancamento_id", None)
        if wanted:
            query = query.filter_by(id=wanted)
        elif not party and getattr(context, "client_id", None):
            query = query.filter_by(client_id=context.client_id)
        elif not party:
            raise FinanceClarification(
                "Qual conta deve receber a baixa? Informe o ID ou a contraparte.",
                selection,
            )
        if not wanted:
            query = query.filter_by(status="pendente", arquivado_em=None)
        if kind:
            query = query.filter_by(tipo=kind)
        entries = [
            e
            for e in query.order_by(Lancamento.id)
            if not party or normalize_text(party) in normalize_text(_party(e))
        ]
        if len(entries) != 1:
            options = ", ".join(
                f"#{e.id} {e.descricao} ({_money(e.valor)})" for e in entries[:8]
            )
            raise FinanceClarification(
                "Escolha o ID do lançamento: " + options
                if options
                else "Nenhuma conta correspondente. Confira o ID.",
                selection,
            )
        entry = entries[0]
        if entry.status != "pendente" or entry.arquivado_em:
            raise FinanceClarification(
                f"A conta #{entry.id} já está baixada ou arquivada."
            )
        if amount and Decimal(amount) != entry.valor:
            raise FinanceClarification(
                "O valor informado difere do lançamento. Confira a conta."
            )
        draft = dict(_snapshot(entry), action_type="settle_lancamento")
        if not day:
            raise FinanceClarification(
                "Em qual data ocorreu o pagamento ou recebimento?", draft
            )
        if date.fromisoformat(day) > self.today:
            raise FinanceClarification(
                "Informe a data em que o pagamento ou recebimento já ocorreu.", draft
            )
        draft["data_pagamento"] = day
        return draft

    def preview(self, payload):
        p = payload
        details = f"Conta a {p['tipo']} • {p['descricao']} • {p['contraparte']} • {_money(p['valor'])} • vencimento {_display_date(p['data_vencimento'])}"
        if p["action_type"] == "settle_lancamento":
            return f"Registrar baixa administrativa da conta #{p['lancamento_id']} em {_display_date(p['data_pagamento'])}? {details}."
        return f"Criar lançamento pendente? {details}."

    def execute(self, payload, action_id, actor_id):
        audit = dict(
            commit=False,
            action="assistant_finance_confirmation",
            observation=f"Ação {action_id}; usuário {actor_id}.",
        )
        if payload["action_type"] == "create_lancamento":
            entry = lancamento_service.create_lancamento(
                self.db, self._create_schema(payload), **audit
            )
            return (
                entry,
                f"Lançamento #{entry.id} criado. Conta a {entry.tipo} de {_money(entry.valor)}, pendente.",
            )
        if payload["action_type"] != "settle_lancamento":
            raise FinanceClarification("Ação financeira desconhecida.")
        entry = (
            self.db.query(Lancamento)
            .filter_by(id=payload["lancamento_id"])
            .with_for_update()
            .populate_existing()
            .one_or_none()
        )
        if not entry or any(
            payload.get(k) != value for k, value in _snapshot(entry).items()
        ):
            raise FinanceClarification(
                "A conta mudou desde a prévia. Consulte os dados e prepare uma nova baixa."
            )
        entry = lancamento_service.move_lancamento(
            self.db,
            entry.id,
            LancamentoMove(status="pago"),
            data_pagamento=date.fromisoformat(payload["data_pagamento"]),
            **audit,
        )
        return (
            entry,
            f"Baixa administrativa registrada na conta #{entry.id} em {entry.data_pagamento:%d/%m/%Y}, no valor de {_money(entry.valor)}.",
        )
