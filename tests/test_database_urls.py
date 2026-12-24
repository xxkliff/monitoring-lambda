from types import SimpleNamespace

import pytest
from app import init_databases
from app.db import _url_for_db_name
from sqlalchemy.engine import make_url

DATABASE_URL = "postgresql+psycopg://agent:some%40password@localhost:5432/mai_backend"


def test_database_url_keeps_the_password_when_changing_database():
    url = make_url(DATABASE_URL)
    assert _url_for_db_name(DATABASE_URL, "mai_agent") == url.set(database="mai_agent")
    assert _url_for_db_name(DATABASE_URL, "mai_fis_gia") == url.set(
        database="mai_fis_gia"
    )


def test_database_bootstrap_keeps_the_password(monkeypatch):
    expected = make_url(DATABASE_URL).set(database="postgres")

    class ReachedDatabaseConnection(Exception):
        pass

    def connect(url, **kwargs):
        assert url == expected
        assert kwargs["isolation_level"] == "AUTOCOMMIT"
        raise ReachedDatabaseConnection

    monkeypatch.setattr(
        init_databases,
        "get_settings",
        lambda: SimpleNamespace(database_url=DATABASE_URL),
    )
    monkeypatch.setattr("sqlalchemy.create_engine", connect)

    with pytest.raises(ReachedDatabaseConnection):
        init_databases._ensure_server_databases()
