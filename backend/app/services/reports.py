"""Operational dashboards (TRD 6.8): inventory, procurement, supplier and finance.

Every figure is read live from the transactional tables (or the latest supplier-performance
snapshot); nothing here is stored or editable. Each report has the same shape — KPI tiles plus
tables — so the UI and the Excel export can render any of them generically.
"""

import io
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from app.core.rbac import P
from app.models import (
    CreditNote,
    CreditNoteStatus,
    Facility,
    GoodsReceipt,
    InventoryBalance,
    InvoicePayment,
    InvoiceStatus,
    Material,
    PoStatus,
    ProcurementRequirement,
    ProposalStatus,
    PurchaseOrder,
    PurchaseProposal,
    Quotation,
    QuotationStatus,
    ReceiptStatus,
    Rfq,
    RfqStatus,
    ShortageStatus,
    ShortageTicket,
    StockReservation,
    StockStatus,
    Supplier,
    SupplierInvoice,
    SupplierRatingOverride,
    User,
    Warehouse,
)
from app.services import invoices as inv_svc
from app.services import performance
from app.services import receiving as rcv

ZERO = Decimal(0)

REPORTS: dict[str, tuple[str, P]] = {
    "inventory": ("Inventory", P.INVENTORY_READ),
    "procurement": ("Procurement", P.PROCUREMENT_READ),
    "suppliers": ("Supplier performance", P.SUPPLIERS_READ),
    "finance": ("Finance", P.INVOICES_READ),
}


def _today() -> date:
    return datetime.now(UTC).date()


def _q(v) -> str:
    return format(Decimal(v).normalize(), "f") if v is not None else None


def _m(v) -> str:
    return format(Decimal(v).quantize(Decimal("0.01")), "f") if v is not None else None


def _kpi(key, label, value, *, unit=None, tone=None, href=None) -> dict:
    return {"key": key, "label": label, "value": value, "unit": unit, "tone": tone, "href": href}


def _col(key, label, type_="text") -> dict:
    return {"key": key, "label": label, "type": type_}


def _table(key, title, columns, rows, *, note=None) -> dict:
    return {"key": key, "title": title, "columns": columns, "rows": rows, "note": note}


# ---------------------------------------------------------------- inventory
def _open_po_lines(db: Session, today: date) -> list[dict]:
    out = []
    pos = db.scalars(
        select(PurchaseOrder)
        .where(
            PurchaseOrder.status.in_(
                [PoStatus.ISSUED.value, PoStatus.SENT.value, PoStatus.PARTIALLY_RECEIVED.value]
            )
        )
        .order_by(PurchaseOrder.id)
    ).all()
    facts = inv_svc.prefetch_po_facts(db, [po.id for po in pos])
    for po in pos:
        promised = po.current.delivery_date
        lines = rcv.po_lines(
            db, po, receipts=facts.receipts.get(po.id, []), cases=facts.cases.get(po.id, [])
        )
        for ln in lines.values():
            outstanding = ln["ordered"] - ln["received"]
            if outstanding <= 0:
                continue
            late = (today - promised).days if promised and promised < today else 0
            out.append(
                {
                    "po_id": po.id,
                    "po": po.number,
                    "po_status": po.status,
                    "supplier": f"{po.supplier.code} {po.supplier.legal_name}",
                    "supplier_id": po.supplier_id,
                    "material": ln["material_code"],
                    "uom": ln["uom"],
                    "ordered": _q(ln["ordered"]),
                    "received": _q(ln["received"]),
                    "outstanding": _q(outstanding),
                    "promised": promised.isoformat() if promised else None,
                    "days_late": late,
                }
            )
    return out


