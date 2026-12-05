from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from .models import CRMAudit, CRMCompany, CRMContact, CRMImport, CRMInteraction, CRMProposal


# Keep the order used to resolve imported foreign keys.
_SOURCE_TABLES = (
    ("imports", CRMImport.source_import_id),
    ("companies", CRMCompany.source_company_id),
    ("contacts", CRMContact.source_contact_id),
    ("proposals", CRMProposal.source_proposal_id),
    ("interactions", CRMInteraction.source_interaction_id),
    ("audit", CRMAudit.source_audit_id),
)
_INSERT_BY_DIALECT = {"postgresql": postgresql_insert, "sqlite": sqlite_insert}


def _verify_workbook(path: Path, checksum: str) -> None:
    if path.is_symlink():
        raise ValueError(f"O original arquivado precisa ser um arquivo, não um link: {path.name}")
    with path.open("rb") as workbook:
        digest = hashlib.file_digest(workbook, "sha256").hexdigest()
    if digest != checksum:
        raise ValueError(f"O SHA-256 do original arquivado não confere: {checksum}.xlsx")


def _archive_workbook(source_dir: Path, archive_dir: Path, checksum: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", checksum):
        raise ValueError("Checksum SHA-256 inválido no registro de importação do CRM.")
    filename = f"{checksum}.xlsx"
    destination = archive_dir / filename
    if destination.exists() or destination.is_symlink():
        _verify_workbook(destination, checksum)
        return

    archive_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    with NamedTemporaryFile(dir=archive_dir, prefix=".crm-", suffix=".tmp") as pending:
        with (source_dir / filename).open("rb") as source:
            shutil.copyfileobj(source, pending)
        pending.flush()
        temporary_path = Path(pending.name)
        _verify_workbook(temporary_path, checksum)
        os.fsync(pending.fileno())
        # Publish the verified file atomically without replacing another copy.
        try:
            destination.hardlink_to(temporary_path)
        except FileExistsError:
            _verify_workbook(destination, checksum)


def _validate_snapshot(source: sqlite3.Connection) -> None:
    integrity = source.execute("PRAGMA integrity_check").fetchone()
    if integrity is None or integrity[0] != "ok":
        raise ValueError("O snapshot SQLite do CRM falhou na verificação de integridade.")
    violation = source.execute("PRAGMA foreign_key_check").fetchone()
    if violation is not None:
        table, row_id, parent, _ = violation
        raise ValueError(
            f"Violação de chave estrangeira do snapshot SQLite em {table} "
            f"(linha {row_id}, referência a {parent})."
        )


def migrate_sqlite(session: Session, sqlite_path: Path, archive_dir: Path) -> dict[str, int]:
    """Copy a legacy SQLite snapshot and return insert counts; caller commits or rolls back.

    Verified, checksum-addressed files are retained if the caller rolls back, so a
    later run can reuse them. Offer either the sibling 'originals' directory or
    pre-staged copies in archive_dir.
    """
    source_path = Path(sqlite_path).resolve(strict=True)
    archive_dir = Path(archive_dir)
    dialect = session.get_bind().dialect.name
    insert = _INSERT_BY_DIALECT[dialect]
    counts = dict.fromkeys((table for table, _ in _SOURCE_TABLES), 0)
    target_ids: dict[str, dict[int, int]] = {}

    with closing(sqlite3.connect(f"{source_path.as_uri()}?mode=ro", uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("BEGIN")
        _validate_snapshot(source)
        imports = source.execute("SELECT * FROM imports ORDER BY id").fetchall()
        for row in imports:
            _archive_workbook(source_path.parent / "originals", archive_dir, row["checksum"])

        for table_name, source_id in _SOURCE_TABLES:
            table = source_id.class_.__table__
            ids = dict(session.execute(
                select(source_id, table.c.id).where(source_id.is_not(None))
            ).tuples().all())
            target_ids[table_name] = ids
            rows = imports if table_name == "imports" else source.execute(f"SELECT * FROM {table_name} ORDER BY id")
            for row in rows:
                legacy_id = row["id"]
                if legacy_id in ids:
                    continue
                values = _target_values(table.c.keys(), source_id.key, row, target_ids)
                statement = insert(table).values(**values)
                if table_name == "imports":
                    # The workbook checksum is unique even for uploads made in the new CRM.
                    statement = statement.on_conflict_do_nothing()
                else:
                    statement = statement.on_conflict_do_nothing(index_elements=[source_id])
                target_id = session.scalar(statement.returning(table.c.id))
                if target_id is None:
                    target_id = session.scalar(select(table.c.id).where(source_id == legacy_id))
                    if target_id is None:
                        raise ValueError("O checksum da importação legada já pertence a outra importação no CRM.")
                else:
                    counts[table_name] += 1
                ids[legacy_id] = target_id
    return counts


def _target_values(
    columns: list[str],
    source_id_key: str,
    row: sqlite3.Row,
    target_ids: dict[str, dict[int, int]],
) -> dict[str, object]:
    remapped = {"id", source_id_key, "source_snapshot_json", "client_id", "company_id", "import_id"}
    values = {key: row[key] for key in columns if key not in remapped}
    values[source_id_key] = row["id"]
    values["source_snapshot_json"] = json.dumps(dict(row), ensure_ascii=False)
    if "import_id" in columns and row["import_id"] is not None:
        values["import_id"] = target_ids["imports"][row["import_id"]]
    if "company_id" in columns:
        values["company_id"] = target_ids["companies"][row["company_id"]]
    return values
