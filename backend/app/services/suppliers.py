"""Supplier master (FR-06) with controlled updates and contact verification."""

import re
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from app.core.config import get_settings
from app.core.errors import Conflict, DomainError, Forbidden, NotFound
from app.models import (
    Channel,
    ContactVerification,
    Material,
    ResponseStatus,
    RfqRecipient,
    Supplier,
    SupplierContact,
    SupplierMaterial,
    SupplierStatus,
    User,
)
from app.services import audit
from app.services.ledger import to_qty

SUPPLIER_FIELDS = [
    "legal_name",
    "trade_name",
    "gstin",
    "pan",
    "address",
    "city",
    "state",
    "country",
    "payment_terms",
    "currency",
    "portal_url",
    "notes",
    "status",
    "status_reason",
]
CONTACT_FIELDS = [
    "name",
    "designation",
    "email",
    "phone",
    "whatsapp",
    "preferred_channel",
    "is_primary",
    "is_active",
    "verification_status",
]
IDENTITY_FIELDS = {"email", "phone", "whatsapp"}
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z0-9]{10}[0-9A-Z]Z[0-9A-Z]$")


def _now() -> datetime:
    return datetime.now(UTC)


def normalize_phone(raw: str | None) -> str | None:
    """'+91 98765-43210', '098765 43210', '9876543210' → '+919876543210'."""
    if raw is None or not raw.strip():
        return None
    s = raw.strip()
    digits = re.sub(r"\D", "", s)
    if s.startswith("+"):
        out = digits
    elif s.startswith("00"):
        out = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        out = get_settings().default_country_code + digits[1:]
    elif len(digits) == 10:
        out = get_settings().default_country_code + digits
    else:
        out = digits
    if not 8 <= len(out) <= 15:
        raise DomainError("invalid_phone", f"'{raw}' is not a valid phone number")
    return "+" + out


def normalize_email(raw: str | None) -> str | None:
    if raw is None or not raw.strip():
        return None
    e = raw.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", e):
        raise DomainError("invalid_email", f"'{raw}' is not a valid email address")
    return e


def get(db: Session, supplier_id: int) -> Supplier:
    s = db.get(Supplier, supplier_id)
    if s is None:
        raise NotFound("supplier_not_found", "Supplier not found")
    return s


def _clean(data: dict) -> dict:
    out = {k: (v.strip() if isinstance(v, str) else v) for k, v in data.items()}
    for k, v in list(out.items()):
        if v == "":
            out[k] = None
    if out.get("gstin"):
        out["gstin"] = out["gstin"].upper()
        if not GSTIN_RE.match(out["gstin"]):
            raise DomainError("invalid_gstin", "GSTIN format is invalid")
    if out.get("pan"):
        out["pan"] = out["pan"].upper()
    if out.get("currency"):
        out["currency"] = out["currency"].upper()
    return out


def create(db: Session, *, actor: User, code: str | None = None, **data) -> Supplier:
    data = _clean(data)
    if not data.get("legal_name"):
        raise DomainError("legal_name_required", "Legal name is required")
    if data.get("gstin") and db.scalar(select(Supplier.id).where(Supplier.gstin == data["gstin"])):
        raise Conflict("duplicate_gstin", "A supplier with this GSTIN already exists")
    dup = db.scalar(
        select(Supplier.code).where(func.lower(Supplier.legal_name) == data["legal_name"].lower())
    )
    if dup:
        raise Conflict("duplicate_supplier", f"Supplier {dup} already has this legal name")
    s = Supplier(created_by_id=actor.id, status=SupplierStatus.ACTIVE.value, **data)
    if code and code.strip():
        s.code = code.strip().upper()
    db.add(s)
    db.flush()
    db.refresh(s)
    audit.record(
        db,
        actor=actor,
        action="supplier.create",
        entity_type="supplier",
        entity_id=s.id,
        after={"code": s.code, **audit.snapshot(s, SUPPLIER_FIELDS)},
    )
    db.commit()
    return s


def update(db: Session, *, actor: User, supplier_id: int, version: int, reason: str, **changes):
    """Controlled update: optimistic version check + mandatory reason + before/after audit."""
    if not reason or not reason.strip():
        raise DomainError("reason_required", "A reason is required to change the supplier master")
    s = db.execute(
        select(Supplier).where(Supplier.id == supplier_id).with_for_update(of=Supplier)
    ).scalar_one_or_none()
    if s is None:
        raise NotFound("supplier_not_found", "Supplier not found")
    if s.version != version:
        raise Conflict(
            "stale_version",
            f"Supplier was changed by someone else (now version {s.version}); reload and retry",
        )
    changes = _clean({k: v for k, v in changes.items() if v is not None})
    if "status" in changes:
        changes["status"] = SupplierStatus(changes["status"]).value
        if changes["status"] == SupplierStatus.BLOCKED.value and not changes.get("status_reason"):
            changes["status_reason"] = reason.strip()
    if changes.get("gstin") and changes["gstin"] != s.gstin:
        if db.scalar(select(Supplier.id).where(Supplier.gstin == changes["gstin"])):
            raise Conflict("duplicate_gstin", "A supplier with this GSTIN already exists")
    before = audit.snapshot(s, SUPPLIER_FIELDS)
    for k, v in changes.items():
        setattr(s, k, v)
    after = audit.snapshot(s, SUPPLIER_FIELDS)
    if before == after:
        raise DomainError("no_changes", "Nothing to change")
    s.version += 1
    audit.record(
        db,
        actor=actor,
        action="supplier.update",
        entity_type="supplier",
        entity_id=s.id,
        before={k: v for k, v in before.items() if before[k] != after[k]},
        after={k: v for k, v in after.items() if before[k] != after[k]},
        reason=reason.strip(),
    )
    db.commit()
    return s