def inventory(db: Session) -> dict:
    today = _today()

    def bucket(s: StockStatus):
        return func.coalesce(
            func.sum(
                case((InventoryBalance.stock_status == s.value, InventoryBalance.quantity), else_=0)
            ),
            0,
        )

    stock = db.execute(
        select(
            Material,
            Warehouse,
            bucket(StockStatus.USABLE),
            bucket(StockStatus.QUARANTINE),
            bucket(StockStatus.REJECTED),
            bucket(StockStatus.DAMAGED),
        )
        .join(Material, Material.id == InventoryBalance.material_id)
        .join(Warehouse, Warehouse.id == InventoryBalance.warehouse_id)
        .group_by(Material.id, Warehouse.id)
        .having(func.sum(InventoryBalance.quantity) != 0)
        .order_by(Material.code, Warehouse.code)
    ).all()
    reserved = {
        (m, w): q
        for m, w, q in db.execute(
            select(
                StockReservation.material_id,
                StockReservation.warehouse_id,
                func.sum(
                    StockReservation.quantity_reserved
                    - StockReservation.quantity_issued
                    - StockReservation.quantity_released
                ),
            ).group_by(StockReservation.material_id, StockReservation.warehouse_id)
        )
    }
    rows = []
    for m, w, u, qn, rj, dm in stock:
        r = reserved.get((m.id, w.id)) or ZERO
        rows.append(
            {
                "material": f"{m.code} {m.name}",
                "material_id": m.id,
                "critical": m.is_critical,
                "warehouse": w.code,
                "uom": m.uom,
                "usable": _q(u),
                "reserved": _q(r),
                "available": _q(u - r),
                "quarantine": _q(qn),
                "rejected": _q(rj),
                "damaged": _q(dm),
            }
        )
    shortages = db.execute(
        select(
            Material,
            func.count(ShortageTicket.id),
            func.sum(ShortageTicket.quantity_short),
            func.string_agg(func.distinct(Facility.code), ", "),
        )
        .join(Material, Material.id == ShortageTicket.material_id)
        .join(Facility, Facility.id == ShortageTicket.facility_id)
        .where(ShortageTicket.status == ShortageStatus.OPEN.value)
        .group_by(Material.id)
        .order_by(func.sum(ShortageTicket.quantity_short).desc())
    ).all()
    low = [
        {
            "material": f"{m.code} {m.name}",
            "critical": m.is_critical,
            "uom": m.uom,
            "open_tickets": n,
            "quantity_short": _q(q),
            "facilities": fac,
        }
        for m, n, q, fac in shortages
    ]
    pending = _open_po_lines(db, today)
    to_inspect = db.scalars(
        select(GoodsReceipt)
        .where(GoodsReceipt.status == ReceiptStatus.PENDING_INSPECTION.value)
        .order_by(GoodsReceipt.id)
    ).all()
    insp = [
        {
            "grn": g.number,
            "grn_id": g.id,
            "supplier": f"{g.supplier.code} {g.supplier.legal_name}",
            "warehouse": g.warehouse.code,
            "delivered": g.delivery_date.isoformat(),
            "waiting_days": (today - g.delivery_date).days,
            "lines": ", ".join(f"{ln.material.code} {_q(ln.quantity_received)}" for ln in g.lines),
        }
        for g in to_inspect
    ]
    return {
        "kpis": [
            _kpi(
                "usable_lines",
                "Stock lines with usable quantity",
                sum(1 for r in rows if Decimal(r["usable"]) > 0),
                href="/inventory",
            ),
            _kpi(
                "fully_reserved",
                "Lines fully reserved (nothing available)",
                sum(1 for r in rows if Decimal(r["usable"]) > 0 >= Decimal(r["available"])),
                tone="amber",
            ),
            _kpi(
                "low_stock",
                "Materials short (open shortages)",
                len(low),
                tone="red" if low else None,
                href="/procurement",
            ),
            _kpi(
                "pending_receipts",
                "PO lines awaiting delivery",
                len(pending),
                href="/purchase-orders",
            ),
            _kpi(
                "quarantine",
                "Deliveries in quarantine (awaiting inspection)",
                len(insp),
                tone="amber" if insp else None,
                href="/receipts",
            ),
            _kpi(
                "rejected_lines",
                "Lines holding rejected/damaged stock",
                sum(1 for r in rows if Decimal(r["rejected"]) + Decimal(r["damaged"]) > 0),
            ),
        ],
        "tables": [
            _table(
                "stock",
                "Stock position",
                [
                    _col("material", "Material"),
                    _col("warehouse", "Warehouse"),
                    _col("uom", "UoM"),
                    _col("usable", "Usable", "qty"),
                    _col("reserved", "Reserved", "qty"),
                    _col("available", "Available", "qty"),
                    _col("quarantine", "Quarantine", "qty"),
                    _col("rejected", "Rejected", "qty"),
                    _col("damaged", "Damaged", "qty"),
                ],
                rows,
                note="Available = usable − open reservations. Quarantined and rejected stock is "
                "never available.",
            ),
            _table(
                "low_stock",
                "Low stock — materials with open shortages",
                [
                    _col("material", "Material"),
                    _col("critical", "Critical", "bool"),
                    _col("open_tickets", "Open tickets", "int"),
                    _col("quantity_short", "Quantity short", "qty"),
                    _col("uom", "UoM"),
                    _col("facilities", "Facilities"),
                ],
                low,
                note="Material master has no reorder levels yet, so 'low stock' means demand "
                "that current stock cannot cover (D56).",
            ),
            _table(
                "pending_receipts",
                "Pending receipts",
                [
                    _col("po", "PO", "link:/purchase-orders/{po_id}"),
                    _col("supplier", "Supplier"),
                    _col("material", "Material"),
                    _col("outstanding", "Outstanding", "qty"),
                    _col("uom", "UoM"),
                    _col("promised", "Promised", "date"),
                    _col("days_late", "Days late", "int"),
                ],
                pending,
            ),
            _table(
                "quarantine",
                "Quarantined deliveries awaiting inspection",
                [
                    _col("grn", "Receipt", "link:/receipts/{grn_id}"),
                    _col("supplier", "Supplier"),
                    _col("warehouse", "Warehouse"),
                    _col("delivered", "Delivered", "date"),
                    _col("waiting_days", "Waiting (days)", "int"),
                    _col("lines", "Lines"),
                ],
                insp,
            ),
        ],
    }


