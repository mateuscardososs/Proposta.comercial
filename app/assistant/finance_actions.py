"""Confirmation boundary for local financial records."""

from datetime import datetime, timedelta
import secrets

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.assistant.contracts import (
    AssistantPageContext,
    AssistantReply,
    CorrectLancamentoCommand,
)
from app.assistant.finance import FinanceAdapter, FinanceClarification
from app.models import AssistantAction

FINANCE_ACTIONS = ("create_lancamento", "settle_lancamento")
FINANCE_TOOLS = (
    "consultar_financeiro",
    "preparar_lancamento",
    "corrigir_lancamento",
    "registrar_recebimento_pagamento",
)
PREVIEW_TTL = timedelta(minutes=15)


def verify_actor(action: AssistantAction, actor_id: int | None) -> None:
    if (
        action.action_type in FINANCE_ACTIONS
        and action.arguments_json.get("actor_id") != actor_id
    ):
        raise ValueError("Esta prévia pertence a outro usuário.")


def verify_deadline(action: AssistantAction, now: datetime) -> None:
    if action.action_type in FINANCE_ACTIONS and action.status in {
        "pending",
        "needs_clarification",
        "executing",
    }:
        if datetime.fromisoformat(action.arguments_json["expires_at"]) <= now:
            raise ValueError("A prévia financeira expirou. Peça uma nova prévia.")


def prepare_action(
    db: Session,
    adapter: FinanceAdapter,
    command,
    text: str,
    context: AssistantPageContext,
    *,
    conversation_id: int,
    request_id: str,
    actor_id: int | None,
    now: datetime,
    previous: AssistantAction | None,
    token_hash,
) -> AssistantReply:
    correction = isinstance(command, CorrectLancamentoCommand)
    prior_payload = None
    if correction:
        if (
            previous is None
            or previous.action_type not in FINANCE_ACTIONS
            or previous.status not in {"pending", "needs_clarification"}
        ):
            raise ValueError("Não há uma prévia financeira pendente para corrigir.")
        verify_actor(previous, actor_id)
        verify_deadline(previous, now)
        prior_payload = previous.arguments_json["draft"]
        context = AssistantPageContext()
    error = None
    try:
        draft = adapter.prepare(command, text, context, previous_payload=prior_payload)
    except FinanceClarification as exc:
        error = str(exc)
        draft = exc.payload
        if not draft:
            if correction:
                # Even an ambiguous correction withdraws the previous approval.
                draft = prior_payload
            else:
                return AssistantReply(
                    conversation_id=conversation_id, kind="clarification", message=error
                )

    if correction:
        replaced = db.execute(
            update(AssistantAction)
            .where(
                AssistantAction.id == previous.id,
                AssistantAction.status == previous.status,
                AssistantAction.confirmation_token_hash
                == previous.confirmation_token_hash,
            )
            .values(status="cancelled"),
            execution_options={"synchronize_session": False},
        )
        if replaced.rowcount != 1:
            raise ValueError(
                "A prévia mudou durante a correção. Revise o lançamento antes de continuar."
            )
    token = secrets.token_urlsafe(32)
    action = AssistantAction(
        conversation_id=conversation_id,
        request_id=request_id,
        action_type=draft["action_type"],
        status="needs_clarification" if error else "pending",
        confirmation_token_hash=token_hash(token),
        arguments_json={
            "draft": draft,
            "actor_id": actor_id,
            "expires_at": (now + PREVIEW_TTL).isoformat(),
        },
    )
    db.add(action)
    db.flush()
    if error:
        return AssistantReply(
            conversation_id=conversation_id,
            kind="clarification",
            message=error,
            action_id=action.id,
            action_type=action.action_type,
        )
    return AssistantReply(
        conversation_id=conversation_id,
        kind="confirmation",
        action_id=action.id,
        action_type=action.action_type,
        confirmation_token=token,
        message=adapter.preview(draft),
    )


def success_reply(action: AssistantAction) -> AssistantReply:
    result = action.result_json
    lancamento_id = result["lancamento_id"]
    area = "contas-a-pagar" if result["tipo"] == "pagar" else "contas-a-receber"
    return AssistantReply(
        conversation_id=action.conversation_id,
        kind="success",
        action_type=action.action_type,
        action_id=action.id,
        message=result["message"],
        lancamento_id=lancamento_id,
        lancamento_url=f"/web/{area}/{lancamento_id}/edit",
    )
