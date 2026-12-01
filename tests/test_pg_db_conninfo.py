from psycopg.conninfo import conninfo_to_dict

from src.db.pg_db import _build_psycopg_conninfo


def test_conninfo_builder_decodes_and_escapes_url_credentials():
    url = (
        "postgresql+asyncpg://test_user:p%40ss%3Aword%20with%20spaces%27"
        "@127.0.0.1:5432/langchat_test"
    )

    parsed = conninfo_to_dict(_build_psycopg_conninfo(url))

    assert parsed["user"] == "test_user"
    assert parsed["password"] == "p@ss:word with spaces'"
    assert parsed["host"] == "127.0.0.1"
    assert parsed["port"] == "5432"
    assert parsed["dbname"] == "langchat_test"