# ---------------------------------------------------------------- procurement
def procurement(db: Session) -> dict:
    today = _today()
    since = datetime.now(UTC) - timedelta(days=30)
    by_status = db.execute(
        select(ProcurementRequirement.status, func.count(ProcurementRequirement.id))
        .group_by(ProcurementRequirement.status)
        .order_by(ProcurementRequirement.status)
    ).all()
    counts = dict(by_status)
    open_reqs = sum(counts.get(s, 0) for s in ("COLLECTING", "FINALISED", "RFQ_IN_PROGRESS"))
    rfqs = db.scalar(select(func.count(Rfq.id)).where(Rfq.status == RfqStatus.SENT.value)) or 0
    quotes = (
        db.scalar(
            select(func.count(Quotation.id)).where(
                Quotation.status.in_(
                    [QuotationStatus.EXTRACTING.value, QuotationStatus.NEEDS_REVIEW.value]
                )
            )
        )
        or 0
    )
    approvals = (
        db.scalar(
            select(func.count(PurchaseProposal.id)).where(
                PurchaseProposal.status == ProposalStatus.PENDING_APPROVAL.value
            )
        )
        or 0
    )
    recent = db.scalars(
        select(PurchaseOrder)
        .where(PurchaseOrder.created_at >= since, PurchaseOrder.status != PoStatus.CANCELLED.value)
        .order_by(PurchaseOrder.id.desc())
    ).all()
    recent_value = sum((po.current.total for po in recent), ZERO)
    delayed = [r for r in _open_po_lines(db, today) if r["days_late"] > 0]
    delayed_pos = {r["po"] for r in delayed}
    return {
        "kpis": [
            _kpi("open_requirements", "Open requirements", open_reqs, href="/procurement"),
            _kpi("active_rfqs", "Active RFQs", rfqs, href="/rfqs"),
            _kpi(
                "quotations_pending",
                "Quotations pending review",
                quotes,
                tone="amber" if quotes else None,
                href="/quotations",
            ),
            _kpi(
                "approvals_pending",
                "Purchases awaiting approval",
                approvals,
                tone="amber" if approvals else None,
                href="/approvals",
            ),
            _kpi("confirmed_30d", "POs confirmed (30 days)", len(recent), href="/purchase-orders"),
            _kpi("confirmed_value_30d", "Value confirmed (30 days)", _m(recent_value), unit="INR"),
            _kpi(
                "delayed",
                "Delayed deliveries (POs)",
                len(delayed_pos),
                tone="red" if delayed_pos else None,
                href="/purchase-orders",
            ),
        ],
        "tables": [
            _table(
                "requirements",
                "Requirements by status",
                [_col("status", "Status", "status"), _col("count", "Count", "int")],
                [{"status": s, "count": n} for s, n in by_status],
            ),
            _table(
                "delayed",
                "Delayed deliveries",
                [
                    _col("po", "PO", "link:/purchase-orders/{po_id}"),
                    _col("supplier", "Supplier"),
                    _col("material", "Material"),
                    _col("outstanding", "Outstanding", "qty"),
                    _col("uom", "UoM"),
                    _col("promised", "Promised", "date"),
                    _col("days_late", "Days late", "int"),
                ],
                sorted(delayed, key=lambda r: -r["days_late"]),
            ),
            _table(
                "recent_pos",
                "Purchase orders confirmed in the last 30 days",
                [
                    _col("po", "PO", "link:/purchase-orders/{po_id}"),
                    _col("supplier", "Supplier"),
                    _col("total", "Total", "money"),
                    _col("status", "Status", "status"),
                    _col("created", "Created", "date"),
                ],
                [
                    {
                        "po": po.number,
                        "po_id": po.id,
                        "supplier": f"{po.supplier.code} {po.supplier.legal_name}",
                        "total": _m(po.current.total),
                        "status": po.status,
                        "created": po.created_at.date().isoformat(),
                    }
                    for po in recent
                ],
            ),
        ],
    }


