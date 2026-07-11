"""Pytest fixtures.

Test DB strategy:
- A separate `migrator_test` database lives on the same Postgres container.
- Created (if missing) and migrated by a sync session-scoped autouse fixture
  that runs BEFORE any async fixture / event loop comes up; that's why it
  can use asyncio.run() and command.upgrade() directly.
- Each test gets a function-scoped `db_session` wrapped in a connection-level
  transaction with savepoint nesting, rolled back at teardown.
- pytest-asyncio is configured (pyproject.toml) with session-scoped fixture
  AND test loops, so the session-scoped engine's connection pool stays valid
  across tests.
- `tenant_ctx` opt-in fixture sets `current_tenant_id_var` so tenant-scoped
  queries succeed; tests that need to assert *missing* context simply do not
  depend on it.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import UUID, uuid4

import asyncpg
import jwt as pyjwt
import pytest
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from alembic import command
from app.config import settings
from app.db.tenant_context import current_tenant_id_var
from app.main import app

API_DIR = Path(__file__).resolve().parent.parent
TEST_DB_NAME = "migrator_test"


def _admin_dsn(url: str) -> str:
    """Return a copy of the SQLAlchemy URL pointing at the admin `postgres` DB.

    Strips the `+asyncpg` driver suffix because asyncpg.connect() takes the
    plain libpq DSN.
    """
    parts = urlsplit(url)
    scheme = parts.scheme.split("+", 1)[0]  # postgresql+asyncpg -> postgresql
    return urlunsplit((scheme, parts.netloc, "/postgres", "", ""))


def _test_db_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, f"/{TEST_DB_NAME}", "", ""))


async def _ensure_database(admin_dsn: str, db_name: str) -> None:
    conn = await asyncpg.connect(admin_dsn)
    try:
        exists = await conn.fetchval("SELECT 1 FROM pg_database WHERE datname = $1", db_name)
        if not exists:
            await conn.execute(f'CREATE DATABASE "{db_name}"')
    finally:
        await conn.close()


def _alembic_config(db_url: str) -> Config:
    cfg = Config(str(API_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    return cfg


@pytest.fixture(scope="session", autouse=True)
def _bootstrap_test_database() -> None:
    """Sync session-scoped autouse: runs before any async fixture / event loop.

    Creates `migrator_test` if missing and applies all migrations. Both calls
    use asyncio.run / direct alembic command, which is safe here because no
    pytest-asyncio loop is running yet.
    """
    test_url = _test_db_url(settings.database_url)
    asyncio.run(_ensure_database(_admin_dsn(settings.database_url), TEST_DB_NAME))
    # Point settings + alembic at the test DB and leave it in effect for the
    # rest of the session — every fixture below derives URLs from it.
    settings.database_url = test_url
    cfg = _alembic_config(test_url)
    command.upgrade(cfg, "head")


# ===== Phase 2-v Celery eager mode (session-scoped autouse) =====


@pytest.fixture(autouse=True, scope="session")
def _celery_eager_mode() -> Iterator[None]:
    """Phase 2-v D14: enable Celery eager mode for all unit tests.

    Eager mode makes ``start_preflight_task.delay(...)`` execute the
    task body inline in the calling test process — synchronous from
    the test's point of view. This lets POST tests immediately
    observe the task's effects (status transitions, capture chain
    results) via a subsequent GET in the same test, without the
    real broker / worker round-trip.

    ``task_eager_propagates=True`` re-raises task exceptions to the
    caller (matches non-eager worker-log behavior in prod).

    Cat G subprocess integration test (Step 11) overrides this
    fixture with a module-scoped fixture that sets
    ``task_always_eager=False`` to exercise the real worker path
    via subprocess.Popen per AQ5. Python fixture-scope semantics:
    session-scoped autouse runs first; module-scoped fixture
    overrides for module duration; restores on teardown.

    Section 1 D14 + AQ5 + Section 5 §5.4.1 LOCKED.
    """
    from app.celery_app import celery_app

    celery_app.conf.task_always_eager = True
    celery_app.conf.task_eager_propagates = True
    yield
    celery_app.conf.task_always_eager = False
    celery_app.conf.task_eager_propagates = False


@pytest.fixture(scope="session")
async def engine():  # type: ignore[no-untyped-def]
    test_url = _test_db_url(settings.database_url)
    eng = create_async_engine(test_url, future=True, pool_pre_ping=True)
    yield eng
    await eng.dispose()


@pytest.fixture
async def db_conn(engine):  # type: ignore[no-untyped-def]
    """Expose the raw test connection for fixtures that need to share it.

    ``db_session`` and any fixture that needs to bind additional sessions
    to the same transaction (e.g. the task's ``async_session_factory``
    patch in route tests) should depend on this fixture so they all share
    one underlying connection — savepoint commits are mutually visible and
    the outer transaction is rolled back at teardown.
    """
    async with engine.connect() as conn:
        trans = await conn.begin()
        yield conn
        if trans.is_active:
            await trans.rollback()


@pytest.fixture
async def db_session(db_conn) -> AsyncIterator[AsyncSession]:  # type: ignore[no-untyped-def]
    """Function-scoped session with transactional rollback isolation."""
    factory = async_sessionmaker(
        bind=db_conn,
        expire_on_commit=False,
        class_=AsyncSession,
        join_transaction_mode="create_savepoint",
    )
    async with factory() as session:
        try:
            yield session
        finally:
            await session.close()


@pytest.fixture
def tenant_ctx() -> Iterator[UUID]:
    """Sets current_tenant_id_var to a fresh UUID for the duration of the test."""
    tid = uuid4()
    token = current_tenant_id_var.set(tid)
    try:
        yield tid
    finally:
        current_tenant_id_var.reset(token)


@pytest.fixture
async def client(db_session: AsyncSession) -> AsyncIterator[AsyncClient]:
    """ASGI client whose request handlers share `db_session`'s transaction.

    Routes that depend on `get_session` will receive the same AsyncSession the
    test uses for setup/verification — savepoint commits inside the route are
    visible to the test, and the outer transaction rolls back at teardown.
    """
    from app.db.session import get_session as _real_get_session

    async def _override_get_session() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[_real_get_session] = _override_get_session
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
            yield ac
    finally:
        app.dependency_overrides.pop(_real_get_session, None)


# ----- Auth0 JWT test fixtures -------------------------------------------------
#
# Tests mint local RS256 tokens against an in-process keypair and patch the
# module-level JWKS client so the validator never reaches Auth0. The keypair is
# session-scoped (one keygen per pytest run); patching is per-test (autouse).

_TEST_KID = "test-key-1"


@pytest.fixture(scope="session")
def auth_keypair() -> tuple[Any, bytes]:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_pem = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return private_key, public_pem


@pytest.fixture(autouse=True)
def patch_jwks(monkeypatch: pytest.MonkeyPatch, auth_keypair: tuple[Any, bytes]) -> None:
    """Stub out PyJWKClient.get_signing_key_from_jwt with our test public key."""
    _, public_pem = auth_keypair
    fake_signing_key = SimpleNamespace(key=public_pem)
    monkeypatch.setattr(
        "app.auth.jwt_validator.JWKS_CLIENT.get_signing_key_from_jwt",
        lambda *_args, **_kwargs: fake_signing_key,
    )


def _serialize_private_key(private_key: Any) -> bytes:
    return private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


@pytest.fixture
def make_jwt(auth_keypair: tuple[Any, bytes]):
    """Mint a signed RS256 JWT with sensible defaults; tests pass overrides.

    Defaults: iss/aud match settings, exp=now+1h, sub is a unique value, role is
    uponai_admin. To corrupt one piece, pass it as a kwarg.
    """
    private_key, _ = auth_keypair
    private_pem = _serialize_private_key(private_key)
    namespace = settings.auth0_namespace

    def _make(
        *,
        sub: str | None = None,
        email: str = "user@example.com",
        name: str = "Test User",
        roles: list[str] | None = None,
        tenant_id: str | None = None,
        audience: str | None = None,
        issuer: str | None = None,
        expired: bool = False,
        signing_key: bytes | None = None,
        omit_required: str | None = None,
    ) -> str:
        now = int(time.time())
        exp = now - 60 if expired else now + 3600
        payload: dict[str, Any] = {
            "iss": issuer if issuer is not None else settings.auth0_issuer,
            "aud": audience if audience is not None else settings.auth0_audience,
            "sub": sub if sub is not None else f"auth0|{uuid4().hex}",
            "iat": now,
            "exp": exp,
            "email": email,
            "name": name,
            f"{namespace}/roles": roles if roles is not None else ["uponai_admin"],
        }
        if tenant_id is not None:
            payload[f"{namespace}/tenant_id"] = tenant_id
        if omit_required:
            payload.pop(omit_required, None)
        return pyjwt.encode(
            payload,
            signing_key if signing_key is not None else private_pem,
            algorithm="RS256",
            headers={"kid": _TEST_KID},
        )

    return _make
