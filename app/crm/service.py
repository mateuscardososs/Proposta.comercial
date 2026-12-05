from __future__ import annotations

import json
from collections.abc import Mapping, Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Client

from .domain import (
    EMAIL_RE,
    INTERACTION_KINDS,
    PROPOSAL_STATUSES,
    STATUSES,
    VALIDATIONS,
    money,
    utc_timestamp,
    validate_date,
)
from .models import CRMAudit, CRMCompany


COMPANY_FIELDS = (
    "name", "trade_name", "cnpj", "segment", "city", "state", "status", "source", "notes",
    "last_contact", "next_action", "follow_up_date",
)
CONTACT_FIELDS = ("name", "role", "email", "phone", "whatsapp", "validation", "source", "notes")
PROPOSAL_FIELDS = ("kind", "number", "date", "description", "amount", "status", "notes")
INTERACTION_FIELDS = ("kind", "date", "notes", "next_action", "follow_up_date")


def _form_values(values: Mapping[str, str], fields: Sequence[str]) -> dict[str, str]:
    cleaned = {key: values.get(key, "").strip() for key in fields}
    if any(len(value) > 20_000 for value in cleaned.values()):
        raise ValueError("Um dos campos excede o limite de 20.000 caracteres.")
    if any("\0" in value for value in cleaned.values()):
        raise ValueError("Um dos campos contém um caractere inválido.")
    return cleaned


def _validate_choice(value: str, choices: Sequence[str], label: str) -> None:
    if value not in choices:
        raise ValueError(f"{label}: escolha uma das opções disponíveis.")


def _validate_follow_up(values: Mapping[str, str]) -> None:
    validate_date(values["follow_up_date"], "Acompanhamento")
    if values["follow_up_date"] and not values["next_action"]:
        raise ValueError("Descreva a próxima ação antes de informar o acompanhamento.")


def validate_company(values: Mapping[str, str]) -> dict[str, str | None]:
    cleaned = _form_values(values, COMPANY_FIELDS)
    if not cleaned["name"]:
        raise ValueError("Informe o nome da empresa.")
    _validate_choice(cleaned["status"], STATUSES, "Relacionamento")
    validate_date(cleaned["last_contact"], "Último contato")
    _validate_follow_up(cleaned)
    return {**cleaned, "reviewed_at": None if cleaned["status"] == "A revisar" else utc_timestamp()}


def validate_contact(values: Mapping[str, str]) -> dict[str, str]:
    cleaned = _form_values(values, CONTACT_FIELDS)
    _validate_choice(cleaned["validation"], VALIDATIONS, "Validação")
    if not any(cleaned[key] for key in ("name", "email", "phone", "whatsapp", "role")):
        raise ValueError("Informe ao menos nome, setor, e-mail ou telefone do contato.")
    if cleaned["email"] and not EMAIL_RE.fullmatch(cleaned["email"]):
        raise ValueError("Informe um e-mail por contato com formato válido ou deixe o campo vazio.")
    return cleaned


def validate_proposal(values: Mapping[str, str]) -> dict[str, str | int | None]:
    cleaned = _form_values(values, PROPOSAL_FIELDS)
    _validate_choice(cleaned["kind"], ("Proposta", "Serviço"), "Tipo")
    _validate_choice(cleaned["status"], PROPOSAL_STATUSES, "Situação")
    validate_date(cleaned["date"])
    if not cleaned["description"]:
        raise ValueError("Informe o serviço ou equipamento.")
    amount_cents = money(cleaned.pop("amount"))
    return {**cleaned, "amount_cents": amount_cents}


def validate_interaction(values: Mapping[str, str]) -> dict[str, str]:
    cleaned = _form_values(values, INTERACTION_FIELDS)
    _validate_choice(cleaned["kind"], INTERACTION_KINDS, "Tipo de interação")
    validate_date(cleaned["date"])
    if not cleaned["date"] or not cleaned["notes"]:
        raise ValueError("Informe a data e o relato da interação.")
    _validate_follow_up(cleaned)
    return cleaned


def record_audit(
    session: Session,
    company_id: int,
    event: str,
    before: Mapping[str, object] | None = None,
    after: Mapping[str, object] | None = None,
) -> CRMAudit:
    changes = {"before": dict(before or {}), "after": dict(after or {})}
    entry = CRMAudit(
        company_id=company_id,
        event=event,
        changes_json=json.dumps(changes, ensure_ascii=False),
    )
    session.add(entry)
    return entry


def create_company(session: Session, values: Mapping[str, str]) -> CRMCompany:
    cleaned = validate_company(values)
    company = CRMCompany(**cleaned)
    session.add(company)
    session.flush()
    record_audit(session, company.id, "Empresa cadastrada", after=cleaned)
    return company


def link_company_to_client(
    session: Session,
    company: CRMCompany,
    client_id: int,
    *,
    confirmed: bool,
) -> CRMCompany:
    if confirmed is not True:
        raise ValueError("Confirme o vínculo com o cliente selecionado.")
    session.flush()
    if session.scalar(select(Client.id).where(Client.id == client_id).with_for_update()) is None:
        raise ValueError("O cliente selecionado não foi encontrado.")
    session.refresh(company, attribute_names=["client_id"], with_for_update=True)
    if company.client_id == client_id:
        return company
    linked = session.scalar(select(CRMCompany.id).where(CRMCompany.client_id == client_id))
    if linked is not None:
        raise ValueError("Este cliente já está vinculado a outra empresa do CRM.")
    previous_client_id = company.client_id
    company.client_id = client_id
    record_audit(
        session,
        company.id,
        "Vínculo com cliente confirmado",
        {"client_id": previous_client_id},
        {"client_id": client_id},
    )
    return company
