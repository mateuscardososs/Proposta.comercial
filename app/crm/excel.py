from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.formula import ArrayFormula, DataTableFormula
from openpyxl.worksheet.worksheet import Worksheet
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.crm.domain import extract_emails, validate_date, warnings_for
from app.crm.models import CRMCompany, CRMContact, CRMImport
from app.crm.service import record_audit


SHEETS = ("Empresas e e-mails", "Sem e-mail confirmado")
FIELDS = {
    "name": ("Empresa / razão social", ("empresa", "nome da empresa", "razao social", "nome", "cliente", "empresas")),
    "trade_name": ("Nome fantasia", ("nome fantasia", "fantasia")),
    "cnpj": ("CNPJ", ("cnpj",)),
    "segment": ("Segmento", ("segmento", "ramo", "atividade")),
    "city": ("Cidade", ("cidade", "municipio")),
    "state": ("Estado / UF", ("estado", "uf")),
    "notes": ("Observações da empresa", ("observacoes", "observacao", "obs", "notas", "historico")),
    "source": ("Origem informada na planilha", ("origem", "fonte", "origem do contato")),
    "email": ("E-mail(s)", ("email", "e mail", "emails", "e mails", "correio eletronico")),
    "contact_name": ("Nome do contato", ("contato", "nome do contato", "responsavel")),
    "role": ("Cargo / setor", ("cargo", "setor", "departamento", "cargo ou setor")),
    "phone": ("Telefone", ("telefone", "fone", "tel", "telefone corporativo")),
    "whatsapp": ("WhatsApp corporativo", ("whatsapp", "whats app", "whatsapp corporativo")),
    "contact_notes": ("Observações do contato", ("observacoes do contato", "observacao do contato")),
    "last_contact": ("Último contato", ("ultimo contato", "data do ultimo contato")),
    "next_action": ("Próxima ação", ("proxima acao", "acompanhamento")),
    "follow_up_date": ("Data de acompanhamento", ("data de acompanhamento", "data da proxima acao", "retorno em")),
}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
MAX_UNCOMPRESSED_BYTES = 80 * 1024 * 1024
MAX_ROWS = 10_000
MAX_COLUMNS = 200
MAX_HEADER_ROW = 20
COMPANY_FIELDS = (
    "trade_name", "cnpj", "segment", "city", "state", "notes", "last_contact", "next_action", "follow_up_date",
)
CONTACT_FIELDS = ("contact_name", "role", "phone", "whatsapp", "contact_notes")


def _normalize(value: str) -> str:
    normalized = unicodedata.normalize("NFKD", value.casefold())
    plain = "".join(character for character in normalized if not unicodedata.combining(character))
    return re.sub(r"[^a-z0-9]+", " ", plain).strip()


def _serial_value(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (ArrayFormula, DataTableFormula)):
        return dict(vars(value))
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _sheet_data(sheet: Worksheet, selected_header: int | None) -> dict:
    row_count, column_count = sheet.max_row, sheet.max_column
    if row_count > MAX_ROWS + MAX_HEADER_ROW or column_count > MAX_COLUMNS:
        raise ValueError("Limite por aba de 10.000 registros e 200 colunas. Divida a planilha ou remova a área vazia excedente.")

    candidates = list(sheet.iter_rows(max_row=min(row_count, MAX_HEADER_ROW)))
    first_nonempty = next(
        (index for index, row in enumerate(candidates, 1) if any(cell.value is not None and str(cell.value).strip() for cell in row)),
        0,
    )
    header_number = first_nonempty if selected_header is None else selected_header
    if not 0 <= header_number <= len(candidates):
        raise ValueError("Escolha a linha de cabeçalho entre as primeiras 20 linhas ou use “Sem cabeçalho”.")

    header_values = candidates[header_number - 1] if header_number else ()
    headers = [
        str(header_values[index].value)
        if header_number and header_values[index].value is not None
        else f"Coluna {get_column_letter(index + 1)}"
        for index in range(column_count)
    ]
    letters = [get_column_letter(index + 1) for index in range(column_count)]
    aliases = list(map(_normalize, headers))
    mapping = {
        field: next((str(index) for index, label in enumerate(aliases) if label in names), "")
        for field, (_, names) in FIELDS.items()
    }
    rows = []
    for row_number, row in enumerate(sheet.iter_rows(min_row=header_number + 1), header_number + 1):
        cells = {
            index: {
                "column": index,
                "header": headers[index],
                "coordinate": f"{letters[index]}{row_number}",
                "value": _serial_value(cell.value),
                "type": cell.data_type,
                "comment": cell.comment.text if cell.comment else "",
                "comment_author": cell.comment.author if cell.comment else "",
                "hyperlink": (cell.hyperlink.target or cell.hyperlink.location or "") if cell.hyperlink else "",
                "hyperlink_target": (cell.hyperlink.target or "") if cell.hyperlink else "",
                "hyperlink_location": (cell.hyperlink.location or "") if cell.hyperlink else "",
                "number_format": cell.number_format,
            }
            for index, cell in enumerate(row)
            if cell.value is not None or cell.comment or cell.hyperlink
        }
        if any(cell["value"] is not None and str(cell["value"]).strip()
               or cell["comment"] or cell["hyperlink"] for cell in cells.values()):
            rows.append({"row": row_number, "cells": cells})
    return {
        "name": sheet.title,
        "headers": headers,
        "columns": list(zip(headers, letters)),
        "header_row": header_number,
        "candidates": [
            (index, " | ".join(str(cell.value if cell.value is not None else "")[:55] for cell in row[:5]))
            for index, row in enumerate(candidates, 1)
        ],
        "rows": rows,
        "mapping": mapping,
    }


