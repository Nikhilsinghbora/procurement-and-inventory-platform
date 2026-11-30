"""Celery worker + beat schedule: RFQ/PO dispatch, quotation extraction, reminders,
collection-window closing."""

from celery import Celery

from app.core.config import get_settings

settings = get_settings()
celery_app = Celery("apex", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    task_acks_late=True,  # re-deliver if a worker dies mid-task; tasks must be idempotent
    worker_prefetch_multiplier=1,
    timezone="Asia/Kolkata",
    enable_utc=True,
    task_always_eager=settings.celery_eager,
    task_eager_propagates=True,
    beat_schedule={
        "close-collection-windows": {"task": "apex.close_collection_windows", "schedule": 60.0},
        "rfq-followups": {"task": "apex.rfq_followups", "schedule": 900.0},
        "receipt-followups": {"task": "apex.receipt_followups", "schedule": 3600.0},
        # time passing turns open POs late, so ratings are also recalculated daily
        "supplier-performance": {
            "task": "apex.refresh_all_supplier_performance",
            "schedule": 86400.0,
        },
    },
)


@celery_app.task(name="apex.ping")
def ping() -> str:
    return "pong"


@celery_app.task(name="apex.dispatch_rfq_message", autoretry_for=(OSError,), max_retries=3)
def dispatch_rfq_message(recipient_id: int, kind: str) -> None:
    from app.core.db import SessionLocal
    from app.services import rfqs

    with SessionLocal() as db:
        rfqs.dispatch(db, recipient_id, kind)


@celery_app.task(name="apex.close_collection_windows")
def close_collection_windows() -> list[str]:
    from app.core.db import SessionLocal
    from app.services import procurement

    with SessionLocal() as db:
        return procurement.close_expired_windows(db)


@celery_app.task(name="apex.rfq_followups")
def rfq_followups() -> dict:
    from app.core.db import SessionLocal
    from app.services import rfqs

    with SessionLocal() as db:
        return rfqs.run_followups(db)


@celery_app.task(name="apex.extract_quotation", autoretry_for=(OSError,), max_retries=2)
def extract_quotation(quotation_id: int) -> None:
    from app.core.db import SessionLocal
    from app.services import quotations

    with SessionLocal() as db:
        quotations.run_extraction(db, quotation_id)


@celery_app.task(name="apex.dispatch_po", autoretry_for=(OSError,), max_retries=3)
def dispatch_po(po_id: int) -> None:
    from app.core.db import SessionLocal
    from app.services import purchasing

    with SessionLocal() as db:
        purchasing.dispatch_po(db, po_id)


@celery_app.task(name="apex.receipt_followups")
def receipt_followups() -> dict:
    from app.core.db import SessionLocal
    from app.services import receiving

    with SessionLocal() as db:
        return receiving.run_followups(db)


@celery_app.task(name="apex.refresh_supplier_performance")
def refresh_supplier_performance(supplier_id: int, trigger: str) -> int | None:
    from app.core.db import SessionLocal
    from app.services import performance

    with SessionLocal() as db:
        snap = performance.refresh(db, supplier_id, trigger=trigger)
        db.commit()
        return snap.id if snap else None


@celery_app.task(name="apex.refresh_all_supplier_performance")
def refresh_all_supplier_performance() -> dict:
    from app.core.db import SessionLocal
    from app.services import performance

    with SessionLocal() as db:
        return performance.refresh_all(db)