# ---------------------------------------------------------------- contacts
def _contact(db: Session, supplier_id: int, contact_id: int, lock: bool = False) -> SupplierContact:
    stmt = select(SupplierContact).where(
        SupplierContact.id == contact_id, SupplierContact.supplier_id == supplier_id
    )
    if lock:
        stmt = stmt.with_for_update(of=SupplierContact)
    c = db.execute(stmt).scalar_one_or_none()
    if c is None:
        raise NotFound("contact_not_found", "Contact not found for this supplier")
    return c


def _normalise_contact(data: dict) -> dict:
    data = dict(data)
    if "email" in data:
        data["email"] = normalize_email(data["email"])
    for k in ("phone", "whatsapp"):
        if k in data:
            data[k] = normalize_phone(data[k])
    if data.get("preferred_channel"):
        data["preferred_channel"] = Channel(data["preferred_channel"]).value
    return data


def _check_channel(c: SupplierContact) -> None:
    need = {
        Channel.EMAIL.value: c.email,
        Channel.WHATSAPP.value: c.whatsapp,
        Channel.PHONE.value: c.phone,
        Channel.PORTAL.value: True,
    }[c.preferred_channel]
    if not need:
        raise DomainError(
            "channel_details_missing",
            f"Preferred channel {c.preferred_channel} needs the matching contact detail",
        )


def _clear_primary(db: Session, supplier_id: int, keep_id: int | None) -> None:
    for other in db.scalars(
        select(SupplierContact).where(
            SupplierContact.supplier_id == supplier_id, SupplierContact.is_primary
        )
    ):
        if other.id != keep_id:
            other.is_primary = False


def add_contact(db: Session, *, actor: User, supplier_id: int, **data) -> SupplierContact:
    get(db, supplier_id)
    data = _normalise_contact(data)
    if not (data.get("name") or "").strip():
        raise DomainError("name_required", "Contact name is required")
    c = SupplierContact(
        supplier_id=supplier_id,
        verification_status=ContactVerification.UNVERIFIED.value,
        details_changed_by_id=actor.id,
        **data,
    )
    _check_channel(c)
    db.add(c)
    db.flush()
    if c.is_primary:
        _clear_primary(db, supplier_id, c.id)
    audit.record(
        db,
        actor=actor,
        action="supplier.contact_add",
        entity_type="supplier",
        entity_id=supplier_id,
        after={"contact_id": c.id, **audit.snapshot(c, CONTACT_FIELDS)},
    )
    db.commit()
    return c


def update_contact(
    db: Session, *, actor: User, supplier_id: int, contact_id: int, reason: str | None, **changes
) -> SupplierContact:
    c = _contact(db, supplier_id, contact_id, lock=True)
    changes = _normalise_contact({k: v for k, v in changes.items() if v is not None})
    before = audit.snapshot(c, CONTACT_FIELDS)
    identity_changed = any(k in IDENTITY_FIELDS and changes[k] != getattr(c, k) for k in changes)
    for k, v in changes.items():
        setattr(c, k, v)
    if identity_changed:
        if not reason or not reason.strip():
            raise DomainError("reason_required", "Changing contact details requires a reason")
        # A changed email/number must be re-verified before messages from it are trusted.
        c.verification_status = ContactVerification.UNVERIFIED.value
        c.verified_by_id = None
        c.verified_at = None
        c.verification_method = None
        c.details_changed_by_id = actor.id
    _check_channel(c)
    if c.is_primary:
        _clear_primary(db, supplier_id, c.id)
    after = audit.snapshot(c, CONTACT_FIELDS)
    audit.record(
        db,
        actor=actor,
        action="supplier.contact_update",
        entity_type="supplier",
        entity_id=supplier_id,
        before={"contact_id": c.id, **{k: v for k, v in before.items() if before[k] != after[k]}},
        after={"contact_id": c.id, **{k: v for k, v in after.items() if before[k] != after[k]}},
        reason=reason,
    )
    db.commit()
    return c


