"""Idempotent seed: permissions, roles, default role mapping, bootstrap admin.

    python -m scripts.seed            # reference data + admin
    python -m scripts.seed --demo     # + 2 facilities, 3 warehouses, demo users & materials

Existing role→permission mappings are NOT overwritten (an admin may have changed them); only newly
created roles receive the defaults. SYSTEM_ADMIN always holds every permission.
"""

import argparse

from sqlalchemy import select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.rbac import DEFAULT_ROLE_PERMISSIONS, PERMISSION_DESCRIPTIONS, ROLE_NAMES, P, R
from app.models import Facility, Permission, Role, User
from app.services import materials as material_svc
from app.services import org as org_svc
from app.services import users as user_svc


def seed_reference(db) -> None:
    perms = {p.code: p for p in db.scalars(select(Permission))}
    introduced: set[str] = set()
    for code in P:
        if code.value not in perms:
            introduced.add(code.value)
            perms[code.value] = Permission(
                code=code.value, description=PERMISSION_DESCRIPTIONS[code]
            )
            db.add(perms[code.value])
        else:
            perms[code.value].description = PERMISSION_DESCRIPTIONS[code]
    db.flush()

    roles = {r.code: r for r in db.scalars(select(Role))}
    for role in R:
        if role.value not in roles:
            r = Role(
                code=role.value,
                name=ROLE_NAMES[role],
                permissions=[perms[p.value] for p in DEFAULT_ROLE_PERMISSIONS[role]],
            )
            db.add(r)
            roles[role.value] = r
        else:
            # A permission introduced by a newer release goes to the roles whose defaults include
            # it; mappings of permissions that already existed are left as the admin set them.
            existing = roles[role.value]
            for p in DEFAULT_ROLE_PERMISSIONS[role]:
                if p.value in introduced and perms[p.value] not in existing.permissions:
                    existing.permissions.append(perms[p.value])
    roles[R.SYSTEM_ADMIN.value].permissions = list(perms.values())
    db.commit()


def seed_admin(db) -> User:
    s = get_settings()
    admin = user_svc.get_by_email(db, s.bootstrap_admin_email)
    if admin is None:
        admin = user_svc.create(
            db,
            actor=None,
            email=s.bootstrap_admin_email,
            full_name="System Administrator",
            password=s.bootstrap_admin_password,
            role_codes=[R.SYSTEM_ADMIN.value],
        )
        print(f"Created admin {s.bootstrap_admin_email} — change the password after first login.")
    return admin


DEMO_USERS = [
    ("production@apex.local", "Priya Production", R.PRODUCTION_EMPLOYEE),
    ("warehouse@apex.local", "Wasim Warehouse", R.WAREHOUSE_OPERATOR),
    ("quality@apex.local", "Qadir Quality", R.QUALITY_INSPECTOR),
    ("buyer@apex.local", "Bina Buyer", R.PROCUREMENT_EMPLOYEE),
    ("procmanager@apex.local", "Manoj Manager", R.PROCUREMENT_MANAGER),
    ("finance@apex.local", "Farah Finance", R.FINANCE_EMPLOYEE),
    ("director@apex.local", "Dev Director", R.SENIOR_MANAGEMENT),
]

DEMO_MATERIALS = [
    (
        "RM-SS304-SHT-2MM",
        "SS304 Sheet 2mm",
        "Raw Material - Steel",
        "KG",
        {"grade": "SS304", "thickness_mm": "2"},
    ),
    (
        "RM-AL6061-ROD-25",
        "Aluminium 6061 Rod 25mm",
        "Raw Material - Aluminium",
        "KG",
        {"grade": "6061-T6", "diameter_mm": "25"},
    ),
    (
        "CP-BRG-6204",
        "Ball Bearing 6204-2RS",
        "Bought-out Component",
        "NOS",
        {"bore_mm": "20", "seal": "2RS"},
    ),
    ("CP-BOLT-M10x40", "Hex Bolt M10x40 Gr 8.8", "Fasteners", "NOS", {"grade": "8.8"}),
    ("CN-CUTOIL-20L", "Cutting Oil (20L can)", "Consumables", "LTR", {}),
]


