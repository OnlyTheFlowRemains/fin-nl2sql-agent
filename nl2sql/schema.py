"""Database schema, seed data, and the schema description handed to the LLM.

Deliberately small: three tables is enough to exercise joins, aggregation and
date filtering, and a compact schema keeps the prompt cheap. Real deployments
need schema *retrieval* (pick the relevant 5 tables out of 500) — see
docs/01-架构讲解.md for why that is the first thing to add at scale.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS funds (
    code            TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    category        TEXT NOT NULL,   -- 股票型 / 债券型 / 混合型 / 货币型
    risk_level      TEXT NOT NULL,   -- R1..R5
    manager         TEXT NOT NULL,
    inception_date  TEXT NOT NULL,   -- YYYY-MM-DD
    management_fee  REAL NOT NULL    -- annual rate, e.g. 0.005 = 0.5%
);

CREATE TABLE IF NOT EXISTS nav_history (
    code       TEXT NOT NULL,
    trade_date TEXT NOT NULL,        -- YYYY-MM-DD
    nav        REAL NOT NULL,
    PRIMARY KEY (code, trade_date),
    FOREIGN KEY (code) REFERENCES funds(code)
);

CREATE TABLE IF NOT EXISTS annual_returns (
    code       TEXT NOT NULL,
    year       INTEGER NOT NULL,
    net_return REAL NOT NULL,        -- 0.1247 = +12.47%
    benchmark  REAL NOT NULL,
    max_drawdown REAL NOT NULL,      -- 0.1473 = 14.73%
    PRIMARY KEY (code, year),
    FOREIGN KEY (code) REFERENCES funds(code)
);

CREATE INDEX IF NOT EXISTS idx_nav_date ON nav_history(trade_date);
CREATE INDEX IF NOT EXISTS idx_returns_year ON annual_returns(year);
"""

# Schema card given to the model. Column comments matter more than you would
# expect: without "0.1247 = +12.47%" the model emits `net_return > 12` and
# silently returns nothing.
SCHEMA_PROMPT = """数据库为 SQLite，共 3 张表：

funds（基金基础信息）
  code            TEXT  基金代码，主键，如 '519301'
  name            TEXT  基金名称
  category        TEXT  类型，取值：股票型 / 债券型 / 混合型 / 货币型
  risk_level      TEXT  风险等级，取值：R1 R2 R3 R4 R5
  manager         TEXT  基金经理姓名
  inception_date  TEXT  成立日期，格式 'YYYY-MM-DD'
  management_fee  REAL  管理费年费率，小数存储，0.005 表示 0.5%

nav_history（净值历史）
  code        TEXT  基金代码，关联 funds.code
  trade_date  TEXT  交易日，格式 'YYYY-MM-DD'
  nav         REAL  单位净值

annual_returns（年度业绩）
  code          TEXT     基金代码，关联 funds.code
  year          INTEGER  年份，如 2024
  net_return    REAL     年度净值增长率，小数存储，0.1247 表示 +12.47%
  benchmark     REAL     同期基准收益率，小数存储
  max_drawdown  REAL     年内最大回撤，小数存储，0.1473 表示 14.73%

注意：
- 所有收益率/费率字段都是**小数**，不是百分数。写"收益超过 10%"应为 net_return > 0.1。
- 日期是 TEXT，用字符串比较，如 trade_date >= '2024-01-01'。
- SQLite 没有 TOP，用 LIMIT。
"""

SEED_FUNDS = [
    ("519301", "泓远沪深300增强ETF", "股票型", "R4", "陈知远", "2019-03-12", 0.0050),
    ("519502", "泓远稳健纯债债券型基金", "债券型", "R2", "林静仪", "2020-07-08", 0.0030),
    ("519707", "泓远均衡配置混合型基金", "混合型", "R3", "陈知远", "2018-11-20", 0.0120),
    ("519880", "泓远货币市场基金", "货币型", "R1", "周牧原", "2017-05-04", 0.0025),
    ("519955", "泓远科技创新股票型基金", "股票型", "R5", "苏晚宁", "2021-09-15", 0.0150),
]

SEED_RETURNS = [
    ("519301", 2022, -0.1924, -0.2163, 0.2451),
    ("519301", 2023, -0.0861, -0.1138, 0.1682),
    ("519301", 2024, 0.1247, 0.1032, 0.1473),
    ("519502", 2022, 0.0215, 0.0198, 0.0132),
    ("519502", 2023, 0.0372, 0.0341, 0.0108),
    ("519502", 2024, 0.0436, 0.0398, 0.0112),
    ("519707", 2022, -0.1103, -0.1284, 0.1875),
    ("519707", 2023, -0.0247, -0.0518, 0.1024),
    ("519707", 2024, 0.0891, 0.0764, 0.0967),
    ("519880", 2022, 0.0187, 0.0165, 0.0000),
    ("519880", 2023, 0.0203, 0.0181, 0.0000),
    ("519880", 2024, 0.0174, 0.0158, 0.0000),
    ("519955", 2022, -0.3218, -0.2874, 0.4102),
    ("519955", 2023, 0.0524, -0.0338, 0.2761),
    ("519955", 2024, 0.2863, 0.1032, 0.2247),
]


def _seed_navs() -> list[tuple[str, str, float]]:
    """Deterministic pseudo-NAV series: 12 month-end points per fund for 2024."""
    rows: list[tuple[str, str, float]] = []
    base = {"519301": 1.82, "519502": 1.24, "519707": 1.56, "519880": 1.00, "519955": 0.94}
    for code, start in base.items():
        nav = start
        for month in range(1, 13):
            # deterministic wobble, no RNG so tests are stable
            nav = round(nav * (1.0 + ((month * 7 + hash(code) % 5) % 11 - 5) / 500.0), 4)
            rows.append((code, f"2024-{month:02d}-28", nav))
    return rows


def create_database(path: str | Path = ":memory:") -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA_SQL)
    conn.executemany("INSERT OR REPLACE INTO funds VALUES (?,?,?,?,?,?,?)", SEED_FUNDS)
    conn.executemany("INSERT OR REPLACE INTO annual_returns VALUES (?,?,?,?,?)", SEED_RETURNS)
    conn.executemany("INSERT OR REPLACE INTO nav_history VALUES (?,?,?)", _seed_navs())
    conn.commit()
    return conn


def table_names(conn: sqlite3.Connection) -> set[str]:
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    return {row["name"] for row in rows}