# ---------------------------------------------------------------- suppliers
def suppliers(db: Session) -> dict:
    sups = db.scalars(select(Supplier).order_by(Supplier.code)).all()
    summ = performance.summaries(db, [s.id for s in sups])
    rows = []
    for s in sups:
        p = summ[s.id]
        rows.append(
            {
                "supplier_id": s.id,
                "supplier": f"{s.code} {s.legal_name}",
                "status": s.status,
                "grade": p["effective_grade"],
                "calculated_grade": p["calculated_grade"],
                "overridden": p["overridden"],
                "score": p["effective_score"],
                "delivery": p["delivery_score"],
                "quality": p["quality_score"],
                "price": p["price_score"],
                "responsiveness": p["responsiveness_score"],
                "avg_days_late": p["avg_days_late"],
                "pos_evaluated": p["pos_evaluated"],
                "lots_inspected": p["lots_inspected"],
            }
        )
    rows.sort(key=lambda r: (r["score"] is None, -(Decimal(r["score"] or 0))))
    ovs = db.execute(
        select(SupplierRatingOverride, Supplier, User)
        .join(Supplier, Supplier.id == SupplierRatingOverride.supplier_id)
        .join(User, User.id == SupplierRatingOverride.created_by_id)
        .order_by(SupplierRatingOverride.id.desc())
        .limit(50)
    ).all()
    grades = defaultdict(int)
    for r in rows:
        grades[r["grade"]] += 1
    return {
        "kpis": [
            _kpi("rated", "Suppliers rated", len(rows) - grades["NOT_RATED"], href="/suppliers"),
            _kpi("grade_ab", "Rated A or B", grades["A"] + grades["B"], tone="green"),
            _kpi(
                "grade_cd",
                "Rated C or D",
                grades["C"] + grades["D"],
                tone="red" if grades["C"] + grades["D"] else None,
            ),
            _kpi("not_rated", "Not rated yet (insufficient history)", grades["NOT_RATED"]),
            _kpi(
                "overrides",
                "Active rating overrides",
                sum(1 for r in rows if r["overridden"]),
                tone="amber" if any(r["overridden"] for r in rows) else None,
            ),
        ],
        "tables": [
            _table(
                "scorecard",
                "Supplier scorecard",
                [
                    _col("supplier", "Supplier", "link:/suppliers/{supplier_id}"),
                    _col("grade", "Rating", "grade"),
                    _col("calculated_grade", "Calculated", "grade"),
                    _col("score", "Score", "score"),
                    _col("delivery", "Delivery", "score"),
                    _col("quality", "Quality", "score"),
                    _col("price", "Price", "score"),
                    _col("responsiveness", "Responsiveness", "score"),
                    _col("avg_days_late", "Avg days late", "qty"),
                    _col("pos_evaluated", "POs evaluated", "int"),
                    _col("lots_inspected", "Lots inspected", "int"),
                    _col("status", "Status", "status"),
                ],
                rows,
                note="Scores 0–100 from verified receipts, inspections, quotations and RFQ "
                "responses (formula " + performance.FORMULA_VERSION + "). '—' = not enough "
                "history to score; that never counts against a supplier.",
            ),
            _table(
                "overrides",
                "Rating override history",
                [
                    _col("supplier", "Supplier", "link:/suppliers/{supplier_id}"),
                    _col("calculated_grade", "Calculated", "grade"),
                    _col("override_grade", "Override", "grade"),
                    _col("reason", "Reason"),
                    _col("valid_until", "Valid until", "date"),
                    _col("by", "By"),
                    _col("at", "When", "datetime"),
                ],
                [
                    {
                        "supplier_id": s.id,
                        "supplier": f"{s.code} {s.legal_name}",
                        "calculated_grade": o.calculated_grade,
                        "override_grade": o.override_grade or "cleared",
                        "reason": o.reason,
                        "valid_until": o.valid_until.isoformat() if o.valid_until else None,
                        "by": u.full_name,
                        "at": o.created_at.isoformat(),
                    }
                    for o, s, u in ovs
                ],
            ),
        ],
    }


