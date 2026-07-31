"""FastAPI service for the NL2SQL agent."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .agent import AgentAnswer, NL2SQLAgent
from .executor import QueryExecutor
from .llm import build_llm
from .schema import create_database


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=500)


class AskResponse(BaseModel):
    question: str
    sql: str
    columns: list[str]
    rows: list[dict[str, Any]]
    row_count: int
    attempts: int
    error: str
    guard_changes: list[str]
    trace: list[str]
    elapsed_ms: float


class AppState:
    agent: NL2SQLAgent | None = None


state = AppState()


def create_app(agent: NL2SQLAgent | None = None) -> FastAPI:
    app = FastAPI(
        title="Financial NL2SQL Agent",
        version="0.1.0",
        description=(
            "Convert natural-language questions about fund data into safe SQL, with self-repair."
        ),
    )
    if agent is not None:
        state.agent = agent

    @app.on_event("startup")
    def _startup() -> None:
        if state.agent is not None:
            return
        import os
        provider = os.getenv("LLM_PROVIDER", "mock")
        model = os.getenv("LLM_MODEL", "qwen-plus")
        base_url = os.getenv("LLM_BASE_URL", "")
        llm = build_llm(provider, model=model, base_url=base_url)
        conn = create_database()
        state.agent = NL2SQLAgent(llm=llm, executor=QueryExecutor(conn))

    def _require_agent() -> NL2SQLAgent:
        if state.agent is None:
            from fastapi import HTTPException
            raise HTTPException(status_code=503, detail="agent not ready")
        return state.agent

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok" if state.agent else "starting"}

    @app.post("/ask", response_model=AskResponse)
    def ask(request: AskRequest) -> AskResponse:
        agent = _require_agent()
        answer = agent.ask(request.question)
        d = answer.to_dict()
        return AskResponse(**d)

    @app.post("/ask/stream")
    def ask_stream(request: AskRequest) -> StreamingResponse:
        agent = _require_agent()
        return StreamingResponse(
            _sse(agent, request.question),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return app


def _sse(agent: NL2SQLAgent, question: str) -> Iterator[str]:
    def event(kind: str, payload: dict[str, Any]) -> str:
        return f"event: {kind}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"

    answer: AgentAnswer = agent.ask(question)
    if not answer.ok:
        yield event("error", {"message": answer.error, "attempts": answer.attempts})
        yield event("done", {})
        return

    yield event("sql", {"sql": answer.sql, "guard_changes": answer.guard_changes})
    yield event("result", {
        "columns": answer.columns,
        "rows": answer.rows,
        "row_count": len(answer.rows),
        "elapsed_ms": answer.elapsed_ms,
        "attempts": answer.attempts,
        "trace": answer.trace,
    })
    yield event("done", {})


app = create_app()
