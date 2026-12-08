from __future__ import annotations

import re
from collections.abc import Callable, Sequence

from app.assistant.dates import normalize_text
from app.assistant.provider import ProviderResponseError, ProviderToolResult


def references_prior_email_context(message: str) -> bool:
    """Return whether the request explicitly points at previously shown email data."""

    normalized = normalize_text(message)
    return bool(
        re.search(
            r"\b(?:este|esta|esse|essa|aquele|aquela)\s+(?:e[- ]?mail|mensagem)\b|"
            r"\b(?:o|a)\s+(?:primeir[oa]|segund[oa]|terceir[oa])\b|"
            r"\b(?:primeir[oa]|segund[oa]|terceir[oa])\s+(?:e[- ]?mail|mensagem)\b|"
            r"\b(?:quem (?:enviou|mandou)|qual (?:o )?remetente|leia mais|"
            r"por que (?:esse|essa|este|esta|ele|ela)|responder (?:esse|essa|este|esta))\b",
            normalized,
        )
    )


def validate_execution_claims(
    message: str,
    *,
    tool_results: Sequence[ProviderToolResult],
    allow_historical_email_claim: bool = False,
    historical_money_source: str = "",
) -> None:
    """Reject claims about system state or actions without request-scoped evidence."""

    normalized = normalize_text(message)
    evidence = {result.tool: result for result in tool_results}

    email_claim = _positive_claim(
        normalized,
        (
            r"\b(?:conferi|consultei|verifiquei|li|busquei|revisei)\b.{0,80}\b(?:e[- ]?mails?|caixa|mensagens?)\b",
            r"\b(?:encontrei|localizei)\b.{0,60}\b(?:e[- ]?mails?|mensagens?)\b",
        ),
    )
    email_result = evidence.get("consultar_emails")
    if email_claim and email_result is None and not allow_historical_email_claim:
        raise ValueError("A resposta alegou consulta de e-mail sem evidencia desta solicitacao.")
    if email_claim and email_result is not None and email_result.state == "failed":
        raise ValueError("Uma consulta de e-mail que falhou nao pode ser descrita como bem-sucedida.")
    if email_claim and email_result is not None:
        count = email_result.payload.get("count")
        number_words = {
            "zero": 0,
            "um": 1,
            "uma": 1,
            "dois": 2,
            "duas": 2,
            "tres": 3,
            "quatro": 4,
            "cinco": 5,
        }
        claimed_counts = [
            int(value) if value.isdigit() else number_words[value]
            for value in re.findall(
                r"\b(\d+|zero|um|uma|dois|duas|tres|quatro|cinco)\s+(?:e[- ]?mails?|mensagens?)\b",
                normalized,
            )
        ]
        if isinstance(count, int) and any(value != count for value in claimed_counts):
            raise ValueError("A resposta inventou a quantidade de e-mails consultados.")
    if email_result is not None:
        candidate_count = email_result.payload.get("candidate_count")
        claims_empty_period = bool(
            re.search(
                r"\b(?:nao (?:encontrei|ha|tem)|nenhuma|zero)\b.{0,45}"
                r"\b(?:e[- ]?mails?|mensage(?:m|ns))\b",
                normalized,
            )
        )
        explains_filter = any(
            term in normalized
            for term in (
                "filtro",
                "correspondeu",
                "prioritaria",
                "prioritario",
                "urgente",
                "aguardando resposta",
            )
        )
        if (
            isinstance(candidate_count, int)
            and candidate_count > 0
            and claims_empty_period
            and not explains_filter
        ):
            raise ValueError(
                "A resposta descreveu o periodo como vazio, mas a consulta encontrou mensagens antes dos filtros."
            )

    service_query_claim = _positive_claim(
        normalized,
        (
            r"\b(?:conferi|consultei|verifiquei|revisei|busquei)\b.{0,80}\b(?:servicos?|chamados?|atendimentos?)\b",
            r"\b(?:encontrei|localizei)\b.{0,60}\b(?:servicos?|chamados?|atendimentos?)\b",
        ),
    )
    service_absence_claim = bool(
        re.search(
            r"\b(?:nao encontrei|nao localizei|nao ha|nao consta|nao foram encontrados?|"
            r"nenhum|nenhuma|zero)\b.{0,60}\b(?:servicos?|chamados?|atendimentos?)\b|"
            r"\b(?:servicos?|chamados?|atendimentos?)\b.{0,50}\b"
            r"(?:nao foram encontrados?|nao foram localizados?|nao ha|inexistentes?)\b",
            normalized,
        )
    )
    service_result = evidence.get("consultar_servicos")
    if (service_query_claim or service_absence_claim) and service_result is None:
        raise ValueError("A resposta alegou consulta de servico sem evidencia desta solicitacao.")
    if (service_query_claim or service_absence_claim) and service_result is not None and service_result.state == "failed":
        raise ValueError("Uma consulta de servico que falhou nao pode ser descrita como bem-sucedida.")
    if service_absence_claim and service_result is not None:
        count = service_result.payload.get("count")
        if isinstance(count, int) and count > 0:
                raise ValueError("A resposta descreveu a consulta de servicos como vazia, mas foram encontrados registros.")

    if service_result is not None and "consultar_tarefas" not in evidence:
        task_state_claim = bool(re.search(
            r"\b(?:nao ha|nao existe|nao encontrei|sem|existe|tem|possui|foi criada|"
            r"foram criadas|esta criada|estao criadas|esta pendente|estao pendentes)\b"
            r".{0,45}\b(?:tarefas?|rascunhos?|quadro)\b|"
            r"\b(?:tarefas?|rascunhos?)\b.{0,35}\b(?:criada[os]?|registrada[os]?|pendente[es]?|no quadro)\b",
            normalized,
        ))
        if task_state_claim:
            raise ValueError("A resposta afirmou estado de tarefa sem consulta ao quadro.")

    service_registration_claim = _positive_claim(
        normalized,
        (
            r"\b(?:registrei|cadastrei|salvei|criei|lancei)\b.{0,70}\b(?:servicos?|chamados?|atendimentos?|visitas?|inspecoes?|eventos?)\b",
            r"\b(?:servicos?|chamados?|atendimentos?|visitas?|inspecoes?|eventos?)\b"
            r".{0,50}\b(?:foi|foram)\s+(?:registrad[oa]s?|cadastrad[oa]s?|salv[oa]s?|criad[oa]s?|lancad[oa]s?)\b",
            r"\b(?:servicos?|chamados?|atendimentos?|execucoes?)\b"
            r".{0,45}\b(?:foi|foram)\s+(?:concluid[oa]s?|finalizad[oa]s?)\b",
            r"\b(?:conclui|finalizei)\b.{0,70}\b(?:servicos?|chamados?|atendimentos?|execucoes?)\b",
        ),
    )
    if service_registration_claim:
        raise ValueError("A resposta alegou registro de servico sem resultado confirmado.")

    unsupported_action_patterns = (
        r"\b(?:marquei|registrei|lancei|baixei|criei|salvei|cadastrei|confirmei|paguei)\b"
        r".{0,50}\b(?:contas?|lancamentos?|baixas?|pagamentos?|recebimentos?|financeiro)\b",
        r"\b(?:contas?|lancamentos?|baixas?|pagamentos?|recebimentos?)\b.{0,50}"
        r"\b(?:criad[oa]s?|registrad[oa]s?|cadastrad[oa]s?|baixad[oa]s?|confirmad[oa]s?)\b",
        r"\b(?:encontrei|localizei|consultei|verifiquei)\b.{0,60}"
        r"\b(?:contas?|lancamentos?|pagamentos?|recebimentos?)\b",
        r"\b(?:gerei|criei|emiti)\b.{0,50}\b(?:propostas?|orcamentos?)\b",
        r"\b(?:propostas?|orcamentos?)\b.{0,50}\b(?:foi|foram)\s+(?:gerad[oa]s?|criad[oa]s?|emitid[oa]s?)\b",
        r"\b(?:emiti|gerei)\b.{0,50}\b(?:nota fiscal|nf ?e)\b",
        r"\b(?:enviei|encaminhei)\b.{0,50}\b(?:e[- ]?mail|mensagem)\b",
        r"\b(?:alterei|atualizei|salvei)\b.{0,50}\b(?:documento|relatorio|proposta)\b",
        r"\b(?:executei)\b.{0,50}\b(?:servico|atendimento)\b",
        r"\b(?:conferi|consultei|verifiquei|revisei)\b.{0,50}\b(?:financeiro|cobrancas?|documentos?|relatorios?)\b",
    )
    if _positive_claim(normalized, unsupported_action_patterns):
        raise ValueError("A resposta alegou uma operacao sem evidencia da ferramenta correspondente.")

    # Account balances and financial state are rendered by FinanceAdapter from
    # this request's records. Other tool results cannot substantiate them.
    amounts = re.findall(
        r"r\$\s*\d+(?:[.,]\d+)*|\b\d+(?:[.,]\d+)*\s+(?:reais|real)\b", normalized
    )
    # A short answer may omit the currency while still asserting an amount.
    amounts.extend(
        re.findall(
            r"(?:^|[.!?]\s+|\n)[\s*]*(?:(?:sao|e|totalizam?|valor(?: total)?[: ])\s*)?"
            r"[\s*]*(\d[\d.]*,\d{2})(?=[\s*]*(?:[.!?](?!\d)|$))",
            normalized,
        )
    )
    if amounts:
        source = historical_money_source if allow_historical_email_claim else ""
        if email_result and email_result.state in {"success", "partial", "stale"}:
            source = str(email_result.payload.get("messages", []))
        if not source:
            raise ValueError("Um valor monetário exige evidência da consulta correspondente.")
        source = normalize_text(source).replace(" ", "")
        for amount in amounts:
            token = re.escape(amount.replace(" ", ""))
            if not re.search(r"(?<![\d.,])" + token + r"(?!\d|[.,]\d)", source):
                raise ValueError("A resposta de e-mail inventou um valor.")
    financial_facts = (
        r"\b(?:saldos?|a pagar|a receber|baixei|quitei|recebi|paguei)\b|"
        r"\b(?:tem|possui|ha|deve|falta|disponivel|total)\b.{0,24}r\$\s*\d|"
        r"\b(?:contas?|lancamentos?|pagamentos?|recebimentos?|boletos?|baixas?)\b.{0,80}"
        r"(?:#\s*\d|r\$|\b(?:pendentes?|em aberto|vencid[oa]s?|atrasad[oa]s?|pag[oa]s?|"
        r"quitad[oa]s?|recebid[oa]s?|baixad[oa]s?|registrad[oa]s?|vence\w*)\b)|"
        r"\b(?:nenhum[ao]?|zero|tem|possui|existem?|ha|faltam?|restam?)\b.{0,40}"
        r"\b(?:contas?|lancamentos?|pagamentos?|recebimentos?|boletos?)\b"
    )
    if re.search(financial_facts, normalized, re.DOTALL):
        raise ValueError("Dados financeiros exigem uma consulta aos lançamentos desta solicitação.")


