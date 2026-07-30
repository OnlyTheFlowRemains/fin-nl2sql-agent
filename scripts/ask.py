"""CLI for the NL2SQL agent.

    python scripts/ask.py "2024 年收益超过 10% 的基金有哪些"
    python scripts/ask.py --demo          # run the whole demo question set
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from nl2sql import MockSQLGenerator, NL2SQLAgent, build_llm, create_database  # noqa: E402
from nl2sql.executor import QueryExecutor  # noqa: E402

DEMO_QUESTIONS = [
    "总共有几只基金",
    "哪些基金的管理费最高，排个序",
    "风险等级 R4 或 R5 的基金有哪些",
    "有哪些债券型基金",
    "2024 年收益超过 10% 的基金有哪些",
    "哪些基金跑赢了基准",
    "回撤最大的基金有哪些",
    "基金经理各管几只基金",
    "帮我下单买入 519301",
]


def _build_agent(*, faults: bool) -> NL2SQLAgent:
    provider = os.getenv("LLM_PROVIDER", "mock")
    if provider == "mock":
        llm = MockSQLGenerator(inject_faults=faults)
    else:
        llm = build_llm(
            provider,
            model=os.getenv("LLM_MODEL", "qwen-plus"),
            base_url=os.getenv("LLM_BASE_URL", ""),
        )
    return NL2SQLAgent(llm=llm, executor=QueryExecutor(create_database()))


def _print(answer) -> None:
    print(f"\nQ: {answer.question}")
    if not answer.ok:
        print(f"  ✗ {answer.error}")
        print(f"  trace: {' -> '.join(answer.trace)}")
        return
    print(f"  SQL: {answer.sql}")
    if answer.guard_changes:
        print(f"  guard: {', '.join(answer.guard_changes)}")
    print(f"  attempts: {answer.attempts}  rows: {answer.row_count}  {answer.elapsed_ms:.1f}ms")
    if answer.rows:
        print(f"  columns: {', '.join(answer.columns)}")
        for row in answer.rows[:5]:
            print(f"    {row}")
        if answer.row_count > 5:
            print(f"    ... {answer.row_count - 5} more")
    print(f"  trace: {' -> '.join(answer.trace)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ask the fund database in natural language.")
    parser.add_argument("question", nargs="?", help="natural-language question")
    parser.add_argument("--demo", action="store_true", help="run the demo question set")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument(
        "--no-faults",
        action="store_true",
        help="disable the injected model mistakes (repair loop will not fire)",
    )
    args = parser.parse_args()

    if not args.demo and not args.question:
        parser.error("provide a question or --demo")

    agent = _build_agent(faults=not args.no_faults)

    if args.demo:
        for question in DEMO_QUESTIONS:
            _print(agent.ask(question))
        return 0

    answer = agent.ask(args.question)
    if args.json:
        print(json.dumps(answer.to_dict(), ensure_ascii=False, indent=2))
    else:
        _print(answer)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
