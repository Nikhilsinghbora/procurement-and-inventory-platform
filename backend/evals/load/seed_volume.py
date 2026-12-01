"""Build realistic data volume on the load-test database through the real API (in-process).

Run after `alembic upgrade head` and `python -m scripts.seed --demo`, with evals/load/env.sh
sourced so it can only ever touch the disposable `apex_load` database:

    . evals/load/env.sh && .venv/bin/python -m evals.load.seed_volume [--scale 1.0]

Everything goes through the HTTP layer (FastAPI TestClient), so business rules, audit rows,
ledger entries and performance refreshes are created exactly as in production.
"""

import argparse
import json
import os
import random
import sys
import time
from datetime import date, timedelta
from decimal import Decimal

if "apex_load" not in os.environ.get("DATABASE_URL", "") and not os.environ.get(
    "LOAD_ALLOW_ANY_DB"
):
    sys.exit("Refusing to run: DATABASE_URL must point at apex_load (source evals/load/env.sh).")

from fastapi.testclient import TestClient  # noqa: E402

from app.core.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.services import users as user_svc  # noqa: E402

DEMO_PW = "Demo!Pass123"
TODAY = date.today()
LATER = str(TODAY + timedelta(days=30))
rng = random.Random(20261130)

CATEGORIES = [
    ("RM", "Raw Material - Steel", "KG", (60, 400)),
    ("RA", "Raw Material - Aluminium", "KG", (180, 650)),
    ("CP", "Bought-out Component", "NOS", (15, 900)),
    ("FS", "Fasteners", "NOS", (2, 40)),
    ("CN", "Consumables", "LTR", (90, 600)),
]


class Client:
    def __init__(self):
        self.c = TestClient(app)
        self.headers: dict[str, dict] = {}
        self.calls = 0

    def login(self, who: str, email: str, pw: str = DEMO_PW):
        r = self.c.post("/api/v1/auth/login", data={"username": email, "password": pw})
        r.raise_for_status()
        self.headers[who] = {"Authorization": f"Bearer {r.json()['access_token']}"}

    def req(self, method, url, who, expect=(200, 201), **kw):
        self.calls += 1
        r = self.c.request(method, f"/api/v1{url}", headers=self.headers[who], **kw)
        if r.status_code not in expect:
            raise RuntimeError(f"{method} {url} as {who} -> {r.status_code}: {r.text[:400]}")
        return r.json() if r.content else None

    def get(self, url, who="admin", **kw):
        return self.req("GET", url, who, **kw)

    def post(self, url, body=None, who="admin", **kw):
        return self.req("POST", url, who, json=body if body is not None else {}, **kw)


def ensure_user(email, name, role):
    db = SessionLocal()
    try:
        if user_svc.get_by_email(db, email) is None:
            user_svc.create(
                db, actor=None, email=email, full_name=name, password=DEMO_PW, role_codes=[role]
            )
    finally:
        db.close()