# ---------------------------------------------------------------- finance
def finance(db: Session) -> dict:
    today = _today()
    since = today - timedelta(days=30)
    invs = db.scalars(select(SupplierInvoice).order_by(SupplierInvoice.id)).all()
    by_status: dict[str, dict] = {}
    for i in invs:
        b = by_status.setdefault(
            i.status,
            {"status": i.status, "count": 0, "stated": ZERO, "approved": ZERO, "paid": ZERO},
        )
        b["count"] += 1
        b["stated"] += i.stated_total
        b["approved"] += i.approved_amount
        b["paid"] += i.paid_amount
    open_invs = [
        i
        for i in invs
        if i.status in (InvoiceStatus.RECEIVED.value, InvoiceStatus.PARTIALLY_APPROVED.value)
    ]
    recs = inv_svc.reconcile_many(db, [i.po for i in open_invs])
    disc = []
    for i in open_invs:
        rec = recs[i.id]
        if rec["disputed_unresolved"] > 0 or rec["flags"]:
            reasons = sorted(
                {d["reason"] for ln in rec["lines"] for d in ln["disputes"]}
                | {f["code"] for f in rec["flags"]}
            )
            disc.append(
                {
                    "invoice": i.number,
                    "invoice_id": i.id,
                    "supplier": f"{i.supplier.code} {i.supplier.legal_name}",
                    "po": i.po.number,
                    "stated": _m(i.stated_total),
                    "payable": _m(rec["payable_total"]),
                    "disputed": _m(rec["disputed_unresolved"]),
                    "reasons": ", ".join(reasons),
                }
            )
    cns = db.scalars(
        select(CreditNote)
        .where(
            CreditNote.status.in_(
                [CreditNoteStatus.REQUESTED.value, CreditNoteStatus.RECEIVED.value]
            )
        )
        .order_by(CreditNote.id)
    ).all()
    unpaid = [
        i
        for i in invs
        if i.approved_amount > i.paid_amount and i.status != InvoiceStatus.REJECTED.value
    ]
    paid_30 = db.scalar(
        select(func.coalesce(func.sum(InvoicePayment.amount), 0)).where(
            InvoicePayment.paid_on >= since
        )
    )
    verified = [i for i in invs if i.status == InvoiceStatus.APPROVED.value]
    kpis = [
        _kpi(
            "pending",
            "Invoices pending approval",
            len(open_invs),
            tone="amber" if open_invs else None,
            href="/invoices",
        ),
        _kpi(
            "pending_value",
            "Value pending (as invoiced)",
            _m(sum((i.stated_total for i in open_invs), ZERO)),
            unit="INR",
        ),
        _kpi(
            "disputed",
            "Unresolved discrepancies",
            _m(sum((Decimal(d["disputed"]) for d in disc), ZERO)),
            unit="INR",
            tone="red" if disc else None,
            href="/invoices",
        ),
        _kpi(
            "credit_notes",
            "Credit notes pending",
            len(cns),
            tone="amber" if cns else None,
            href="/credit-notes",
        ),
        _kpi(
            "credit_value",
            "Credit notes pending value",
            _m(sum((c.amount_requested for c in cns), ZERO)),
            unit="INR",
        ),
        _kpi("verified", "Invoices fully approved (verified)", len(verified)),
        _kpi(
            "unpaid",
            "Approved, not yet paid",
            _m(sum((i.approved_amount - i.paid_amount for i in unpaid), ZERO)),
            unit="INR",
            href="/invoices",
        ),
    ]
    kpis.append(_kpi("paid_30d", "Paid (30 days)", _m(paid_30), unit="INR"))
    return {
        "kpis": kpis,
        "tables": [
            _table(
                "by_status",
                "Invoices by status",
                [
                    _col("status", "Status", "status"),
                    _col("count", "Count", "int"),
                    _col("stated", "Invoiced", "money"),
                    _col("approved", "Approved", "money"),
                    _col("paid", "Paid", "money"),
                ],
                [
                    {
                        **b,
                        "stated": _m(b["stated"]),
                        "approved": _m(b["approved"]),
                        "paid": _m(b["paid"]),
                    }
                    for b in by_status.values()
                ],
            ),
            _table(
                "discrepancies",
                "Open discrepancies",
                [
                    _col("invoice", "Invoice", "link:/invoices/{invoice_id}"),
                    _col("supplier", "Supplier"),
                    _col("po", "PO"),
                    _col("stated", "Invoiced", "money"),
                    _col("payable", "Payable", "money"),
                    _col("disputed", "Disputed (unresolved)", "money"),
                    _col("reasons", "Reasons"),
                ],
                disc,
            ),
            _table(
                "credit_notes",
                "Credit notes pending",
                [
                    _col("number", "Credit note"),
                    _col("supplier", "Supplier"),
                    _col("invoice", "Invoice", "link:/invoices/{invoice_id}"),
                    _col("amount", "Requested", "money"),
                    _col("received", "Received", "money"),
                    _col("status", "Status", "status"),
                ],
                [
                    {
                        "number": c.number,
                        "supplier": f"{c.supplier.code} {c.supplier.legal_name}",
                        "invoice": db.get(SupplierInvoice, c.invoice_id).number,
                        "invoice_id": c.invoice_id,
                        "amount": _m(c.amount_requested),
                        "received": _m(c.amount_received),
                        "status": c.status,
                    }
                    for c in cns
                ],
            ),
            _table(
                "unpaid",
                "Approved but unpaid",
                [
                    _col("invoice", "Invoice", "link:/invoices/{invoice_id}"),
                    _col("supplier", "Supplier"),
                    _col("invoice_date", "Invoice date", "date"),
                    _col("age_days", "Age (days)", "int"),
                    _col("approved", "Approved", "money"),
                    _col("paid", "Paid", "money"),
                    _col("outstanding", "Outstanding", "money"),
                    _col("payment_status", "Payment", "status"),
                ],
                [
                    {
                        "invoice": i.number,
                        "invoice_id": i.id,
                        "supplier": f"{i.supplier.code} {i.supplier.legal_name}",
                        "invoice_date": i.invoice_date.isoformat(),
                        "age_days": (today - i.invoice_date).days,
                        "approved": _m(i.approved_amount),
                        "paid": _m(i.paid_amount),
                        "outstanding": _m(i.approved_amount - i.paid_amount),
                        "payment_status": i.payment_status,
                    }
                    for i in sorted(unpaid, key=lambda i: i.invoice_date)
                ],
            ),
        ],
    }


