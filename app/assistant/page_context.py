from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from app.models import Client, InboxEmail, Lancamento, Proposal, ServiceCall

if TYPE_CHECKING:
    from app.assistant.contracts import AssistantPageContext


def validate_page_context(db: Session, context: AssistantPageContext) -> AssistantPageContext:
    """Resolve existing page records and check the relationships between them."""
    with db.no_autoflush:
        return _validate_page_context(db, context)


def _validate_page_context(db: Session, context: AssistantPageContext) -> AssistantPageContext:
    records = {}
    for field, model, label in (
        ("client_id", Client, "cliente"),
        ("service_call_id", ServiceCall, "chamado"),
        ("proposal_id", Proposal, "proposta"),
        ("lancamento_id", Lancamento, "lançamento"),
        ("email_id", InboxEmail, "e-mail"),
    ):
        record_id = getattr(context, field)
        if record_id is None:
            continue
        record = db.get(model, record_id) if 0 < record_id <= 2_147_483_647 else None
        if record is None:
            raise ValueError(f"Não encontrei o registro de {label} desta página. Atualize a página e tente novamente.")
        records[field] = record

    call = records.get("service_call_id")
    proposal = records.get("proposal_id")
    lancamento = records.get("lancamento_id")
    if lancamento is not None and lancamento.proposal_id is not None:
        if proposal is not None and lancamento.proposal_id != proposal.id:
            raise ValueError("O lançamento selecionado pertence a outra proposta. Qual registro devo usar?")
        if proposal is None:
            proposal = db.get(Proposal, lancamento.proposal_id)
            if proposal is None:
                raise ValueError("Não encontrei a proposta vinculada ao lançamento desta página.")

    client_ids = {
        client_id
        for client_id in (
            context.client_id,
            *(record.client_id for record in (call, proposal, lancamento) if record is not None),
        )
        if client_id is not None
    }
    if len(client_ids) > 1:
        raise ValueError("Os registros selecionados pertencem a clientes diferentes. Qual cliente devo usar?")
    if client_ids and context.client_id is None:
        client_id = next(iter(client_ids))
        if db.get(Client, client_id) is None:
            raise ValueError("Não encontrei o cliente vinculado ao registro desta página.")
        return context.model_copy(update={"client_id": client_id})
    return context
