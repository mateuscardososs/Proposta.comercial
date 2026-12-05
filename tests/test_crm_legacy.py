from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from contextlib import closing

import pytest
from sqlalchemy import select

from app.crm.legacy import migrate_sqlite
from app.crm.models import CRMAudit, CRMCompany, CRMContact, CRMImport, CRMInteraction, CRMProposal
from app.models import Client, ClientCampaignContact


@pytest.fixture
def legacy(tmp_path):
    database = tmp_path / "snapshot # português.sqlite3"
    workbook = b"original workbook contents"
    checksum = hashlib.sha256(workbook).hexdigest()
    originals = tmp_path / "originals"
    originals.mkdir()
    source_workbook = originals / f"{checksum}.xlsx"
    source_workbook.write_bytes(workbook)

    rows = {
        "imports": {
            "id": 41,
            "checksum": checksum,
            "filename": "Prospecção original.xlsx",
            "created_at": "2026-11-29T10:20:30Z",
            "row_count": 2,
        },
        "companies": {
            "id": 76,
            "name": "Empresa Duplicada",
            "trade_name": "Balanças & Cia",
            "cnpj": "00123",
            "segment": "Operação",
            "city": "Recife",
            "state": "PE",
            "status": "Não prospectar",
            "source": "Planilha / aba 2",
            "notes": "  Observações sem normalização  ",
            "last_contact": "ontem",
            "next_action": "Confirmar",
            "follow_up_date": "2026-12-24",
            "original_json": '{ "campos": ["versão original"] }',
            "import_id": 41,
            "reviewed_at": "2026-12-01T20:05:04+00:00",
            "created_at": "2026-11-29T10:20:31Z",
        },
        "contacts": {
            "id": 2**32 + 1,
            "company_id": 76,
            "name": "Contato de teste",
            "role": "Compras",
            "email": "USUÁRIO@exemplo.invalid",
            "phone": "0123",
            "whatsapp": "0456",
            "validation": "Antigo",
            "notes": "Só consta na planilha",
            "source": "Origem manual",
        },
        "proposals": {
            "id": 16,
            "company_id": 76,
            "kind": "Serviço",
            "number": "0007",
            "date": "2026-12-01",
            "description": "Inspeção",
            "amount_cents": 23_456_789_000,
            "status": "Expirada",
            "notes": "Proposta do CRM",
        },
        "interactions": {
            "id": 31,
            "company_id": 76,
            "kind": "Nota interna",
            "date": "2026-12-02",
            "notes": "Retorno",
            "next_action": "Revisar",
            "follow_up_date": "",
            "created_at": "2026-12-02T12:03:04Z",
        },
        "audit": {
            "id": 99,
            "company_id": 76,
            "event": "Classificação confirmada",
            "changes_json": '{ "after": { "status": "Não prospectar" } }',
            "created_at": "2026-12-01T20:05:04Z",
        },
    }
    foreign_keys = {
        "companies": "FOREIGN KEY (import_id) REFERENCES imports (id)",
        "contacts": "FOREIGN KEY (company_id) REFERENCES companies (id)",
        "proposals": "FOREIGN KEY (company_id) REFERENCES companies (id)",
        "interactions": "FOREIGN KEY (company_id) REFERENCES companies (id)",
        "audit": "FOREIGN KEY (company_id) REFERENCES companies (id)",
    }
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = ON")
        for table, row in rows.items():
            columns = ["id INTEGER PRIMARY KEY"]
            columns.extend(
                f"{key} {'INTEGER' if isinstance(value, int) else 'TEXT'}"
                for key, value in row.items()
                if key != "id"
            )
            if table in foreign_keys:
                columns.append(foreign_keys[table])
            params = ", ".join("?" for _ in row)
            connection.execute(f"CREATE TABLE {table} ({', '.join(columns)})")
            connection.execute(f"INSERT INTO {table} VALUES ({params})", tuple(row.values()))
        second_company = dict(rows["companies"], id=77, status="A revisar", reviewed_at=None)
        params = ", ".join("?" for _ in second_company)
        connection.execute(f"INSERT INTO companies VALUES ({params})", tuple(second_company.values()))
    return database, rows, source_workbook


def test_migrates_every_legacy_field_and_keeps_companies_separate(db, legacy, tmp_path):
    database, rows, source_workbook = legacy
    archive = tmp_path / "destination"
    original_database = database.read_bytes()
    client = Client(id=76, razao_social="Empresa Duplicada", cnpj="00123")
    db.add(client)
    db.flush()

    counts = migrate_sqlite(db, database, archive)

    assert counts == dict.fromkeys(rows, 1) | {"companies": 2}
    by_table = {
        "imports": (CRMImport, CRMImport.source_import_id),
        "companies": (CRMCompany, CRMCompany.source_company_id),
        "contacts": (CRMContact, CRMContact.source_contact_id),
        "proposals": (CRMProposal, CRMProposal.source_proposal_id),
        "interactions": (CRMInteraction, CRMInteraction.source_interaction_id),
        "audit": (CRMAudit, CRMAudit.source_audit_id),
    }
    for table, (entity, source_id) in by_table.items():
        source = rows[table]
        record = db.scalar(select(entity).where(source_id == source["id"]))
        assert record is not None
        assert json.loads(record.source_snapshot_json) == source
        for name, value in source.items():
            if name not in {"id", "company_id", "import_id"}:
                assert getattr(record, name) == value

    company = db.scalar(select(CRMCompany).where(CRMCompany.source_company_id == 76))
    assert company.client_id is None
    assert company.import_id == db.scalar(select(CRMImport.id))
    assert db.scalars(select(CRMCompany.status).order_by(CRMCompany.id)).all() == ["Não prospectar", "A revisar"]
    for entity in [CRMContact, CRMProposal, CRMInteraction, CRMAudit]:
        assert db.scalar(select(entity.company_id)) == company.id
    assert db.scalars(select(ClientCampaignContact)).all() == []
    assert database.read_bytes() == original_database
    assert (archive / source_workbook.name).read_bytes() == source_workbook.read_bytes()


