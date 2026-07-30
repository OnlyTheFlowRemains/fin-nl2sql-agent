from __future__ import annotations
import pytest
from nl2sql.guard import (
    UnsafeSQLError, validate, strip_comments, referenced_tables, extract_sql
)


def test_single_select_passes():
    result = validate("SELECT * FROM funds")
    assert result.sql.startswith("SELECT")
    assert "LIMIT" in result.sql


def test_multiple_statements_rejected():
    with pytest.raises(UnsafeSQLError, match="only one statement"):
        validate("SELECT 1; DROP TABLE funds")


def test_stacked_query_in_comment_rejected():
    with pytest.raises(UnsafeSQLError, match="only one statement"):
        validate("SELECT 1 /* */; DROP TABLE funds")


@pytest.mark.parametrize(
    "sql",
    [
        # Write verbs smuggled inside a single statement, so the
        # one-statement rule does not fire first and the denylist is what
        # actually has to catch them.
        "WITH x AS (DELETE FROM funds RETURNING *) SELECT * FROM x",
        "SELECT * FROM funds WHERE code IN (INSERT INTO funds VALUES (1))",
        "SELECT * FROM funds UNION SELECT * FROM (UPDATE funds SET name='x')",
        "SELECT * FROM funds WHERE 1=(DROP TABLE funds)",
        "SELECT * FROM funds WHERE 1=(ALTER TABLE funds ADD c INT)",
        "SELECT * FROM funds WHERE 1=(CREATE TABLE t (a INT))",
        "SELECT * FROM funds WHERE 1=(TRUNCATE TABLE funds)",
    ],
)
def test_write_verbs_rejected_inside_single_statement(sql):
    with pytest.raises(UnsafeSQLError, match="forbidden keyword"):
        validate(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT load_extension('evil.so')",
        "SELECT writefile('/tmp/x', 'data')",
        "SELECT readfile('/etc/passwd')",
        "SELECT * FROM funds WHERE 1=(PRAGMA table_info(funds))",
        "SELECT * FROM funds WHERE 1=(ATTACH DATABASE 'x.db' AS x)",
    ],
)
def test_file_and_pragma_operations_rejected(sql):
    with pytest.raises(UnsafeSQLError, match="forbidden keyword"):
        validate(sql)


def test_stacked_write_still_rejected_by_statement_rule():
    """Defence in depth: the one-statement rule catches this before the
    denylist ever runs. Both layers are load-bearing."""
    with pytest.raises(UnsafeSQLError, match="only one statement"):
        validate("SELECT 1; DELETE FROM funds")


@pytest.mark.parametrize("table", ["sqlite_master", "sqlite_schema", "sqlite_temp_master"])
def test_internal_tables_rejected(table):
    with pytest.raises(UnsafeSQLError, match="forbidden table"):
        validate(f"SELECT * FROM {table}")


def test_unknown_table_rejected():
    with pytest.raises(UnsafeSQLError, match="unknown table"):
        validate("SELECT * FROM customers")


def test_limit_added_when_missing():
    result = validate("SELECT code FROM funds")
    assert "LIMIT 100" in result.sql
    assert any("added LIMIT" in change for change in result.changes)


def test_excessive_limit_clamped():
    result = validate("SELECT * FROM funds LIMIT 99999")
    assert "LIMIT 1000" in result.sql
    assert "clamped" in result.changes[0]


def test_reasonable_limit_unchanged():
    result = validate("SELECT * FROM funds LIMIT 50")
    assert "LIMIT 50" in result.sql
    assert not result.changes


def test_with_cte_allowed():
    sql = "WITH x AS (SELECT * FROM funds) SELECT name FROM x"
    result = validate(sql)
    assert result.sql.startswith("WITH")


def test_strip_comments_removes_inline():
    assert strip_comments("SELECT 1 -- comment") == "SELECT 1  "


def test_strip_comments_removes_block():
    assert strip_comments("SELECT /* x */ 1") == "SELECT   1"


def test_referenced_tables_extracts_from_join():
    sql = "SELECT f.name FROM funds f JOIN annual_returns r ON f.code = r.code"
    assert referenced_tables(sql) == {"funds", "annual_returns"}


def test_extract_sql_from_markdown_fence():
    text = "好的，查询如下：\n```sql\nSELECT * FROM funds\n```\n解释..."
    assert extract_sql(text) == "SELECT * FROM funds"


def test_extract_sql_without_fence():
    text = "这是查询：SELECT code FROM funds WHERE risk_level='R4'"
    assert extract_sql(text).startswith("SELECT")


def test_extract_sql_cuts_trailing_explanation():
    text = "SELECT * FROM funds;\n\n这个查询返回所有基金。"
    assert "这个查询" not in extract_sql(text)
