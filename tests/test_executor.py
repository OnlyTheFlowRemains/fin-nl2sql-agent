from __future__ import annotations

import pytest

from nl2sql.executor import QueryError, QueryExecutor
from nl2sql.schema import create_database


def test_basic_query_returns_rows(executor):
    result = executor.run("SELECT * FROM funds")
    assert result.row_count == 5
    assert "code" in result.columns


def test_result_is_dicts(executor):
    result = executor.run("SELECT code, name FROM funds LIMIT 1")
    assert isinstance(result.rows[0], dict)
    assert "code" in result.rows[0]


def test_elapsed_ms_is_positive(executor):
    result = executor.run("SELECT COUNT(*) FROM nav_history")
    assert result.elapsed_ms > 0


def test_truncation_flag_set_when_over_max():
    conn = create_database()
    small_exec = QueryExecutor(conn, max_rows=2)
    result = small_exec.run("SELECT * FROM funds")
    assert result.truncated
    assert result.row_count == 2
    assert "truncated to 2" in result.notes[0]


def test_no_truncation_when_under_max(executor):
    result = executor.run("SELECT * FROM funds")
    assert not result.truncated


def test_invalid_syntax_raises_query_error(executor):
    with pytest.raises(QueryError, match="syntax"):
        executor.run("SELEKT * FRMO funds")


def test_unknown_column_raises_query_error(executor):
    with pytest.raises(QueryError, match="no such column"):
        executor.run("SELECT nonexistent FROM funds")


def test_aggregate_query(executor):
    result = executor.run("SELECT category, COUNT(*) AS cnt FROM funds GROUP BY category")
    assert result.row_count > 0
    assert "cnt" in result.columns


def test_join_query(executor):
    result = executor.run(
        "SELECT f.name, r.net_return FROM annual_returns r "
        "JOIN funds f ON f.code = r.code WHERE r.year = 2024"
    )
    assert result.row_count == 5
    assert "net_return" in result.columns


def test_explain_returns_strings(executor):
    lines = executor.explain("SELECT * FROM funds LIMIT 5")
    assert lines
    assert isinstance(lines[0], str)
