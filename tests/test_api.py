from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from nl2sql.api import create_app


@pytest.fixture()
def client(agent):
    with TestClient(create_app(agent)) as c:
        yield c


def test_health(client):
    assert client.get("/health").json()["status"] == "ok"


def test_ask_returns_sql_and_rows(client):
    body = client.post("/ask", json={"question": "总共有几只基金"}).json()
    assert body["sql"].upper().startswith("SELECT")
    assert body["row_count"] == 1
    assert body["rows"][0]["total"] == 5
    assert body["error"] == ""


def test_ask_exposes_guard_changes(client):
    # This question's generated SQL carries no LIMIT, so the guard has to add
    # one and must report that it did.
    body = client.post("/ask", json={"question": "风险等级 R4 或 R5 的基金有哪些"}).json()
    assert any("added LIMIT" in change for change in body["guard_changes"])
    assert "LIMIT 100" in body["sql"]


def test_ask_reports_unsupported_question(client):
    body = client.post("/ask", json={"question": "帮我下单买入 519301"}).json()
    assert body["error"]
    assert body["row_count"] == 0


def test_ask_rejects_empty_question(client):
    assert client.post("/ask", json={"question": ""}).status_code == 422


def test_ask_rejects_oversized_question(client):
    assert client.post("/ask", json={"question": "问" * 501}).status_code == 422


def test_stream_emits_sql_before_result(client):
    with client.stream("POST", "/ask/stream", json={"question": "总共有几只基金"}) as resp:
        assert resp.status_code == 200
        body = "".join(resp.iter_text())
    assert body.index("event: sql") < body.index("event: result")
    assert "event: done" in body


def test_stream_emits_error_for_unsupported(client):
    with client.stream("POST", "/ask/stream", json={"question": "帮我转账"}) as resp:
        body = "".join(resp.iter_text())
    assert "event: error" in body
    assert "event: result" not in body


def test_response_includes_trace(client):
    body = client.post("/ask", json={"question": "总共有几只基金"}).json()
    assert any("guard:ok" in step for step in body["trace"])
