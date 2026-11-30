"""Controlled CSV/XLSX imports (FR-01).

* Imports are atomic: if any row is invalid nothing is written (report returned instead).
* `dry_run=True` validates and reports without writing.
* Existing materials are never overwritten by an import — changes go through the controlled
  update path. Existing codes are reported as `skipped`.
* Opening-stock imports only create PENDING_VERIFICATION entries with a *reference* quantity.
"""

import csv
import io
from dataclasses import dataclass, field
from decimal import Decimal

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.errors import DomainError
from app.models import Material, User, Warehouse
from app.services import materials as material_svc
from app.services import opening_stock as opening_svc

MAX_ROWS = 20_000


@dataclass
class ImportReport:
    dry_run: bool
    total_rows: int = 0
    created: int = 0
    skipped: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)
    committed: bool = False


def parse_tabular(filename: str, content: bytes) -> list[dict[str, str]]:
    name = filename.lower()
    if name.endswith(".csv"):
        text = content.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        rows = [
            {_norm(k): (v or "").strip() for k, v in r.items() if k is not None} for r in reader
        ]
    elif name.endswith(".xlsx"):
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        header = next(it, None)
        if header is None:
            return []
        keys = [_norm(str(h)) if h is not None else "" for h in header]
        rows = []
        for values in it:
            if values is None or all(v is None or str(v).strip() == "" for v in values):
                continue
            rows.append(
                {
                    k: ("" if v is None else str(v).strip())
                    for k, v in zip(keys, values, strict=False)
                    if k
                }
            )
    else:
        raise DomainError("unsupported_file", "Upload a .csv or .xlsx file")
    if len(rows) > MAX_ROWS:
        raise DomainError("too_many_rows", f"Maximum {MAX_ROWS} rows per import")
    return rows


def _norm(header: str) -> str:
    return header.strip().lower().replace(" ", "_")


def _missing(row: dict, required: list[str]) -> list[str]:
    return [c for c in required if not row.get(c)]


def import_materials(
    db: Session, *, actor: User, rows: list[dict[str, str]], dry_run: bool
) -> ImportReport:
    """Columns: code*, name*, category*, uom*, description, barcode, spec_<name>..."""
    report = ImportReport(dry_run=dry_run, total_rows=len(rows))
    seen_codes: set[str] = set()
    seen_barcodes: set[str] = set()
    to_create: list[dict] = []
    for i, row in enumerate(rows, start=2):  # row 1 = header
        miss = _missing(row, ["code", "name", "category", "uom"])
        if miss:
            report.errors.append({"row": i, "error": f"Missing required: {', '.join(miss)}"})
            continue
        code = row["code"].strip().upper()
        if code in seen_codes:
            report.errors.append({"row": i, "error": f"Duplicate code {code} in file"})
            continue
        seen_codes.add(code)
        if material_svc.get_by_code(db, code) is not None:
            report.skipped.append({"row": i, "code": code, "reason": "already exists"})
            continue
        barcode = row.get("barcode") or None
        if barcode:
            if barcode in seen_barcodes:
                report.errors.append({"row": i, "error": f"Duplicate barcode {barcode} in file"})
                continue
            seen_barcodes.add(barcode)
        specs = {k[5:]: v for k, v in row.items() if k.startswith("spec_") and v}
        to_create.append(
            dict(
                code=code,
                name=row["name"],
                category=row["category"],
                uom=row["uom"],
                description=row.get("description") or None,
                specifications=specs,
                barcode=barcode,
                _row=i,
            )
        )

    if report.errors or dry_run:
        report.created = 0 if report.errors else len(to_create)
        db.rollback()
        return report

    try:
        for item in to_create:
            row_no = item.pop("_row")
            try:
                material_svc.create(db, actor=actor, commit=False, **item)
            except DomainError as e:
                report.errors.append({"row": row_no, "error": e.message})
        if report.errors:
            db.rollback()
            return report
        db.commit()
    except Exception:
        db.rollback()
        raise
    report.created = len(to_create)
    report.committed = True
    return report


def import_opening_reference(
    db: Session, *, actor: User, rows: list[dict[str, str]], source: str, dry_run: bool
) -> ImportReport:
    """Columns: warehouse_code*, material_code*, quantity*, batch_no, location.
    Creates PENDING_VERIFICATION entries only — quantities are reference, not stock."""
    report = ImportReport(dry_run=dry_run, total_rows=len(rows))
    warehouses = {w.code.upper(): w for w in db.scalars(select(Warehouse))}
    keys: set[tuple] = set()
    to_create: list[dict] = []
    for i, row in enumerate(rows, start=2):
        miss = _missing(row, ["warehouse_code", "material_code", "quantity"])
        if miss:
            report.errors.append({"row": i, "error": f"Missing required: {', '.join(miss)}"})
            continue
        wh = warehouses.get(row["warehouse_code"].upper())
        if wh is None:
            report.errors.append({"row": i, "error": f"Unknown warehouse {row['warehouse_code']}"})
            continue
        mat = db.execute(
            select(Material).where(Material.code == row["material_code"].strip().upper())
        ).scalar_one_or_none()
        if mat is None:
            report.errors.append({"row": i, "error": f"Unknown material {row['material_code']}"})
            continue
        try:
            qty = Decimal(row["quantity"].replace(",", ""))
        except Exception:
            report.errors.append({"row": i, "error": f"Invalid quantity {row['quantity']}"})
            continue
        if qty < 0:
            report.errors.append({"row": i, "error": "Quantity cannot be negative"})
            continue
        batch = row.get("batch_no", "").strip()
        key = (wh.id, mat.id, batch)
        if key in keys:
            report.errors.append({"row": i, "error": "Duplicate material/warehouse/batch in file"})
            continue
        keys.add(key)
        if opening_svc._active_entry(db, mat.id, wh.id, batch) is not None:
            report.skipped.append(
                {"row": i, "material_code": mat.code, "reason": "opening entry already exists"}
            )
            continue
        to_create.append(
            dict(
                material_id=mat.id,
                warehouse_id=wh.id,
                batch_no=batch,
                location=row.get("location") or None,
                reference_quantity=qty,
                _row=i,
            )
        )

    if report.errors or dry_run:
        report.created = 0 if report.errors else len(to_create)
        db.rollback()
        return report
    try:
        for item in to_create:
            row_no = item.pop("_row")
            try:
                opening_svc.create_pending(
                    db, actor=actor, reference_source=source, commit=False, **item
                )
            except DomainError as e:
                report.errors.append({"row": row_no, "error": e.message})
        if report.errors:
            db.rollback()
            return report
        db.commit()
    except Exception:
        db.rollback()
        raise
    report.created = len(to_create)
    report.committed = True
    return report
