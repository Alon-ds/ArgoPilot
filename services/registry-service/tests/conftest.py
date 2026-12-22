"""Release pooled connections before temporary test directories are removed."""
import pytest
import os
os.environ.setdefault("DATABASE_URL", "sqlite:///registry.db")
import database


@pytest.fixture(autouse=True)
def close_database_pools():
    created = []
    original = database.create_engine

    def track(*args, **kwargs):
        engine = original(*args, **kwargs)
        created.append(engine)
        return engine

    database.database_engine.cache_clear()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(database, "create_engine", track)
        yield
    for engine in created:
        engine.dispose()
    database.database_engine.cache_clear()


@pytest.fixture(autouse=True)
def never_reach_real_aws(monkeypatch, tmp_path):
    """No test may sign a request with real credentials, even on a laptop with ~/.aws."""
    for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_SESSION_TOKEN", "AWS_ENDPOINT_URL",
                 "AWS_ENDPOINT_URL_S3", "AWS_CONTAINER_CREDENTIALS_RELATIVE_URI",
                 "AWS_CONTAINER_CREDENTIALS_FULL_URI", "AWS_WEB_IDENTITY_TOKEN_FILE", "AWS_ROLE_ARN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(tmp_path / "no-credentials"))
    monkeypatch.setenv("AWS_CONFIG_FILE", str(tmp_path / "no-config"))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")


# ---- real-database fixture for the data access layer ----------------------
import re
import uuid
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

SEED_SQL = (Path(__file__).resolve().parents[1] / "seed_registry.sh").read_text()
SCHEMA_SQL = [
    statement.strip()
    for statement in SEED_SQL.split("<<'SQL'\n", 1)[1].split("\nSQL", 1)[0].split(";")
    if re.match(r"\s*CREATE TABLE", statement)
]


@pytest.fixture(params=["sqlite", "postgres"])
def db(request, tmp_path):
    """A connection to a fresh database with the schema and no rows.

    SQLite is always used. PostgreSQL runs when TEST_POSTGRES_URL is set; each test gets
    its own schema there, so tests stay independent and can run in parallel.
    """
    if request.param == "sqlite":
        engine = database.database_engine(f"sqlite:///{tmp_path / 'db.sqlite'}")
        schema = None
    else:
        url = os.environ.get("TEST_POSTGRES_URL")
        if not url:
            pytest.skip("needs TEST_POSTGRES_URL")
        schema = f"t_{uuid.uuid4().hex}"
        parsed = make_url(url)
        if parsed.drivername == "postgresql":
            parsed = parsed.set(drivername="postgresql+psycopg")
        admin = create_engine(parsed)
        with admin.begin() as admin_connection:
            admin_connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_engine(parsed, connect_args={"options": f"-csearch_path={schema}"})
    with engine.begin() as raw:
        for statement in SCHEMA_SQL:
            raw.execute(text(statement))
    with engine.connect() as raw:
        yield database.Connection(raw)
        raw.rollback()
    if schema:
        engine.dispose()
        with admin.begin() as admin_connection:
            admin_connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin.dispose()
