"""Importa um snapshot do CRM SQLite para novas tabelas do sistema comercial.

Exige DATABASE_URL explícita. Por padrão apenas confere a fonte; use --apply para gravar.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--archive-dir', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args()
    source = args.source.resolve(strict=True)
    with sqlite3.connect(source.as_uri()+'?mode=ro', uri=True) as db:
        if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
            raise RuntimeError('O snapshot SQLite não passou na verificação de integridade.')
        counts = {table: db.execute('SELECT count(*) FROM '+table).fetchone()[0]
                  for table in ['imports','companies','contacts','proposals','interactions','audit']}
    if not args.apply:
        print(json.dumps({'mode':'preview','source_counts':counts}, ensure_ascii=False))
        return 0
    if not os.environ.get('DATABASE_URL'):
        raise RuntimeError('Defina DATABASE_URL explicitamente no ambiente antes de aplicar a migração.')
    from app import models  # noqa: F401
    from app.crm import models as crm_models  # noqa: F401
    from app.crm.legacy import migrate_sqlite
    from app.db import Base, SessionLocal, engine

    # Create only additive CRM tables; do not rebuild or migrate legacy tables here.
    tables = [table for table in Base.metadata.sorted_tables if table.name.startswith('crm_')]
    with engine.begin() as connection:
        Base.metadata.create_all(bind=connection, tables=tables, checkfirst=True)
    with SessionLocal.begin() as session:
        inserted = migrate_sqlite(session, source, args.archive_dir)
    print(json.dumps({'mode':'applied','source_counts':counts,'inserted':inserted}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
