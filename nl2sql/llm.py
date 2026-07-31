"""LLM abstraction + a rule-based mock that generates real SQL.

The mock matters more here than in a pure RAG project: to test a self-repair
loop you need a generator that produces *plausibly wrong* SQL, not random
text. `MockSQLGenerator` pattern-matches Chinese questions into real queries,
and deliberately reproduces two mistakes real models make:

- comparing a decimal return column against a percentage (`> 10` not `> 0.1`)
- inventing a column that does not exist

Both are then fixed by the repair loop, so the loop is genuinely exercised
offline instead of being decorative.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Protocol, runtime_checkable


@runtime_checkable
class LLM(Protocol):
    def complete(self, prompt: str, *, system: str | None = None) -> str: ...


class MockSQLGenerator:
    """Deterministic NL→SQL for the demo corpus. No network, no key."""

    def __init__(self, *, inject_faults: bool = True) -> None:
        self.inject_faults = inject_faults
        self.calls: list[str] = []
        self._seen: set[str] = set()

    def complete(self, prompt: str, *, system: str | None = None) -> str:
        self.calls.append(prompt)
        question = _extract(prompt, "QUESTION")
        error = _extract(prompt, "ERROR").strip()
        if error:
            return self._repair(question, error)
        return self._generate(question)

    # ---------------- generation ----------------

    def _generate(self, question: str) -> str:
        q = question.strip()

        if _has(q, "管理费") and _has(q, "最高", "最贵", "排序"):
            return self._sql(
                "SELECT name, code, management_fee FROM funds "
                "ORDER BY management_fee DESC LIMIT 5"
            )
        if _has(q, "风险等级") and _has(q, "R4", "R5", "高"):
            return self._sql(
                "SELECT name, code, risk_level FROM funds "
                "WHERE risk_level IN ('R4','R5') ORDER BY risk_level DESC"
            )
        if _has(q, "回撤") and _has(q, "最大", "最高"):
            return self._sql(
                "SELECT f.name, r.year, r.max_drawdown FROM annual_returns r "
                "JOIN funds f ON f.code = r.code ORDER BY r.max_drawdown DESC LIMIT 5"
            )
        if _has(q, "跑赢", "超额", "超过基准"):
            return self._sql(
                "SELECT f.name, r.year, r.net_return - r.benchmark AS excess "
                "FROM annual_returns r JOIN funds f ON f.code = r.code "
                "WHERE r.net_return > r.benchmark ORDER BY excess DESC"
            )
        if _has(q, "基金经理", "经理") and _has(q, "几只", "管理", "多少"):
            return self._sql(
                "SELECT manager, COUNT(*) AS fund_count FROM funds "
                "GROUP BY manager ORDER BY fund_count DESC"
            )
        if _has(q, "2024") and _has(q, "收益", "增长率") and _has(q, "10%", "百分之十", "超过"):
            # FAULT 1: net_return is a decimal (0.1247), not a percentage.
            if self.inject_faults and "pct" not in self._seen:
                self._seen.add("pct")
                return self._sql(
                    "SELECT f.name, r.net_return FROM annual_returns r "
                    "JOIN funds f ON f.code = r.code "
                    "WHERE r.year = 2024 AND r.net_return > 10 ORDER BY r.net_return DESC"
                )
            return self._sql(
                "SELECT f.name, r.net_return FROM annual_returns r "
                "JOIN funds f ON f.code = r.code "
                "WHERE r.year = 2024 AND r.net_return > 0.1 ORDER BY r.net_return DESC"
            )
        if _has(q, "净值") and _has(q, "走势", "历史", "变化"):
            return self._sql(
                "SELECT trade_date, nav FROM nav_history "
                "WHERE code = '519301' ORDER BY trade_date LIMIT 12"
            )
        if _has(q, "债券型", "纯债"):
            # FAULT 2: `fund_type` does not exist; the column is `category`.
            if self.inject_faults and "col" not in self._seen:
                self._seen.add("col")
                return self._sql("SELECT name, code FROM funds WHERE fund_type = '债券型'")
            return self._sql("SELECT name, code, risk_level FROM funds WHERE category = '债券型'")
        if _has(q, "成立") and _has(q, "最早", "最久", "时间"):
            return self._sql(
                "SELECT name, code, inception_date FROM funds ORDER BY inception_date LIMIT 5"
            )
        if _has(q, "几只", "多少只", "总共"):
            return self._sql("SELECT COUNT(*) AS total FROM funds")

        return "无法将该问题转换为 SQL 查询。"

    # ---------------- repair ----------------

    def _repair(self, question: str, error: str) -> str:
        lowered = error.lower()
        if "no such column" in lowered and "fund_type" in lowered:
            return self._sql("SELECT name, code, risk_level FROM funds WHERE category = '债券型'")
        if "empty" in lowered or "no rows" in lowered:
            # The percentage-vs-decimal mistake surfaces as "query returned
            # nothing", not as an error — which is why the loop checks for it.
            return self._sql(
                "SELECT f.name, r.net_return FROM annual_returns r "
                "JOIN funds f ON f.code = r.code "
                "WHERE r.year = 2024 AND r.net_return > 0.1 ORDER BY r.net_return DESC"
            )
        self._seen.update({"pct", "col"})
        return self._generate(question)

    @staticmethod
    def _sql(query: str) -> str:
        return f"```sql\n{query}\n```"


class OpenAICompatibleLLM:  # pragma: no cover - needs a live endpoint
    def __init__(self, *, model: str, base_url: str, api_key: str | None = None) -> None:
        import os

        from openai import OpenAI

        self.model = model
        self._client = OpenAI(base_url=base_url, api_key=api_key or os.getenv("LLM_API_KEY", ""))

    def complete(self, prompt: str, *, system: str | None = None) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        resp = self._client.chat.completions.create(
            model=self.model, messages=messages, temperature=0.0
        )
        return resp.choices[0].message.content or ""


def build_llm(provider: str, *, model: str, base_url: str) -> LLM:
    if provider == "mock":
        return MockSQLGenerator()
    if provider in {"openai", "qwen", "deepseek", "compatible"}:
        return OpenAICompatibleLLM(model=model, base_url=base_url)
    raise ValueError(f"unknown LLM provider: {provider!r}")


def _extract(prompt: str, label: str) -> str:
    match = re.search(rf"<{label}>(.*?)</{label}>", prompt, re.DOTALL)
    return match.group(1) if match else ""


def _has(text: str, *needles: str) -> bool:
    return any(n in text for n in needles)


def stream_text(text: str, size: int = 12) -> Iterator[str]:
    for i in range(0, len(text), size):
        yield text[i : i + size]
