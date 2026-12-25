"""Regression tests for read-only MCP tools."""
import asyncio

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db import FisSessionLocal, OwnSessionLocal
from app.mcp_tools import _read_only, mcp, read_admissions


def test_only_read_tools_are_exposed():
    names = set(asyncio.run(mcp.get_tools()))
    assert names == {"read_admissions", "get_synthetic_ege_results",
                     "search_synthetic_ege_results", "list_synthetic_ege_candidates"}


@pytest.mark.parametrize("factory", [OwnSessionLocal, FisSessionLocal])
def test_tool_session_cannot_write(factory):
    with pytest.raises(DBAPIError, match="readonly"):
        with _read_only(factory) as db:
            db.execute(text("DELETE FROM knowledge_sources"))
    with factory.begin() as db:
        db.execute(text("INSERT INTO knowledge_sources(title,url,content_hash) VALUES ('ok','u','h')"))
    assert read_admissions.fn("knowledge_sources", {"title": "ok"})["row_count"] == 1


@pytest.mark.parametrize("dataset", ["agent_sessions", "telegram_checkpoints", "DELETE", "unknown"])
def test_reject_unlisted_dataset(dataset):
    with pytest.raises(ValueError, match="dataset"):
        read_admissions.fn(dataset)


def test_only_allowlisted_columns_and_bound_values():
    with pytest.raises(ValueError, match="column"):
        read_admissions.fn("knowledge_sources", {"unknown": "value"})
    with OwnSessionLocal.begin() as db:
        db.execute(text("INSERT INTO knowledge_sources(title,url,content_hash) VALUES ('ok','u','h')"))
    assert not read_admissions.fn("knowledge_sources", {"title": "O'Brien"})["rows"]
    result = read_admissions.fn("knowledge_sources", limit=900)
    assert result["limit"] == 500
    assert result["rows"] == [{"id": 1, "title": "ok", "url": "u"}]
