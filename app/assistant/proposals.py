from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.assistant.dates import normalize_text
from app.assistant.entity_resolution import AssistantEntityResolver
from app.models import Client, ServiceCall

if TYPE_CHECKING:
    from app.assistant.contracts import AssistantPageContext, PrepareServiceProposalCommand


def _grounded_phrase(value: str | None, text: str) -> str | None:
    if value and (phrase := " ".join(normalize_text(value).split())):
        if re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text):
            return value
    return None


def _proposal_link(call: ServiceCall) -> tuple[str, str]:
    params = urlencode({"client_id": call.client_id, "service_call_id": call.id})
    return (
        f"Preparei o formulário para {call.client.razao_social}, com dados do chamado #{call.id}. "
        "Abra o formulário para revisar o objeto, os preços e as condições antes de gerar a proposta.",
        f"/web/proposals/new?{params}",
    )


def prepare_service_proposal(
    db: Session,
    command: PrepareServiceProposalCommand,
    text: str,
    context: AssistantPageContext | None,
) -> tuple[str, str | None]:
    """Return an existing form link only after resolving a single verified service call."""
    normalized = " ".join(normalize_text(text).split())
    client_name = _grounded_phrase(command.client_name, normalized)
    mentioned_clients = {
        name for (name,) in db.query(Client.razao_social).yield_per(100)
        if _grounded_phrase(name, normalized)
    }
    if len(mentioned_clients) > 1:
        return "Qual dos clientes mencionados devo usar para preparar a proposta?", None
    if mentioned_clients:
        client_name = next(iter(mentioned_clients))
    elif not client_name and re.search(r"\b(?:cliente|empresa)\s+(?!da tela|atual|selecionad)\w+", normalized):
        return "Confirme o nome do cliente antes de preparar a proposta.", None
    subject = _grounded_phrase(command.subject, normalized)
    client, question = AssistantEntityResolver(db).client(client_name) if client_name else (None, None)
    if question:
        return question, None

    call_mentions = re.findall(
        r"\bchamados?\s+(?:(?:de\s+)?(?:n[.o°º]|numero)\.?\s*)?"
        r"(#?\s*[0-9]+(?:\s*(?:,|e)\s*#?[0-9]+)*)",
        normalized,
    )
    explicit_ids = {raw.lstrip("0") or "0" for mention in call_mentions for raw in re.findall(r"[0-9]+", mention)}
    if command.service_call_id is not None and re.search(rf"\bservico\s+#{command.service_call_id}\b", normalized):
        explicit_ids.add(str(command.service_call_id))
    if len(explicit_ids) > 1:
        return "Qual dos chamados mencionados devo usar para preparar a proposta?", None
    if explicit_ids:
        raw_id = next(iter(explicit_ids))
        call = db.get(ServiceCall, int(raw_id)) if len(raw_id) <= 10 and int(raw_id) <= 2_147_483_647 else None
        if call is None:
            return "Não encontrei o chamado indicado. Qual chamado devo usar?", None
        if client is not None and call.client_id != client.id:
            return "O chamado indicado pertence a outro cliente. Qual chamado devo usar?", None
        if subject and not _grounded_phrase(subject, normalize_text(call.summary)):
            return "O assunto informado difere do resumo do chamado selecionado. Qual chamado devo usar?", None
        return _proposal_link(call)

    if context is not None and context.service_call_id is not None:
        call = db.get(ServiceCall, context.service_call_id)
        if (
            call is not None
            and (client is None or call.client_id == client.id)
            and (not subject or _grounded_phrase(subject, normalize_text(call.summary)))
        ):
            return _proposal_link(call)

    client_id = client.id if client is not None else context.client_id if context and not subject else None
    if client_id is None and not subject:
        return "Qual chamado de serviço devo usar? Informe o número do chamado, cliente ou assunto.", None

    statement = select(ServiceCall).options(joinedload(ServiceCall.client)).order_by(ServiceCall.opened_on.desc(), ServiceCall.id.desc())
    if client_id is not None:
        statement = statement.where(ServiceCall.client_id == client_id)
    matches = []
    candidates = db.scalars(statement).yield_per(100)
    try:
        for call in candidates:
            if not subject or _grounded_phrase(subject, normalize_text(call.summary)):
                matches.append(call)
            if len(matches) == 5:
                break
    finally:
        candidates.close()
    if len(matches) == 1:
        return _proposal_link(matches[0])
    if matches:
        options = "; ".join(f"#{call.id} ({call.client.razao_social}: {call.summary[:80]})" for call in matches)
        return f"Há mais de um chamado. Qual devo usar? {options}", None
    return "Não encontrei um chamado com esses dados. Qual chamado devo usar?", None