def verify_contact(
    db: Session,
    *,
    actor: User,
    supplier_id: int,
    contact_id: int,
    method: str | None,
    approve: bool = True,
) -> SupplierContact:
    """Human verification of a contact (e.g. call-back on a known number, signed letterhead).
    Four-eyes: whoever entered/changed the contact details cannot verify them."""
    if not method or not method.strip():
        raise DomainError("method_required", "Describe how the contact was verified")
    c = _contact(db, supplier_id, contact_id, lock=True)
    if c.details_changed_by_id == actor.id:
        raise Forbidden(
            "four_eyes",
            "The person who entered or changed these contact details cannot verify them",
        )
    before = c.verification_status
    c.verification_status = (
        ContactVerification.VERIFIED.value if approve else ContactVerification.REJECTED.value
    )
    c.verification_method = method.strip()
    c.verified_by_id = actor.id
    c.verified_at = _now()
    audit.record(
        db,
        actor=actor,
        action="supplier.contact_verify" if approve else "supplier.contact_reject",
        entity_type="supplier",
        entity_id=supplier_id,
        before={"contact_id": c.id, "verification_status": before},
        after={"contact_id": c.id, "verification_status": c.verification_status},
        reason=method.strip(),
    )
    db.commit()
    return c


# ---------------------------------------------------------------- supplied materials
def add_material(
    db: Session,
    *,
    actor: User,
    supplier_id: int,
    material_id: int,
    supplier_part_no: str | None = None,
    lead_time_days: int | None = None,
    min_order_qty: Decimal | None = None,
    notes: str | None = None,
) -> SupplierMaterial:
    get(db, supplier_id)
    if db.get(Material, material_id) is None:
        raise NotFound("material_not_found", "Material not found")
    if db.scalar(
        select(SupplierMaterial.id).where(
            SupplierMaterial.supplier_id == supplier_id, SupplierMaterial.material_id == material_id
        )
    ):
        raise Conflict("already_mapped", "This material is already mapped to the supplier")
    sm = SupplierMaterial(
        supplier_id=supplier_id,
        material_id=material_id,
        supplier_part_no=supplier_part_no,
        lead_time_days=lead_time_days,
        min_order_qty=to_qty(min_order_qty) if min_order_qty is not None else None,
        notes=notes,
    )
    db.add(sm)
    db.flush()
    audit.record(
        db,
        actor=actor,
        action="supplier.material_add",
        entity_type="supplier",
        entity_id=supplier_id,
        after={
            "material_id": material_id,
            "supplier_part_no": supplier_part_no,
            "lead_time_days": lead_time_days,
            "min_order_qty": sm.min_order_qty,
        },
    )
    db.commit()
    return sm


def remove_material(db: Session, *, actor: User, supplier_id: int, mapping_id: int, reason: str):
    sm = db.get(SupplierMaterial, mapping_id)
    if sm is None or sm.supplier_id != supplier_id:
        raise NotFound("mapping_not_found", "Material mapping not found")
    audit.record(
        db,
        actor=actor,
        action="supplier.material_remove",
        entity_type="supplier",
        entity_id=supplier_id,
        before={"material_id": sm.material_id, "supplier_part_no": sm.supplier_part_no},
        reason=reason,
    )
    db.delete(sm)
    db.commit()


# ---------------------------------------------------------------- RFQ shortlist
def suggest_for_material(db: Session, material_id: int) -> list[dict]:
    """Shortlist active suppliers for a material (FR-06): suppliers mapped to the material come
    first, ranked by material-specific RFQ history; suppliers without history stay eligible and
    are labelled as new rather than excluded."""
    mapped = {
        sm.supplier_id: sm
        for sm in db.scalars(
            select(SupplierMaterial).where(SupplierMaterial.material_id == material_id)
        )
    }
    from app.models import Rfq

    history = {
        sid: (invited, responded)
        for sid, invited, responded in db.execute(
            select(
                RfqRecipient.supplier_id,
                func.count(RfqRecipient.id),
                func.count(RfqRecipient.id).filter(
                    RfqRecipient.response_status == ResponseStatus.RESPONDED.value
                ),
            )
            .join(Rfq, Rfq.id == RfqRecipient.rfq_id)
            .where(Rfq.material_id == material_id)
            .group_by(RfqRecipient.supplier_id)
        ).all()
    }
    suppliers = db.scalars(
        select(Supplier)
        .options(selectinload(Supplier.contacts))
        .where(Supplier.status == SupplierStatus.ACTIVE.value)
        .where(or_(Supplier.id.in_(list(mapped) or [-1]), Supplier.id.in_(list(history) or [-1])))
    ).all()
    out = []
    for s in suppliers:
        invited, responded = history.get(s.id, (0, 0))
        sm = mapped.get(s.id)
        contacts = [c for c in s.contacts if c.is_active]
        best = next((c for c in contacts if c.is_primary), contacts[0] if contacts else None)
        out.append(
            {
                "supplier_id": s.id,
                "code": s.code,
                "name": s.legal_name,
                "mapped": sm is not None,
                "lead_time_days": sm.lead_time_days if sm else None,
                "min_order_qty": sm.min_order_qty if sm else None,
                "rfqs_invited": invited,
                "rfqs_responded": responded,
                "is_new": invited == 0,
                "default_contact_id": best.id if best else None,
                "default_channel": best.preferred_channel if best else None,
                "contact_verified": bool(
                    best and best.verification_status == ContactVerification.VERIFIED.value
                ),
            }
        )
    out.sort(key=lambda r: (not r["mapped"], -r["rfqs_responded"], r["name"]))
    return out
