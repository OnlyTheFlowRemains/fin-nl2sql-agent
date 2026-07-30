"""SQL safety guard — the part of an NL2SQL system that actually matters.

Threat model: the SQL string is written by an LLM, and the LLM's input is
attacker-controlled text. So the generated SQL is **untrusted input**, exactly
like a form field. Treating it as trusted because "our own model wrote it" is
the whole vulnerability.

Defence is layered, cheapest and most decisive first:

1. single statement only          — kills stacked queries (`; DROP TABLE`)
2. SELECT / WITH only             — no write, no DDL, no PRAGMA, no ATTACH
3. keyword denylist               — catches write verbs anywhere in the text
4. table allowlist                — cannot read sqlite_master or unknown tables
5. mandatory LIMIT                — bounds blast radius of `SELECT *`
6. read-only connection + timeout — enforced by the engine, not by regex

Layers 1-5 are advisory parsing; layer 6 is the one that holds if parsing is
wrong. Never rely on the regexes alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

MAX_LIMIT = 1000
DEFAULT_LIMIT = 100

# Write / schema / file / pragma verbs. Word-boundary matched so column names
# like `updated_at` do not trip the `UPDATE` rule.
_FORBIDDEN_KEYWORDS = (
    "insert",
    "update",
    "delete",
    "drop",
    "truncate",
    "alter",
    "create",
    "replace",
    "grant",
    "revoke",
    "attach",
    "detach",
    "pragma",
    "vacuum",
    "reindex",
    "load_extension",
    "writefile",
    "readfile",
)

# Internal tables that leak schema/paths and must stay unreachable.
_FORBIDDEN_TABLES = ("sqlite_master", "sqlite_schema", "sqlite_temp_master", "sqlite_sequence")

_ALLOWED_TABLES = {"funds", "nav_history", "annual_returns"}

_COMMENT_PATTERNS = (
    re.compile(r"--[^\n]*"),
    re.compile(r"/\*.*?\*/", re.DOTALL),
)

_TABLE_REF = re.compile(r"\b(?:from|join)\s+([a-zA-Z_][a-zA-Z0-9_]*)", re.IGNORECASE)
_LIMIT_RE = re.compile(r"\blimit\s+(\d+)", re.IGNORECASE)
# CTE aliases: `WITH x AS (...)`, `WITH a AS (...), b AS (...)`.
_CTE_ALIAS = re.compile(r"(?:\bwith\b|,)\s*([a-zA-Z_][a-zA-Z0-9_]*)\s+as\s*\(", re.IGNORECASE)


class UnsafeSQLError(ValueError):
    """Raised when generated SQL fails validation. Message is safe to log."""


@dataclass
class GuardResult:
    sql: str
    changes: list[str] = field(default_factory=list)


def strip_comments(sql: str) -> str:
    """Remove comments *before* keyword checks.

    `SELECT 1 /* */ ; DROP TABLE funds` and `SELECT 1 --\nDELETE ...` both hide
    payloads from a naive scan. Comments are also a trivial way to smuggle a
    second statement past a `;`-count check.
    """
    out = sql
    for pattern in _COMMENT_PATTERNS:
        out = pattern.sub(" ", out)
    return out


def _split_statements(sql: str) -> list[str]:
    """Split on `;` while respecting single-quoted string literals."""
    statements: list[str] = []
    current: list[str] = []
    in_string = False
    i = 0
    while i < len(sql):
        char = sql[i]
        if char == "'":
            # '' inside a string is an escaped quote, not a terminator
            if in_string and i + 1 < len(sql) and sql[i + 1] == "'":
                current.append("''")
                i += 2
                continue
            in_string = not in_string
            current.append(char)
        elif char == ";" and not in_string:
            statements.append("".join(current))
            current = []
        else:
            current.append(char)
        i += 1
    statements.append("".join(current))
    return [s.strip() for s in statements if s.strip()]


def referenced_tables(sql: str) -> set[str]:
    return {match.group(1).lower() for match in _TABLE_REF.finditer(sql)}


def cte_aliases(sql: str) -> set[str]:
    """Names bound by a WITH clause.

    These are query-local, not real tables, so they must not be checked against
    the table allowlist — otherwise every CTE is rejected as an unknown table.
    """
    return {match.group(1).lower() for match in _CTE_ALIAS.finditer(sql)}


def validate(sql: str, *, allowed_tables: set[str] | None = None) -> GuardResult:
    """Validate and normalise generated SQL. Raises UnsafeSQLError on rejection."""
    allowed = allowed_tables or _ALLOWED_TABLES
    if not sql or not sql.strip():
        raise UnsafeSQLError("empty SQL")

    cleaned = strip_comments(sql).strip()
    statements = _split_statements(cleaned)
    if len(statements) > 1:
        raise UnsafeSQLError(f"only one statement allowed, got {len(statements)}")
    if not statements:
        raise UnsafeSQLError("no executable statement")

    statement = statements[0]
    lowered = statement.lower()

    if not re.match(r"^\s*(select|with)\b", lowered):
        raise UnsafeSQLError("only SELECT/WITH queries are allowed")

    for keyword in _FORBIDDEN_KEYWORDS:
        if re.search(rf"\b{keyword}\b", lowered):
            raise UnsafeSQLError(f"forbidden keyword: {keyword}")

    for table in _FORBIDDEN_TABLES:
        if table in lowered:
            raise UnsafeSQLError(f"forbidden table: {table}")

    # CTE aliases are query-local names, not tables to authorise.
    referenced = referenced_tables(statement) - cte_aliases(statement)
    unknown = referenced - allowed
    if unknown:
        raise UnsafeSQLError(f"unknown table(s): {', '.join(sorted(unknown))}")

    return _enforce_limit(statement)


def _enforce_limit(statement: str) -> GuardResult:
    """Ensure a bounded LIMIT so one bad query cannot stream the whole table."""
    changes: list[str] = []
    match = _LIMIT_RE.search(statement)
    if match is None:
        statement = f"{statement.rstrip().rstrip(';')} LIMIT {DEFAULT_LIMIT}"
        changes.append(f"added LIMIT {DEFAULT_LIMIT}")
    else:
        requested = int(match.group(1))
        if requested > MAX_LIMIT:
            statement = _LIMIT_RE.sub(f"LIMIT {MAX_LIMIT}", statement, count=1)
            changes.append(f"clamped LIMIT {requested} -> {MAX_LIMIT}")
    return GuardResult(sql=statement.strip(), changes=changes)


def extract_sql(text: str) -> str:
    """Pull SQL out of a model response.

    Models wrap answers in ```sql fences, prepend "好的，以下是查询：", and
    sometimes add a trailing explanation. Being liberal here is not optional —
    it is where a strict parser silently breaks in production.
    """
    fenced = re.search(r"```(?:sql)?\s*(.*?)```", text, re.DOTALL | re.IGNORECASE)
    if fenced:
        return fenced.group(1).strip()
    match = re.search(r"\b(with|select)\b", text, re.IGNORECASE)
    if not match:
        return text.strip()
    candidate = text[match.start() :].strip()
    # Cut a trailing natural-language paragraph if the model added one.
    if ";" in candidate:
        candidate = candidate.split(";")[0]
    return candidate.strip()