def _items(x):
    return x["items"] if isinstance(x, dict) else x


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=float, default=1.0, help="multiplier for all volumes")
    args = ap.parse_args()
    k = args.scale
    n_materials, n_suppliers = max(10, int(200 * k)), max(6, int(40 * k))
    n_requisitions, n_chains = int(320 * k), int(90 * k)

    t0 = time.time()
    ensure_user("finance2@apex.local", "Fiona Finance", "FINANCE_EMPLOYEE")
    api = Client()
    api.login(
        "admin", "admin@apex.local", os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "ChangeMe!12345")
    )
    for who, email in [
        ("prod", "production@apex.local"),
        ("wh", "warehouse@apex.local"),
        ("qc", "quality@apex.local"),
        ("buyer", "buyer@apex.local"),
        ("mgr", "procmanager@apex.local"),
        ("fin", "finance@apex.local"),
        ("fin2", "finance2@apex.local"),
    ]:
        api.login(who, email)

    whs = _items(api.get("/warehouses"))
    stores = [w for w in whs if w["code"].endswith("-RM") or w["code"].endswith("-CS")]
    facs = {f["id"]: f["code"] for f in _items(api.get("/facilities"))}
    by_fac: dict[str, list] = {}  # facility code -> its stores
    fac_of: dict[int, str] = {}  # warehouse id -> facility code
    for w in stores:
        code = facs[w["facility_id"]]
        by_fac.setdefault(code, []).append(w)
        fac_of[w["id"]] = code

    # ---------------------------------------------------------------- materials
    materials = []
    for i in range(n_materials):
        prefix, cat, uom, price_rng = CATEGORIES[i % len(CATEGORIES)]
        m = api.post(
            "/materials",
            {
                "code": f"LT-{prefix}-{i:04d}",
                "name": f"{cat.split(' - ')[-1]} item {i:04d}",
                "category": cat,
                "uom": uom,
                "generate_barcode": True,
                "is_critical": i % 17 == 0,
                "specifications": {"grade": f"G{i % 7}"},
            },
        )
        m["_price"] = rng.uniform(*price_rng)
        materials.append(m)
    print(f"materials: {len(materials)}  ({time.time() - t0:.0f}s)")

    # ---------------------------------------------------------------- suppliers
    suppliers = []
    for i in range(n_suppliers):
        s = api.post(
            "/suppliers",
            {"legal_name": f"Load Supplier {i:03d} Pvt Ltd", "payment_terms": "30 days"},
            who="buyer",
        )
        c = api.post(
            f"/suppliers/{s['id']}/contacts",
            {
                "name": f"Contact {i}",
                "email": f"sales{i}@loadsup{i}.example",
                "whatsapp": f"+9198{i:08d}",
                "preferred_channel": "EMAIL",
                "is_primary": True,
            },
            who="buyer",
        )
        api.post(
            f"/suppliers/{s['id']}/contacts/{c['id']}/verify",
            {"method": "Called back on letterhead number"},
            who="mgr",
        )
        s["_materials"] = set()
        suppliers.append(s)
    # every material gets 3–5 mapped suppliers
    sup_for: dict[int, list] = {}
    for m in materials:
        chosen = rng.sample(suppliers, rng.randint(3, 5))
        sup_for[m["id"]] = chosen
        for s in chosen:
            api.post(
                f"/suppliers/{s['id']}/materials",
                {"material_id": m["id"], "lead_time_days": rng.randint(3, 21)},
                who="buyer",
            )
    print(f"suppliers: {len(suppliers)}  ({time.time() - t0:.0f}s)")

    # ---------------------------------------------------------------- opening stock + movements
    stocked = materials[: int(len(materials) * 0.7)]
    for m in stocked:
        for w in rng.sample(stores, 2):
            api.post(
                "/opening-stock/count",
                {
                    "material_id": m["id"],
                    "warehouse_id": w["id"],
                    "batch_no": "",
                    "counted_quantity": str(rng.randint(50, 2000)),
                },
            )
    movements = 0
    for m in stocked * 2:  # two rounds of transfers + damages per stocked balance
        rows = api.get(
            "/inventory/balances",
            params={"material_id": m["id"], "stock_status": "USABLE"},
        )["items"]
        for b in rows:
            wid = b["warehouse"]["id"]
            other = [w for w in by_fac[fac_of[wid]] if w["id"] != wid]
            if not other:
                continue
            qty = max(1, int(Decimal(b["quantity"]) * Decimal("0.05")))
            api.post(
                "/inventory/transfers",
                {
                    "material_id": m["id"],
                    "from_warehouse_id": wid,
                    "to_warehouse_id": other[0]["id"],
                    "quantity": str(qty),
                    "reason": "Rebalancing",
                },
                who="wh",
                expect=(200, 201),
            )
            api.post(
                "/inventory/damages",
                {
                    "material_id": m["id"],
                    "warehouse_id": wid,
                    "quantity": "1",
                    "reason": "Handling damage",
                },
                who="wh",
                expect=(200, 201),
            )
            movements += 2
    print(f"opening stock + {movements} movements  ({time.time() - t0:.0f}s)")

    # ---------------------------------------------------------------- requisitions
    issued = 0
    for i in range(n_requisitions):
        m = rng.choice(materials)
        w = rng.choice(stores)
        r = api.post(
            "/requisitions",
            {
                "warehouse_id": w["id"],
                "material_id": m["id"],
                "quantity": str(rng.randint(5, 400)),
                "required_by": str(TODAY + timedelta(days=rng.randint(2, 40))),
                "priority": rng.choices(["LOW", "NORMAL", "HIGH", "URGENT"], [10, 70, 12, 8])[0],
            },
            who="prod",
        )
        if r.get("can_issue_now") and i % 3 == 0:
            api.post(
                f"/requisitions/{r['id']}/issue",
                {"quantity": r["quantity_reserved"]},
                who="wh",
                expect=(200, 201, 400, 409),
            )
            issued += 1
    print(f"requisitions: {n_requisitions} ({issued} issued)  ({time.time() - t0:.0f}s)")

    # ------------------------------------------ RFQ → quotes → PO → GRN → QC → invoice
    reqs = api.get("/requirements", params={"limit": 500}, who="buyer")["items"]
    open_reqs = [r for r in reqs if r["status"] in ("COLLECTING", "OPEN", "FINALISED")]
    rng.shuffle(open_reqs)
    stats = dict(rfqs=0, quotes=0, pos=0, receipts=0, inspections=0, invoices=0, paid=0, errors=0)
    errors: list[str] = []
    for r in open_reqs[:n_chains]:
        try:
            rid = r["id"]
            if r["status"] != "FINALISED":
                api.post(f"/requirements/{rid}/finalise", who="buyer")
            r = api.get(f"/requirements/{rid}", who="buyer")
            mid = r["material"]["id"]
            fac_code = r["lines"][0]["facility_code"]
            qty = Decimal(str(r["procurement_quantity"]))
            if qty <= 0:
                continue
            m = next((x for x in materials if x["id"] == mid), None)
            base = m["_price"] if m else 300.0
            sups = sup_for.get(mid) or rng.sample(suppliers, 3)
            rfq = api.post(
                "/rfqs",
                {"requirement_id": rid, "recipients": [{"supplier_id": s["id"]} for s in sups[:3]]},
                who="buyer",
            )
            api.post(f"/rfqs/{rfq['id']}/send", who="buyer")
            stats["rfqs"] += 1
            quotes = []
            for s in sups[:3]:
                price = round(base * rng.uniform(0.85, 1.2), 2)
                q = api.post(
                    "/quotations",
                    {
                        "rfq_id": rfq["id"],
                        "supplier_id": s["id"],
                        "valid_until": LATER,
                        "payment_terms": "30 days",
                        "quality_compliance": "MTC",
                        "items": [
                            {
                                "material_id": mid,
                                "description": "as per RFQ",
                                "uom": m["uom"] if m else "KG",
                                "quantity_offered": str(qty),
                                "unit_price": str(price),
                                "tax_percent": "18",
                                "delivery_days": rng.randint(3, 20),
                                "complies_with_spec": True,
                            }
                        ],
                    },
                    who="buyer",
                )
                api.post(
                    f"/quotations/{q['id']}/validate", {"acknowledge_warnings": True}, who="buyer"
                )
                quotes.append((price, q))
                stats["quotes"] += 1
            api.get(f"/requirements/{rid}/comparison", who="buyer")
            api.get(f"/requirements/{rid}/recommendations", who="buyer")
            price, best = min(quotes, key=lambda x: x[0])
            if float(qty) * price * 1.18 > 480000:  # stay inside the level-1 approval band
                qty = Decimal(int(480000 / (price * 1.18))) or Decimal(1)
            p = api.post(
                "/proposals",
                {
                    "requirement_id": rid,
                    "lines": [{"quotation_item_id": best["items"][0]["id"], "quantity": str(qty)}],
                    "shortfall_reason": "Value capped for approval band",
                },
                who="buyer",
            )
            p = api.post(f"/proposals/{p['id']}/decision", {"approve": True}, who="mgr")
            po_id = p["purchase_orders"][0]["id"]
            api.post(f"/purchase-orders/{po_id}/send", who="buyer")
            stats["pos"] += 1
            if rng.random() > 0.75:  # leave some POs open / not yet delivered
                continue
            wh_id = by_fac[fac_code][0]["id"]
            part = qty if rng.random() > 0.3 else (qty * Decimal("0.6")).quantize(Decimal("1"))
            grn = api.post(
                "/receipts",
                {
                    "po_id": po_id,
                    "warehouse_id": wh_id,
                    "delivery_date": str(TODAY),
                    "lines": [{"po_line_no": 1, "quantity": str(part), "batch_no": f"B{po_id}"}],
                    "supplier_delivery_ref": f"DC-{po_id}",
                },
                who="wh",
            )
            stats["receipts"] += 1
            rej = (
                Decimal(0)
                if rng.random() > 0.2
                else (part * Decimal("0.05")).quantize(Decimal("1"))
            )
            payload = {
                "lines": [
                    {
                        "line_id": grn["lines"][0]["id"],
                        "quantity_accepted": str(part - rej),
                        "quantity_rejected": str(rej),
                        "rejection_reason": "Surface defects" if rej else None,
                    }
                ],
                "notes": "visual check",
                "checks": {},
            }
            api.req(
                "POST",
                f"/receipts/{grn['id']}/inspection",
                "qc",
                data={"payload": json.dumps(payload)},
            )
            stats["inspections"] += 1
            if rng.random() > 0.8:
                continue
            accepted = part - rej
            total = (accepted * Decimal(str(price)) * Decimal("1.18")).quantize(Decimal("0.01"))
            inv = api.req(
                "POST",
                "/invoices",
                "fin",
                data={
                    "payload": json.dumps(
                        {
                            "po_id": po_id,
                            "supplier_invoice_no": f"INV-{po_id}",
                            "invoice_date": str(TODAY),
                            "lines": [
                                {
                                    "po_line_no": 1,
                                    "quantity": str(accepted),
                                    "unit_price": str(price),
                                    "tax_percent": "18",
                                }
                            ],
                            "stated_total": str(total),
                        }
                    )
                },
            )
            stats["invoices"] += 1
            if rng.random() < 0.6:
                inv = api.post(
                    f"/invoices/{inv['id']}/approve", {}, who="fin2", expect=(200, 400, 409)
                )
                if inv and inv.get("approved_amount") and Decimal(str(inv["approved_amount"])) > 0:
                    api.post(
                        f"/invoices/{inv['id']}/payments",
                        {
                            "amount": str(inv["approved_amount"]),
                            "paid_on": str(TODAY),
                            "reference": f"UTR{po_id}",
                        },
                        who="fin",
                        expect=(200, 201, 400, 409),
                    )
                    stats["paid"] += 1
        except RuntimeError as e:  # keep going: a few rule rejections are expected
            stats["errors"] += 1
            errors.append(str(e)[:300])
    print(f"chains: {stats}  ({time.time() - t0:.0f}s)")
    for e in errors[:8]:
        print("  !", e)
    print(f"done: {api.calls} API calls in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
