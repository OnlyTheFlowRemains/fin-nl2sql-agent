"""Financial NL2SQL agent: LangGraph self-repair loop, SQL safety guard, SQLite."""

from .agent import AgentAnswer, NL2SQLAgent
from .executor import QueryExecutor, QueryResult, open_readonly
from .guard import UnsafeSQLError, extract_sql, validate
from .llm import MockSQLGenerator, build_llm
from .schema import SCHEMA_PROMPT, create_database, table_names

__version__ = "0.1.0"

__all__ = [
    "AgentAnswer",
    "MockSQLGenerator",
    "NL2SQLAgent",
    "QueryExecutor",
    "QueryResult",
    "SCHEMA_PROMPT",
    "UnsafeSQLError",
    "build_llm",
    "create_database",
    "extract_sql",
    "open_readonly",
    "table_names",
    "validate",
]
