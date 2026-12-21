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
