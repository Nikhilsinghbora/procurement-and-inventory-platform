"""Integration tests against a real PostgreSQL (row locks, constraints and triggers matter here).

Set TEST_DATABASE_URL to a disposable database, e.g.
    TEST_DATABASE_URL=postgresql+psycopg://apex:apex@localhost:5432/apex_test
The schema is rebuilt via Alembic once per session; tables are emptied between tests.
"""

import os
import uuid

import pytest

TEST_DB = os.environ.get("TEST_DATABASE_URL")
if not TEST_DB:
    pytest.exit("TEST_DATABASE_URL is not set", returncode=2)
os.environ["DATABASE_URL"] = TEST_DB
os.environ["MIGRATION_DATABASE_URL"] = TEST_DB  # never migrate a real DB from .env
os.environ["CELERY_EAGER"] = "true"
os.environ["EMAIL_BACKEND"] = "log"
os.environ["INBOUND_WEBHOOK_SECRET"] = "test-webhook-secret"
# A real .env (Supabase storage, Gemini key) must never leak into tests.
os.environ["STORAGE_BACKEND"] = "local"
os.environ["GEMINI_API_KEY"] = ""
os.environ["REDIS_URL"] = "redis://localhost:6379/15"
os.environ.setdefault(
    "STORAGE_DIR", os.path.join(os.path.dirname(__file__), "..", "var", "test-uploads")
)

from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from alembic import command  # noqa: E402
from app.core.db import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from scripts.seed import seed_reference  # noqa: E402

BACKEND_DIR = os.path.dirname(os.path.dirname(__file__))
PASSWORD = "Test!Pass1234"


@pytest.fixture(scope="session", autouse=True)
def _schema():
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    command.upgrade(cfg, "head")
    yield


@pytest.fixture(autouse=True)
def _clean():
    yield
    tables = [
        "supplier_performance_explanations",
        "supplier_rating_overrides",
        "supplier_performance",
        "invoice_payments",
        "invoice_approvals",
        "supplier_credit_notes",
        "supplier_invoice_lines",
        "supplier_invoices",
        "inspection_evidence",
        "quality_inspections",
        "replacement_case_events",
        "replacement_cases",
        "goods_receipt_lines",
        "goods_receipts",
        "purchase_order_items",
        "purchase_order_revisions",
        "purchase_approvals",
        "purchase_order_amendments",
        "purchase_orders",
        "purchase_proposal_lines",
        "purchase_proposals",
        "purchase_recommendations",
        "quotation_documents",
        "quotation_items",
        "quotations",
        "communication_attachments",
        "supplier_communications",
        "rfq_recipients",
        "rfqs",
        "supplier_materials",
        "supplier_contacts",
        "suppliers",
        "procurement_requirement_versions",
        "procurement_requirement_lines",
        "procurement_requirements",
        "shortage_tickets",
        "stock_reservations",
        "material_requisitions",
        "notifications",
        "system_settings",
        "opening_stock_entries",
        "inventory_transaction_lines",
        "inventory_balances",
        "inventory_transactions",
        "material_barcodes",
        "materials",
        "warehouses",
        "facilities",
        "audit_logs",
        "user_roles",
        "role_permissions",
        "users",
        "roles",
        "permissions",
    ]
    with engine.begin() as conn:
        # replica mode bypasses the append-only triggers — test cleanup only.
        conn.execute(text("SET session_replication_role = replica"))
        conn.execute(text(f"TRUNCATE {', '.join(tables)} RESTART IDENTITY CASCADE"))
        conn.execute(text("SET session_replication_role = origin"))
    from app.services import messaging

    messaging.OUTBOX.clear()


@pytest.fixture
def db():
    s = SessionLocal()
    seed_reference(s)
    yield s
    s.rollback()
    s.close()


@pytest.fixture
def client(db):
    return TestClient(app)


class Api:
    """Small helper that logs in as a user with a given role."""

    def __init__(self, client: TestClient, db):
        self.client = client
        self.db = db
        self._admin_headers: dict | None = None

    def user(self, *roles: str, email: str | None = None) -> dict:
        from app.services import users as user_svc

        email = email or f"{uuid.uuid4().hex[:8]}@test.local"
        user_svc.create(
            self.db,
            actor=None,
            email=email,
            full_name=f"User {email}",
            password=PASSWORD,
            role_codes=list(roles),
        )
        return self.login(email)

    def login(self, email: str, password: str = PASSWORD) -> dict:
        r = self.client.post("/api/v1/auth/login", data={"username": email, "password": password})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    @property
    def admin(self) -> dict:
        if self._admin_headers is None:
            self._admin_headers = self.user("SYSTEM_ADMIN", email="admin@test.local")
        return self._admin_headers

    def post(self, url, json=None, headers=None, expect=None, **kw):
        r = self.client.post(f"/api/v1{url}", json=json, headers=headers or self.admin, **kw)
        if expect is not None:
            assert r.status_code == expect, r.text
        return r

    def get(self, url, headers=None, expect=200, **kw):
        r = self.client.get(f"/api/v1{url}", headers=headers or self.admin, **kw)
        if expect is not None:
            assert r.status_code == expect, r.text
        return r

    def patch(self, url, json=None, headers=None, expect=None):
        r = self.client.patch(f"/api/v1{url}", json=json, headers=headers or self.admin)
        if expect is not None:
            assert r.status_code == expect, r.text
        return r

    # --- fixtures-as-methods ---
    def setup_site(self) -> dict:
        f = self.post("/facilities", {"code": "PLANT1", "name": "Plant 1"}, expect=201).json()
        w1 = self.post(
            "/warehouses", {"code": "WH1", "name": "Store 1", "facility_id": f["id"]}, expect=201
        ).json()
        w2 = self.post(
            "/warehouses", {"code": "WH2", "name": "Store 2", "facility_id": f["id"]}, expect=201
        ).json()
        m = self.post(
            "/materials",
            {
                "code": "rm-001",
                "name": "Steel sheet",
                "category": "RM",
                "uom": "kg",
                "generate_barcode": True,
            },
            expect=201,
        ).json()
        return {"facility": f, "wh1": w1, "wh2": w2, "material": m}

    def open_stock(self, material_id: int, warehouse_id: int, qty: str, batch_no: str = ""):
        return self.post(
            "/opening-stock/count",
            {
                "material_id": material_id,
                "warehouse_id": warehouse_id,
                "batch_no": batch_no,
                "counted_quantity": qty,
            },
            expect=201,
        ).json()

    def usable(self, material_id: int, warehouse_id: int) -> str:
        rows = self.get(
            "/inventory/balances",
            params={
                "material_id": material_id,
                "warehouse_id": warehouse_id,
                "stock_status": "USABLE",
                "include_zero": True,
            },
        ).json()["items"]
        from decimal import Decimal

        return format(sum((Decimal(r["quantity"]) for r in rows), Decimal("0")).normalize(), "f")


@pytest.fixture
def api(client, db) -> Api:
    return Api(client, db)