def test_rerun_keeps_local_corrections_and_snapshot(db, legacy, tmp_path):
    database, rows, source_workbook = legacy
    archive = tmp_path / "destination"
    migrate_sqlite(db, database, archive)
    db.commit()
    company = db.scalar(select(CRMCompany).where(CRMCompany.source_company_id == 76))
    company.notes = "Ajuste humano feito no sistema novo"
    company.status = "Cliente ativo"
    db.commit()
    archive_stat = (archive / source_workbook.name).stat()

    assert migrate_sqlite(db, database, archive) == dict.fromkeys(rows, 0)
    assert company.notes == "Ajuste humano feito no sistema novo"
    assert company.status == "Cliente ativo"
    assert json.loads(company.source_snapshot_json) == rows["companies"]
    assert (archive / source_workbook.name).stat().st_ino == archive_stat.st_ino


def test_destination_archive_may_be_prepared_by_caller(db, legacy, tmp_path):
    database, _, source_workbook = legacy
    archive = tmp_path / "destination"
    archive.mkdir()
    source_workbook.rename(archive / source_workbook.name)

    assert migrate_sqlite(db, database, archive)["imports"] == 1


def test_existing_archive_with_wrong_hash_is_preserved_and_rejected(db, legacy, tmp_path):
    database, _, source_workbook = legacy
    archive = tmp_path / "destination"
    archive.mkdir()
    archived = archive / source_workbook.name
    archived.write_bytes(b"wrong contents")

    with pytest.raises(ValueError, match="SHA-256"):
        migrate_sqlite(db, database, archive)

    assert archived.read_bytes() == b"wrong contents"
    assert db.scalars(select(CRMImport)).all() == []


def test_missing_workbook_aborts_and_missing_database_is_never_created(db, legacy, tmp_path):
    database, _, source_workbook = legacy
    source_workbook.unlink()

    with pytest.raises(FileNotFoundError):
        migrate_sqlite(db, database, tmp_path / "destination")
    assert db.scalars(select(CRMImport)).all() == []

    missing = tmp_path / "missing.sqlite3"
    with pytest.raises(FileNotFoundError):
        migrate_sqlite(db, missing, tmp_path / "destination")
    assert not missing.exists()


def test_migration_does_not_commit_caller_transaction(db, legacy, tmp_path):
    database, _, _ = legacy
    migrate_sqlite(db, database, tmp_path / "destination")
    db.rollback()

    assert db.scalars(select(CRMCompany)).all() == []


def test_checksum_collision_with_native_import_is_reported(db, legacy, tmp_path):
    database, rows, _ = legacy
    db.add(CRMImport(checksum=rows["imports"]["checksum"], filename="Nativo.xlsx", row_count=12))
    db.commit()

    with pytest.raises(ValueError, match="checksum"):
        migrate_sqlite(db, database, tmp_path / "destination")

    assert db.scalar(select(CRMImport.filename)) == "Nativo.xlsx"
    assert db.scalars(select(CRMCompany)).all() == []


def test_rejects_orphan_when_source_company_only_exists_in_destination(db, legacy, tmp_path):
    database, rows, _ = legacy
    migrate_sqlite(db, database, tmp_path / "initial-archive")
    db.commit()
    orphaned_snapshot = tmp_path / "new-snapshot.sqlite3"
    shutil.copyfile(database, orphaned_snapshot)

    source_company_id = rows["companies"]["id"]
    source_contact_id = rows["contacts"]["id"]
    with closing(sqlite3.connect(orphaned_snapshot)) as connection, connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        for table in ("proposals", "interactions", "audit"):
            connection.execute(f"UPDATE {table} SET company_id = 77")
        connection.execute("DELETE FROM companies WHERE id = ?", (source_company_id,))
        connection.execute("UPDATE contacts SET id = ?", (source_contact_id + 1,))

    archive = tmp_path / "new-archive"
    with pytest.raises(ValueError, match="chave estrangeira.*contacts"):
        migrate_sqlite(db, orphaned_snapshot, archive)

    assert not archive.exists()
    assert not db.in_transaction()
    assert db.scalars(select(CRMContact.source_contact_id)).all() == [source_contact_id]
    assert db.scalars(select(CRMCompany.source_company_id).order_by(CRMCompany.source_company_id)).all() == [76, 77]


def test_rejects_snapshot_that_fails_sqlite_integrity_check(db, legacy, tmp_path):
    database, _, _ = legacy
    contents = bytearray(database.read_bytes())
    # The SQLite header stores the freelist page count at bytes 36 through 39.
    freelist_page_count = slice(36, 40)
    original_count = int.from_bytes(contents[freelist_page_count], "big")
    contents[freelist_page_count] = (original_count + 1).to_bytes(4, "big")
    database.write_bytes(contents)

    archive = tmp_path / "invalid-archive"
    with pytest.raises(ValueError, match="integridade"):
        migrate_sqlite(db, database, archive)

    assert not archive.exists()
    assert not db.in_transaction()
    assert db.scalars(select(CRMImport)).all() == []
