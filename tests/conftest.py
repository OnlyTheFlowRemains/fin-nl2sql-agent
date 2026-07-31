from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from nl2sql import MockSQLGenerator, NL2SQLAgent, create_database  # noqa: E402
from nl2sql.executor import QueryExecutor  # noqa: E402


@pytest.fixture(scope="session")
def conn():
    return create_database()

@pytest.fixture(scope="session")
def executor(conn):
    return QueryExecutor(conn, max_rows=200)

@pytest.fixture()
def agent(executor):
    return NL2SQLAgent(llm=MockSQLGenerator(inject_faults=False), executor=executor)

@pytest.fixture()
def agent_faulty(executor):
    # Fresh generator so faults are not spent by other tests
    return NL2SQLAgent(llm=MockSQLGenerator(inject_faults=True), executor=executor, max_repairs=2)