BUILDERS = {
    "inventory": inventory,
    "procurement": procurement,
    "suppliers": suppliers,
    "finance": finance,
}


def build(db: Session, name: str) -> dict:
    title, _ = REPORTS[name]
    data = BUILDERS[name](db)
    return {
        "name": name,
        "title": title,
        "generated_at": datetime.now(UTC).isoformat(),
        **data,
    }


def xlsx(db: Session, name: str) -> tuple[str, bytes]:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    data = build(db, name)
    wb = Workbook()
    ws = wb.active
    ws.title = "Summary"
    ws.append([f"{data['title']} report"])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append(["Generated", data["generated_at"]])
    ws.append([])
    for k in data["kpis"]:
        ws.append([k["label"], k["value"], k["unit"] or ""])
    ws.column_dimensions["A"].width = 45
    numeric = {"qty", "money", "int", "score"}
    for t in data["tables"]:
        sh = wb.create_sheet(t["title"][:31].replace("/", "-"))
        sh.append([c["label"] for c in t["columns"]])
        for cell in sh[1]:
            cell.font = Font(bold=True)
        for r in t["rows"]:
            out = []
            for c in t["columns"]:
                v = r.get(c["key"])
                if c["type"] in numeric and v is not None:
                    v = float(Decimal(str(v)))
                elif isinstance(v, bool):
                    v = "Yes" if v else "No"
                out.append(v)
            sh.append(out)
        if t.get("note"):
            sh.append([])
            sh.append([t["note"]])
        for col in sh.columns:
            sh.column_dimensions[col[0].column_letter].width = 18
    buf = io.BytesIO()
    wb.save(buf)
    return f"{name}-report-{_today().isoformat()}.xlsx", buf.getvalue()
