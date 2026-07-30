"""The NL2SQL agent: generate → guard → execute → repair, as a LangGraph loop.

The interesting part is the loop, not the generation. A single-shot NL2SQL
system fails on roughly every question that needs a column the model guessed
wrong. Feeding the database's own error message back and retrying fixes most of
those, and it is the difference between a demo and something usable.

Two failure signals are handled, and the second is the one people forget:

- an **error** (`no such column: fund_type`) — loud, easy
- an **empty result set** — silent. Usually a wrong literal (`> 10` against a
  decimal column). Treated as a repairable outcome, not as success.

The loop is bounded (`max_repairs`) because an unbounded agent loop against a
paid API is an incident waiting to happen.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TypedDict

from langgraph.graph import END, StateGraph

from .executor import QueryError, QueryExecutor, QueryResult
from .guard import GuardResult, UnsafeSQLError, extract_sql, validate
from .llm import LLM
from .schema import SCHEMA_PROMPT

GENERATE_PROMPT = """你是一个 SQL 生成助手。根据数据库结构，把用户问题转换成一条 SQLite 查询。

规则：
1. 只能生成 SELECT 查询，不得包含任何写操作。
2. 只输出 SQL，用 ```sql 代码块包裹，不要解释。
3. 收益率、费率、回撤字段都是小数存储，写百分比条件要换算（10% → 0.1）。
4. 无法用给定表回答时，回答"无法将该问题转换为 SQL 查询。"

<SCHEMA>
{schema}
</SCHEMA>

<QUESTION>
{question}
</QUESTION>
"""

REPAIR_PROMPT = """你之前生成的 SQL 执行失败或返回空结果，请修正。

<SCHEMA>
{schema}
</SCHEMA>

<QUESTION>
{question}
</QUESTION>

<PREVIOUS_SQL>
{sql}
</PREVIOUS_SQL>

<ERROR>
{error}
</ERROR>

只输出修正后的 SQL，用 ```sql 代码块包裹。
"""


class AgentState(TypedDict, total=False):
    question: str
    sql: str
    raw_sql: str
    error: str
    attempts: int
    result: QueryResult | None
    guard_changes: list[str]
    trace: list[str]
    rejected: bool


@dataclass
class AgentAnswer:
    question: str
    sql: str = ""
    columns: list[str] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    attempts: int = 0
    error: str = ""
    guard_changes: list[str] = field(default_factory=list)
    trace: list[str] = field(default_factory=list)
    elapsed_ms: float = 0.0

    @property
    def ok(self) -> bool:
        return not self.error and bool(self.sql)

    @property
    def row_count(self) -> int:
        return len(self.rows)

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "sql": self.sql,
            "columns": self.columns,
            "rows": self.rows,
            "row_count": len(self.rows),
            "attempts": self.attempts,
            "error": self.error,
            "guard_changes": self.guard_changes,
            "trace": self.trace,
            "elapsed_ms": round(self.elapsed_ms, 2),
        }


class NL2SQLAgent:
    def __init__(
        self,
        *,
        llm: LLM,
        executor: QueryExecutor,
        max_repairs: int = 2,
        schema_prompt: str = SCHEMA_PROMPT,
    ) -> None:
        self.llm = llm
        self.executor = executor
        self.max_repairs = max_repairs
        self.schema_prompt = schema_prompt
        self._graph = self._compile()

    # ---------------- nodes ----------------

    def _node_generate(self, state: AgentState) -> AgentState:
        attempts = state.get("attempts", 0)
        previous_error = state.get("error", "")
        if previous_error and attempts:
            prompt = REPAIR_PROMPT.format(
                schema=self.schema_prompt,
                question=state["question"],
                sql=state.get("sql", ""),
                error=previous_error,
            )
            label = f"repair#{attempts}"
        else:
            prompt = GENERATE_PROMPT.format(
                schema=self.schema_prompt, question=state["question"]
            )
            label = "generate"

        try:
            raw = self.llm.complete(prompt)
        except Exception as exc:
            return {
                "error": f"llm-error: {type(exc).__name__}",
                "attempts": attempts + 1,
                "rejected": True,
                "trace": [*state.get("trace", []), f"{label}:llm-failed"],
            }

        return {
            "raw_sql": raw,
            "sql": extract_sql(raw),
            "attempts": attempts + 1,
            "error": "",
            "trace": [*state.get("trace", []), label],
        }

    def _node_guard(self, state: AgentState) -> AgentState:
        sql = state.get("sql", "")
        if "无法将该问题转换" in sql or not sql.strip():
            return {
                "error": "unsupported-question",
                "rejected": True,
                "trace": [*state.get("trace", []), "guard:unsupported"],
            }
        try:
            guarded: GuardResult = validate(sql)
        except UnsafeSQLError as exc:
            # Do NOT feed this back to the model for repair: if generated SQL
            # tried to write or read internal tables, retrying invites a
            # prompt-injection loop. Fail closed instead.
            return {
                "error": f"unsafe-sql: {exc}",
                "rejected": True,
                "trace": [*state.get("trace", []), f"guard:rejected({exc})"],
            }
        return {
            "sql": guarded.sql,
            "guard_changes": [*state.get("guard_changes", []), *guarded.changes],
            "trace": [*state.get("trace", []), f"guard:ok{guarded.changes or ''}"],
        }

    def _node_execute(self, state: AgentState) -> AgentState:
        try:
            result = self.executor.run(state["sql"])
        except QueryError as exc:
            return {
                "error": str(exc),
                "result": None,
                "trace": [*state.get("trace", []), f"execute:error({exc})"],
            }
        if result.row_count == 0:
            # Silent failure: syntactically fine, semantically wrong. Give the
            # model a chance to fix its literals before reporting "no data".
            return {
                "result": result,
                "error": "query returned no rows (empty result) — check literals and filters",
                "trace": [*state.get("trace", []), "execute:empty"],
            }
        return {
            "result": result,
            "error": "",
            "trace": [*state.get("trace", []), f"execute:{result.row_count}rows"],
        }

    # ---------------- edges ----------------

    def _route_after_guard(self, state: AgentState) -> str:
        return "end" if state.get("rejected") else "execute"

    def _route_after_execute(self, state: AgentState) -> str:
        if not state.get("error"):
            return "end"
        if state.get("attempts", 0) > self.max_repairs:
            return "end"
        return "generate"

    def _compile(self):
        graph = StateGraph(AgentState)
        graph.add_node("generate", self._node_generate)
        graph.add_node("guard", self._node_guard)
        graph.add_node("execute", self._node_execute)
        graph.set_entry_point("generate")
        graph.add_conditional_edges(
            "generate",
            lambda s: "end" if s.get("rejected") else "guard",
            {"guard": "guard", "end": END},
        )
        graph.add_conditional_edges(
            "guard", self._route_after_guard, {"execute": "execute", "end": END}
        )
        graph.add_conditional_edges(
            "execute", self._route_after_execute, {"generate": "generate", "end": END}
        )
        return graph.compile()

    # ---------------- public API ----------------

    def ask(self, question: str) -> AgentAnswer:
        final: AgentState = self._graph.invoke(
            {"question": question, "attempts": 0, "trace": []},
            # Guard against a graph-level cycle in addition to max_repairs.
            {"recursion_limit": 4 + self.max_repairs * 3},
        )
        result = final.get("result")
        return AgentAnswer(
            question=question,
            sql=final.get("sql", ""),
            columns=result.columns if result else [],
            rows=result.rows if result else [],
            attempts=final.get("attempts", 0),
            error=final.get("error", ""),
            guard_changes=final.get("guard_changes", []),
            trace=final.get("trace", []),
            elapsed_ms=result.elapsed_ms if result else 0.0,
        )
