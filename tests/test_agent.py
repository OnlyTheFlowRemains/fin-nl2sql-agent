from __future__ import annotations
import pytest
from nl2sql import MockSQLGenerator, NL2SQLAgent
from nl2sql.schema import table_names


def test_tables_seeded(conn):
    assert {"funds", "nav_history", "annual_returns"} <= table_names(conn)


def test_funds_count(executor):
    result = executor.run("SELECT COUNT(*) AS n FROM funds")
    assert result.rows[0]["n"] == 5


def test_fee_ranking_question(agent):
    answer = agent.ask("哪些基金的管理费最高，排个序")
    assert answer.ok
    assert answer.attempts == 1
    assert answer.row_count >= 1
    assert "management_fee" in answer.columns


def test_high_risk_filter(agent):
    answer = agent.ask("风险等级 R4 或 R5 的基金有哪些")
    assert answer.ok
    codes = [r["code"] for r in answer.rows]
    assert "519301" in codes or "519955" in codes


def test_max_drawdown_query(agent):
    answer = agent.ask("回撤最大的基金有哪些")
    assert answer.ok
    assert "max_drawdown" in answer.columns


def test_beat_benchmark_query(agent):
    answer = agent.ask("哪些基金跑赢了基准")
    assert answer.ok
    assert answer.row_count > 0


def test_fund_count_question(agent):
    answer = agent.ask("总共有几只基金")
    assert answer.ok
    assert answer.rows[0]["total"] == 5


def test_manager_breakdown(agent):
    answer = agent.ask("基金经理各管几只基金")
    assert answer.ok
    assert "fund_count" in answer.columns


def test_guard_limit_added(agent):
    answer = agent.ask("管理费最高的基金排序")
    assert answer.ok
    # Guard always injects LIMIT, should be visible in the final SQL
    assert "LIMIT" in answer.sql.upper()


def test_repair_fixes_wrong_column_name(agent_faulty):
    """Column name fault: fund_type → category.
    The mock injects this bug once; the repair loop must catch and fix it.
    """
    answer = agent_faulty.ask("有哪些债券型基金")
    assert answer.ok, f"error={answer.error} trace={answer.trace}"
    assert answer.attempts >= 2, "repair loop must have fired"
    assert answer.row_count >= 1
    assert "repair#" in " ".join(answer.trace)


def test_repair_fixes_percentage_vs_decimal(agent_faulty):
    """Semantic fault: net_return > 10 instead of > 0.1.
    The mock injects this once; the empty-result repair must fix it.
    """
    answer = agent_faulty.ask("2024 年收益超过 10% 的基金有哪些")
    assert answer.ok, f"error={answer.error} trace={answer.trace}"
    assert answer.attempts >= 2
    assert answer.row_count >= 1
    assert "0.1" in answer.sql


def test_unsupported_question_is_graceful(agent):
    answer = agent.ask("帮我下单买入 519301")
    assert not answer.ok
    assert "unsupported" in answer.error
    assert answer.row_count == 0


class _AlwaysBrokenLLM:
    """Never produces working SQL. Used to prove the loop terminates."""

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, prompt: str, *, system: str | None = None) -> str:
        self.calls += 1
        return "```sql\nSELECT missing_col FROM funds\n```"


def test_repair_loop_terminates_when_never_fixable(executor):
    """An unbounded agent loop against a paid API is an incident.
    max_repairs=2 means at most 3 generations, then it gives up cleanly."""
    llm = _AlwaysBrokenLLM()
    agent = NL2SQLAgent(llm=llm, executor=executor, max_repairs=2)
    answer = agent.ask("查一个不存在的字段")
    assert not answer.ok
    assert "no such column" in answer.error
    assert llm.calls == 3, f"expected 1 generate + 2 repairs, got {llm.calls}"
    assert answer.attempts == 3


def test_max_repairs_zero_disables_the_loop(executor):
    llm = _AlwaysBrokenLLM()
    agent = NL2SQLAgent(llm=llm, executor=executor, max_repairs=0)
    answer = agent.ask("查一个不存在的字段")
    assert not answer.ok
    assert llm.calls == 1


def test_unsafe_sql_is_not_sent_back_for_repair(executor):
    """Generated SQL that tries to write must fail closed, not enter a repair
    loop — retrying an injection attempt just gives the attacker more turns."""

    class WriterLLM:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, prompt: str, *, system: str | None = None) -> str:
            self.calls += 1
            return "```sql\nSELECT * FROM funds WHERE 1=(DROP TABLE funds)\n```"

    llm = WriterLLM()
    agent = NL2SQLAgent(llm=llm, executor=executor, max_repairs=2)
    answer = agent.ask("删掉所有基金")
    assert not answer.ok
    assert "unsafe-sql" in answer.error
    assert llm.calls == 1, "must not retry unsafe SQL"


def test_llm_failure_degrades_gracefully(executor):
    class DeadLLM:
        def complete(self, prompt: str, *, system: str | None = None) -> str:
            raise TimeoutError("provider down")

    agent = NL2SQLAgent(llm=DeadLLM(), executor=executor)
    answer = agent.ask("总共有几只基金")
    assert not answer.ok
    assert "llm-error: TimeoutError" in answer.error


def test_trace_records_generate_guard_execute(agent):
    answer = agent.ask("总共有几只基金")
    joined = " ".join(answer.trace)
    assert "generate" in joined
    assert "guard:ok" in joined
    assert "execute:" in joined