def read_workbook(payload: bytes, filename: str, headers: dict[str, int] | None = None) -> dict:
    if len(payload) > MAX_UPLOAD_BYTES:
        raise ValueError("Arquivo muito grande. O limite é 15 MB.")
    try:
        with ZipFile(BytesIO(payload)) as archive:
            size = sum(item.file_size for item in archive.infolist())
    except (BadZipFile, OSError) as exc:
        raise ValueError("Não foi possível ler o arquivo. Selecione uma planilha .xlsx válida.") from exc
    if size > MAX_UNCOMPRESSED_BYTES:
        raise ValueError("Excel descompactado excede 80 MB. Divida a planilha em arquivos menores.")
    try:
        workbook = load_workbook(BytesIO(payload), data_only=False, keep_links=False)
    except Exception as exc:
        raise ValueError("Não foi possível ler o arquivo. Selecione uma planilha .xlsx válida.") from exc
    try:
        missing = [sheet_name for sheet_name in SHEETS if sheet_name not in workbook.sheetnames]
        if missing:
            names = " e ".join(f"“{sheet_name}”" for sheet_name in missing)
            raise ValueError(f"A planilha precisa conter as duas abas solicitadas. Ausentes {names}.")
        sheets = []
        for name in SHEETS:
            sheet = workbook[name]
            if not isinstance(sheet, Worksheet):
                raise ValueError(f"A aba “{name}” precisa conter uma planilha de dados.")
            sheets.append(_sheet_data(sheet, (headers or {}).get(name)))
    finally:
        workbook.close()
    count = sum(len(sheet["rows"]) for sheet in sheets)
    if count > MAX_ROWS:
        raise ValueError("O limite é de 10.000 registros por importação.")
    if not count and not any(sheet["header_row"] for sheet in sheets):
        raise ValueError("Nenhum registro encontrado nas duas abas.")
    return {"filename": filename, "sheets": sheets, "count": count}


def _active_value(row: dict, mapping: dict, field: str) -> str:
    index = mapping.get(field, "")
    cell = row["cells"].get(int(index)) if index != "" else None
    if cell is None or cell["type"] == "f" or cell["value"] is None:
        return ""
    return str(cell["value"]).strip()


def _prepare_row(filename: str, sheet: dict, row: dict) -> dict:
    values = {field: _active_value(row, sheet["mapping"], field) for field in FIELDS}
    emails = extract_emails(values["email"])
    source = f"{filename} · {sheet['name']} · linha {row['row']}"
    if values["source"]:
        source += f" · {values['source']}"
    notes = f"{values['notes']} {values['contact_notes']}"
    warnings = list(dict.fromkeys(
        warning for email in emails or [""] for warning in warnings_for(email, notes)
    ))
    if not values["name"]:
        warnings.append("Nome da empresa ausente. Confira a linha original.")
    if values["email"] and not emails:
        warnings.append("Conteúdo da coluna de e-mail sem endereço reconhecido. Confira a coluna original.")
    if any(cell["type"] == "f" for cell in row["cells"].values()):
        warnings.append("Fórmula preservada no original, sem cálculo ou preenchimento automático.")
    for field in ("last_contact", "follow_up_date"):
        candidate = values[field].partition("T")[0] if re.match(r"^\d{4}-\d{2}-\d{2}T", values[field]) else values[field]
        try:
            values[field] = validate_date(candidate)
        except ValueError:
            values[field] = ""
            warnings.append(f"Data não reconhecida em {FIELDS[field][0].lower()}. Confira a coluna original.")
    if values["follow_up_date"] and not values["next_action"]:
        values["follow_up_date"] = ""
        warnings.append("Data de acompanhamento sem descrição de ação. Confira a coluna original.")
    return {
        "name": values["name"] or f"Empresa não identificada (linha {row['row']})",
        "values": values,
        "mapped": {field for field, index in sheet["mapping"].items() if index != ""},
        "emails": emails,
        "source": source,
        "warnings": warnings,
        "duplicates": [],
        "original": {
            "filename": filename,
            "sheet": sheet["name"],
            "row": row["row"],
            "header_row": sheet["header_row"],
            "headers": sheet["headers"],
            "cells": list(row["cells"].values()),
        },
    }