def validate_conversation_claims(
    message: str,
    *,
    tool_results: Sequence[ProviderToolResult],
    current_message: str,
    historical_email_evidence: Callable[[], bool],
    historical_money_source: Callable[[], str],
) -> None:
    """Validate conversation claims; historical evidence is fetched lazily by the caller."""
    internal_markers = (
        "HISTORICO_JSON=",
        "CAPACIDADES_JSON=",
        "ULTIMA_RESPOSTA_ASSISTENTE=",
        "ACAO_PENDENTE_JSON=",
        "RESULTADOS_FERRAMENTAS_JSON=",
        "PEDIDO_ATUAL=",
        "INSTRUCAO_DE_SAIDA=",
    )
    if any(marker in message for marker in internal_markers):
        raise ProviderResponseError("Resposta expos contexto interno do provedor.")
    try:
        normalized_message = normalize_text(message)
        historical_label = bool(
            re.search(
                r"\b(?:resultado|consulta|mensagens?|e[- ]?mails?)\s+(?:anterior|anteriores)\b|"
                r"\bapresentad[oa]s? anteriormente\b",
                normalized_message,
            )
        )
        validate_execution_claims(
            message,
            tool_results=tool_results,
            allow_historical_email_claim=historical_label and historical_email_evidence(),
            historical_money_source=historical_money_source() if historical_label and re.search(r"\d", normalized_message) else "",
        )
        has_current_email_evidence = any(result.tool == "consultar_emails" for result in tool_results)
        if (
            not has_current_email_evidence
            and references_prior_email_context(current_message)
            and historical_email_evidence()
            and not historical_label
        ):
            raise ValueError("Fatos historicos de e-mail devem ser identificados como resultado anterior.")
    except ValueError as exc:
        raise ProviderResponseError(str(exc)) from exc
    normalized = normalize_text(message)
    ungrounded_claims = (
        r"\b(criei|alterei|atualizei|consultei|executei|exclui|apaguei|salvei|registrei)\b",
        r"\b(tarefa|acao|registro)s?\s+(foi|foram)\s+(criad[ao]s?|alterad[ao]s?|excluid[ao]s?)\b",
        r"\btarefas?\b.{0,80}\b(?:sera|serao|vai ser|vao ser)\s+criad[ao]s?\b",
        r"\b(encontrei|localizei)\b.{0,80}\btarefas?\b",
    )
    if any(re.search(pattern, normalized) for pattern in ungrounded_claims):
        if not tool_results or re.search(
            r"\b(criei|alterei|atualizei|executei|exclui|apaguei|salvei|registrei)\b|"
            r"\btarefas?\b.{0,80}\b(?:sera|serao|vai ser|vao ser)\s+criad[ao]s?\b",
            normalized,
        ):
            raise ProviderResponseError("Resposta conversacional alegou uma operacao ou consulta nao executada.")


def _positive_claim(normalized: str, patterns: Sequence[str]) -> bool:
    for pattern in patterns:
        for match in re.finditer(pattern, normalized):
            prefix = normalized[max(0, match.start() - 12) : match.start()]
            if not re.search(r"\bnao\s*$", prefix):
                return True
    return False