def seed_demo(db, admin: User) -> None:
    if db.execute(select(Facility)).first() is None:
        f1 = org_svc.create_facility(
            db, actor=admin, code="PLANT1", name="Plant 1 — Pune", address=None
        )
        f2 = org_svc.create_facility(
            db, actor=admin, code="PLANT2", name="Plant 2 — Chakan", address=None
        )
        org_svc.create_warehouse(
            db, actor=admin, code="P1-RM", name="Plant 1 Raw Material Store", facility_id=f1.id
        )
        org_svc.create_warehouse(
            db, actor=admin, code="P1-CS", name="Plant 1 Consumables Store", facility_id=f1.id
        )
        org_svc.create_warehouse(
            db, actor=admin, code="P2-RM", name="Plant 2 Raw Material Store", facility_id=f2.id
        )
    for email, name, role in DEMO_USERS:
        if user_svc.get_by_email(db, email) is None:
            user_svc.create(
                db,
                actor=admin,
                email=email,
                full_name=name,
                password="Demo!Pass123",
                role_codes=[role.value],
            )
    for code, name, cat, uom, spec in DEMO_MATERIALS:
        if material_svc.get_by_code(db, code) is None:
            material_svc.create(
                db,
                actor=admin,
                code=code,
                name=name,
                category=cat,
                uom=uom,
                specifications=spec,
                generate_barcode=True,
            )
    seed_demo_suppliers(db, admin)
    print("Demo data ready (demo users' password: Demo!Pass123).")


DEMO_SUPPLIERS = [
    # name, contact, email, whatsapp, channel, materials
    (
        "Shree Steel Traders Pvt Ltd",
        "Ravi Kulkarni",
        "sales@shreesteel.example",
        "+919800000001",
        "EMAIL",
        ["RM-SS304-SHT-2MM", "RM-AL6061-ROD-25"],
    ),
    (
        "Deccan Bearings & Fasteners",
        "Anita Rao",
        "orders@deccanbf.example",
        "+919800000002",
        "WHATSAPP",
        ["CP-BRG-6204", "CP-BOLT-M10x40"],
    ),
    (
        "Pune Industrial Supplies",
        "Sameer Joshi",
        "quotes@puneind.example",
        "+919800000003",
        "EMAIL",
        ["CN-CUTOIL-20L", "CP-BOLT-M10x40", "RM-SS304-SHT-2MM"],
    ),
]


def seed_demo_suppliers(db, admin: User) -> None:
    from datetime import UTC, datetime

    from app.models import ContactVerification, Supplier
    from app.services import suppliers as supplier_svc

    for name, person, email, wa, channel, codes in DEMO_SUPPLIERS:
        if db.scalar(select(Supplier.id).where(Supplier.legal_name == name)):
            continue
        sup = supplier_svc.create(
            db,
            actor=admin,
            legal_name=name,
            payment_terms="30 days",
            city="Pune",
            state="Maharashtra",
        )
        c = supplier_svc.add_contact(
            db,
            actor=admin,
            supplier_id=sup.id,
            name=person,
            email=email,
            whatsapp=wa,
            phone=wa,
            preferred_channel=channel,
            is_primary=True,
        )
        # Demo shortcut: real contacts are verified in the UI by a second person.
        c.verification_status = ContactVerification.VERIFIED.value
        c.verification_method = "Demo seed"
        c.verified_at = datetime.now(UTC)
        db.commit()
        for code in codes:
            m = material_svc.get_by_code(db, code)
            if m:
                supplier_svc.add_material(
                    db, actor=admin, supplier_id=sup.id, material_id=m.id, lead_time_days=7
                )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    args = ap.parse_args()
    with SessionLocal() as db:
        seed_reference(db)
        admin = seed_admin(db)
        if args.demo:
            seed_demo(db, admin)
    print("Seed complete.")


if __name__ == "__main__":
    main()
