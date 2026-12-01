"""Role-weighted load test for the Apex procurement API.

Each simulated user logs in once (form-encoded /auth/login, bcrypt-verified like a real
login) and then behaves like one role: the same endpoints and query parameters the Next.js
pages call, mostly reads with a realistic share of writes. Weights reflect a plant shift:
many store/production users, fewer buyers, a handful of finance and management users.

    locust -f evals/load/locustfile.py --host http://127.0.0.1:8200            # web UI
    locust -f evals/load/locustfile.py --host https://<api>.onrender.com \\
        --headless -u 50 -r 5 -t 5m --csv evals/results/load_raw/remote          # headless

Users/passwords: the demo accounts from `scripts.seed --demo` (password Demo!Pass123) and
`finance2@apex.local` from seed_volume.py. Override with LOAD_PASSWORD if you changed them.
Writes create real records — only point this at a disposable or staging database.
"""

import os
import random
from datetime import date, timedelta

from locust import HttpUser, between, events, task

PW = os.environ.get("LOAD_PASSWORD", "Demo!Pass123")
API = "/api/v1"
TODAY = date.today()

# Shared id pools discovered once per process (materials, warehouses, suppliers, ...).
POOL: dict[str, list] = {}


def _items(r):
    j = r.json()
    return j["items"] if isinstance(j, dict) and "items" in j else j


class ApexUser(HttpUser):
    abstract = True
    email = ""
    wait_time = between(1, 4)  # think time between clicks

    def on_start(self):
        r = self.client.post(
            f"{API}/auth/login",
            data={"username": self.email, "password": PW},
            name="POST /auth/login",
        )
        r.raise_for_status()
        self.client.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        self.get("/auth/me")

    # name= groups /x/123 and /x/456 into one row in the stats
    def get(self, path, name=None, **kw):
        return self.client.get(f"{API}{path}", name=name or f"GET {path}", **kw)

    def post(self, path, json=None, name=None, **kw):
        return self.client.post(f"{API}{path}", json=json or {}, name=name or f"POST {path}", **kw)

    def pick(self, key):
        return random.choice(POOL[key]) if POOL.get(key) else None

    def page_load(self):
        """What every page does: the notification bell."""
        self.get("/notifications", params={"limit": 20})

    def dashboard(self, params_list):
        self.page_load()
        for path, params in params_list:
            self.get(path, params=params, name=f"GET {path} (dashboard)")


class StoreUser(ApexUser):
    """Warehouse operator: stock lookups, receipts, issues."""

    weight = 4
    email = "warehouse@apex.local"

    @task(2)
    def dashboard_tiles(self):
        self.dashboard(
            [
                ("/requisitions", {"to_issue": True, "limit": 1}),
                ("/purchase-orders", {"status": ["SENT", "PARTIALLY_RECEIVED"], "limit": 1}),
            ]
        )

    @task(5)
    def inventory_summary(self):
        self.page_load()
        self.get("/inventory/summary")

    @task(4)
    def balances_for_material(self):
        self.get("/inventory/balances", params={"material_id": self.pick("materials")})

    @task(2)
    def ledger(self):
        self.get("/inventory/ledger", params={"limit": 50})

    @task(2)
    def receipts_list(self):
        r = self.get("/receipts", params={"limit": 50})
        rows = _items(r) if r.ok else []
        if rows:
            self.get(f"/receipts/{random.choice(rows)['id']}", name="GET /receipts/{id}")

    @task(1)
    def po_receiving(self):
        r = self.get("/purchase-orders", params={"status": ["SENT", "PARTIALLY_RECEIVED"]})
        rows = _items(r) if r.ok else []
        if rows:
            pid = random.choice(rows)["id"]
            self.get(
                f"/purchase-orders/{pid}/receiving", name="GET /purchase-orders/{id}/receiving"
            )

    @task(1)
    def barcode_lookup(self):
        self.get("/materials", params={"q": "item 00", "limit": 20}, name="GET /materials (search)")


class ProductionUser(ApexUser):
    """Production employee: raises requisitions and checks availability."""

    weight = 4
    email = "production@apex.local"

    @task(4)
    def my_requisitions(self):
        self.page_load()
        self.get("/requisitions", params={"scope": "mine", "limit": 50})

    @task(3)
    def availability(self):
        mid = self.pick("materials")
        self.get(f"/materials/{mid}/availability", name="GET /materials/{id}/availability")

    @task(1)
    def raise_requisition(self):  # write
        self.post(
            "/requisitions",
            {
                "warehouse_id": self.pick("warehouses"),
                "material_id": self.pick("materials"),
                "quantity": str(random.randint(1, 60)),
                "required_by": str(TODAY + timedelta(days=random.randint(3, 30))),
                "priority": random.choices(["NORMAL", "URGENT"], [9, 1])[0],
            },
        )

    @task(1)
    def requisition_detail(self):
        r = self.get("/requisitions", params={"scope": "mine", "limit": 20})
        rows = _items(r) if r.ok else []
        if rows:
            self.get(f"/requisitions/{random.choice(rows)['id']}", name="GET /requisitions/{id}")


