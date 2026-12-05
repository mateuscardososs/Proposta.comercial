from __future__ import annotations

from sqlalchemy import BigInteger, ForeignKey, Integer, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base

from .domain import utc_timestamp


class SourceSnapshotMixin:
    source_snapshot_json: Mapped[str | None] = mapped_column(Text)


class CRMImport(SourceSnapshotMixin, Base):
    __tablename__ = "crm_imports"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_import_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    checksum: Mapped[str] = mapped_column(Text, unique=True)
    filename: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, default=utc_timestamp)
    row_count: Mapped[int] = mapped_column(BigInteger)


class CRMCompany(SourceSnapshotMixin, Base):
    __tablename__ = "crm_companies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[int | None] = mapped_column(ForeignKey("clients.id", ondelete="RESTRICT"), unique=True)
    source_company_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    name: Mapped[str] = mapped_column(Text)
    trade_name: Mapped[str] = mapped_column(Text, default="")
    cnpj: Mapped[str] = mapped_column(Text, default="")
    segment: Mapped[str] = mapped_column(Text, default="")
    city: Mapped[str] = mapped_column(Text, default="")
    state: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(Text, default="A revisar", index=True)
    source: Mapped[str] = mapped_column(Text, default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    last_contact: Mapped[str] = mapped_column(Text, default="")
    next_action: Mapped[str] = mapped_column(Text, default="")
    follow_up_date: Mapped[str] = mapped_column(Text, default="")
    original_json: Mapped[str] = mapped_column(Text, default="{}")
    import_id: Mapped[int | None] = mapped_column(ForeignKey("crm_imports.id"), index=True)
    reviewed_at: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, default=utc_timestamp)


class CRMContact(SourceSnapshotMixin, Base):
    __tablename__ = "crm_contacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("crm_companies.id"), index=True)
    source_contact_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    name: Mapped[str] = mapped_column(Text, default="")
    role: Mapped[str] = mapped_column(Text, default="")
    email: Mapped[str] = mapped_column(Text, default="")
    phone: Mapped[str] = mapped_column(Text, default="")
    whatsapp: Mapped[str] = mapped_column(Text, default="")
    validation: Mapped[str] = mapped_column(Text, default="A validar")
    notes: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(Text, default="")


class CRMProposal(SourceSnapshotMixin, Base):
    __tablename__ = "crm_proposals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("crm_companies.id"), index=True)
    source_proposal_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    kind: Mapped[str] = mapped_column(Text)
    number: Mapped[str] = mapped_column(Text, default="")
    date: Mapped[str] = mapped_column(Text, default="")
    description: Mapped[str] = mapped_column(Text)
    amount_cents: Mapped[int | None] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(Text, default="A confirmar")
    notes: Mapped[str] = mapped_column(Text, default="")


class CRMInteraction(SourceSnapshotMixin, Base):
    __tablename__ = "crm_interactions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("crm_companies.id"), index=True)
    source_interaction_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    kind: Mapped[str] = mapped_column(Text)
    date: Mapped[str] = mapped_column(Text)
    notes: Mapped[str] = mapped_column(Text)
    next_action: Mapped[str] = mapped_column(Text, default="")
    follow_up_date: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[str] = mapped_column(Text, default=utc_timestamp)


class CRMAudit(SourceSnapshotMixin, Base):
    __tablename__ = "crm_audit"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    company_id: Mapped[int] = mapped_column(ForeignKey("crm_companies.id"), index=True)
    source_audit_id: Mapped[int | None] = mapped_column(BigInteger, unique=True)
    event: Mapped[str] = mapped_column(Text)
    changes_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text, default=utc_timestamp)