def prepare_rows(workbook: dict) -> list[dict]:
    return [
        _prepare_row(workbook["filename"], sheet, row)
        for sheet in workbook["sheets"]
        for row in sheet["rows"]
    ]


def flag_duplicates(session: Session, rows: list[dict]) -> None:
    counts = Counter(email.lower() for row in rows for email in row["emails"])
    if not counts:
        return
    existing = defaultdict(list)
    matched = session.execute(
        select(CRMContact.email, CRMCompany.id, CRMCompany.name)
        .join(CRMCompany, CRMContact.company_id == CRMCompany.id)
        .where(CRMContact.email != "")
        .distinct()
        .order_by(CRMCompany.id)
        .execution_options(yield_per=1000)
    )
    for email, company_id, name in matched:
        key = email.lower()
        if key in counts:
            company = {"id": company_id, "name": name}
            if not existing[key] or existing[key][-1]["id"] != company_id:
                existing[key].append(company)
    for row in rows:
        for email in row["emails"]:
            key = email.lower()
            if counts[key] > 1 or key in existing:
                row["duplicates"].append({"email": email, "in_file": counts[key], "existing": existing[key]})


def original_matches(directory: Path, checksum: str) -> bool:
    path = directory / f"{checksum}.xlsx"
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest() == checksum
    except FileNotFoundError:
        return False


def _archive_original(directory: Path, payload: bytes, checksum: str) -> None:
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    target = directory / f"{checksum}.xlsx"
    with NamedTemporaryFile(dir=directory) as temporary:
        temporary.write(payload)
        temporary.flush()
        os.fsync(temporary.fileno())
        try:
            os.link(temporary.name, target)
        except FileExistsError:
            if not original_matches(directory, checksum):
                raise ValueError("Há um arquivo original divergente para este checksum. Verifique o arquivo arquivado.")


def save_import(*, session: Session, workbook: dict, rows: list[dict], payload: bytes, directory: Path) -> None:
    """Reserve a checksum and write one batch inside the caller's transaction."""
    checksum = hashlib.sha256(payload).hexdigest()
    insert = postgresql_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    import_id = session.scalar(
        insert(CRMImport)
        .values(checksum=checksum, filename=workbook["filename"], row_count=len(rows))
        .on_conflict_do_nothing(index_elements=[CRMImport.checksum])
        .returning(CRMImport.id)
    )
    if import_id is None:
        _archive_original(directory, payload, checksum)
        return
    for row in rows:
        values = row["values"]
        company = CRMCompany(
            name=row["name"],
            status="A revisar",
            source=row["source"],
            original_json=json.dumps(row["original"], ensure_ascii=False),
            import_id=import_id,
            **{field: values[field] for field in COMPANY_FIELDS},
        )
        session.add(company)
        session.flush()
        if row["emails"] or any(values[field] for field in CONTACT_FIELDS):
            for email in row["emails"] or [""]:
                session.add(CRMContact(
                    company_id=company.id,
                    name=values["contact_name"],
                    role=values["role"],
                    email=email,
                    phone=values["phone"],
                    whatsapp=values["whatsapp"],
                    notes=values["contact_notes"],
                    source=row["source"],
                    validation="A validar",
                ))
        record_audit(
            session, company.id, "Importado como A revisar",
            after={"source": row["source"], "status": "A revisar"},
        )
    session.flush()
    # If the commit fails, the private, content-addressed copy is safe to reuse on retry.
    _archive_original(directory, payload, checksum)
