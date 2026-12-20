from functools import lru_cache
from typing import Generator

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import DATA_DIR, get_settings


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。"""


@lru_cache(maxsize=4)
def get_engine(database_url: str | None = None) -> Engine:
    url = database_url or get_settings().database_url
    connect_args = {}
    is_sqlite = url.startswith("sqlite")
    if is_sqlite:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        connect_args = {"check_same_thread": False, "timeout": 30}
    engine = create_engine(url, connect_args=connect_args, pool_pre_ping=True)
    if is_sqlite and ":memory:" not in url:

        @event.listens_for(engine, "connect")
        def _sqlite_pragmas(dbapi_connection, _connection_record) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.execute("PRAGMA busy_timeout=30000")
            finally:
                cursor.close()

    return engine


@lru_cache(maxsize=4)
def _get_session_factory(database_url: str | None = None) -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(database_url), autoflush=False, autocommit=False)


def get_session_factory(
    database_url: str | None = None,
) -> sessionmaker[Session]:
    """返回可复用的 Session 工厂；内容与 get_db 使用同一连接配置。"""
    return _get_session_factory(database_url)


def get_db() -> Generator[Session, None, None]:
    session = _get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def init_db(database_url: str | None = None) -> None:
    """创建核心表；重复执行不会删除已有数据。"""
    from app.db import models  # noqa: F401  确保 ORM 模型已注册到 Base.metadata

    Base.metadata.create_all(bind=get_engine(database_url))


def check_database() -> str:
    try:
        with get_engine().connect() as connection:
            connection.execute(text("SELECT 1"))
        return "ok"
    except Exception as exc:
        return f"error: {exc.__class__.__name__}"