class BuyerUser(ApexUser):
    """Procurement employee: requirements, RFQs, quotations, comparison, ratings."""

    weight = 3
    email = "buyer@apex.local"

    @task(2)
    def dashboard_tiles(self):
        self.dashboard(
            [
                ("/shortages", {"status": "OPEN", "limit": 1}),
                ("/requirements", {"status": ["FINALISED"], "limit": 1}),
                ("/quotations", {"status": ["NEEDS_REVIEW"], "limit": 1}),
                ("/purchase-orders", {"status": ["ISSUED"], "limit": 1}),
            ]
        )

    @task(3)
    def requirements(self):
        r = self.get("/requirements", params={"limit": 50})
        rows = _items(r) if r.ok else []
        if rows:
            self.get(f"/requirements/{random.choice(rows)['id']}", name="GET /requirements/{id}")

    @task(3)
    def comparison_and_recommendation(self):
        r = self.get("/rfqs", params={"limit": 50})
        rows = _items(r) if r.ok else []
        if not rows:
            return
        rfq = random.choice(rows)
        rid = rfq.get("requirement_id") or (rfq.get("requirement") or {}).get("id")
        if rid:
            self.get(f"/requirements/{rid}/comparison", name="GET /requirements/{id}/comparison")
            self.get(
                f"/requirements/{rid}/recommendations",
                name="GET /requirements/{id}/recommendations",
            )

    @task(2)
    def quotations(self):
        r = self.get("/quotations", params={"limit": 50})
        rows = _items(r) if r.ok else []
        if rows:
            self.get(f"/quotations/{random.choice(rows)['id']}", name="GET /quotations/{id}")

    @task(2)
    def supplier_ratings(self):
        self.get("/supplier-ratings")

    @task(2)
    def supplier_detail(self):
        sid = self.pick("suppliers")
        self.get(f"/suppliers/{sid}", name="GET /suppliers/{id}")
        self.get(f"/suppliers/{sid}/performance", name="GET /suppliers/{id}/performance")

    @task(1)
    def purchase_orders(self):
        self.get("/purchase-orders", params={"limit": 50})

    @task(1)
    def recalc_rating(self):  # write (snapshot only if facts changed)
        sid = self.pick("suppliers")
        self.post(
            f"/suppliers/{sid}/performance/recalculate",
            name="POST /suppliers/{id}/performance/recalculate",
        )


class FinanceUser(ApexUser):
    """Finance: invoices, reconciliation, payments."""

    weight = 1
    email = "finance@apex.local"

    @task(3)
    def invoices(self):
        self.page_load()
        r = self.get("/invoices", params={"limit": 50})
        rows = _items(r) if r.ok else []
        if rows:
            self.get(f"/invoices/{random.choice(rows)['id']}", name="GET /invoices/{id}")

    @task(1)
    def pending(self):
        self.get("/invoices", params={"status": ["RECEIVED", "PARTIALLY_APPROVED"], "limit": 1})
        self.get("/credit-notes", params={"limit": 50})

    @task(1)
    def finance_report(self):
        self.get("/reports/finance", name="GET /reports/{name}")


class ManagerUser(ApexUser):
    """Procurement manager / director: approvals, reports, ratings."""

    weight = 1
    email = "director@apex.local"

    @task(3)
    def reports(self):
        self.page_load()
        self.get("/reports")
        name = random.choice(["inventory", "procurement", "suppliers", "finance"])
        self.get(f"/reports/{name}", name="GET /reports/{name}")

    @task(1)
    def report_excel(self):
        self.get("/reports/procurement.xlsx", name="GET /reports/{name}.xlsx")

    @task(1)
    def ratings(self):
        self.get("/supplier-ratings")

    @task(1)
    def audit(self):
        self.get("/purchase-orders", params={"limit": 50})


@events.test_start.add_listener
def discover_ids(environment, **_):
    """Fill the shared id pools once, as the buyer (who can read materials and suppliers)."""
    import requests

    host = environment.host.rstrip("/")
    r = requests.post(
        f"{host}{API}/auth/login",
        data={"username": "buyer@apex.local", "password": PW},
        timeout=30,
    )
    r.raise_for_status()
    h = {"Authorization": f"Bearer {r.json()['access_token']}"}
    get = lambda p, **kw: requests.get(f"{host}{API}{p}", headers=h, timeout=60, **kw)  # noqa: E731
    POOL["materials"] = [m["id"] for m in _items(get("/materials", params={"limit": 200}))]
    POOL["warehouses"] = [w["id"] for w in _items(get("/warehouses")) if w["code"].endswith("-RM")]
    POOL["suppliers"] = [s["id"] for s in _items(get("/suppliers", params={"limit": 200}))]


@events.init_command_line_parser.add_listener
def _(parser):
    parser.add_argument("--scenario", default="", help="label stored with the run")
