from collections.abc import Iterator

from sqlalchemy import MetaData, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings, uses_transaction_pooler

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def engine_kwargs(url: str) -> dict:
    s = get_settings()
    kw: dict = {"pool_pre_ping": True}
    if url.startswith("postgresql"):
        kw.update(
            pool_size=s.db_pool_size,
            max_overflow=s.db_max_overflow,
            pool_timeout=s.db_pool_timeout,
            pool_recycle=1800,
        )
        if uses_transaction_pooler(url, s.db_transaction_pooler):
            # psycopg prepares statements after 5 runs; a transaction pooler may hand the next
            # query to another server connection where that statement doesn't exist.
            kw["connect_args"] = {"prepare_threshold": None}
    return kw


_url = get_settings().database_url
engine = create_engine(_url, **engine_kwargs(_url))
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """One session per request. Services commit explicitly; anything uncommitted is rolled back."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.rollback()
        db.close()
