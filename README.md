# Financial NL2SQL Agent — Safe SQL from Natural Language

Ask a fund database questions in plain Chinese; get back SQL that is validated
before it runs, executed read-only, and repaired automatically when the model
gets it wrong.

Built as a **LangGraph loop**: `generate → guard → execute → repair`. The loop is
the point — single-shot NL2SQL fails on most questions where the model guesses a
column name or a literal format wrong.

**Runs fully offline.** The default generator is a deterministic rule-based mock
that produces real SQL *including two mistakes real models make*, so the repair
loop is genuinely exercised with no API key. Swap in Qwen/DeepSeek with two env vars.

Data note: fund figures in `nl2sql/schema.py` are illustrative and internally
consistent. The names and codes are not real products, so don't read the numbers
as market data.

## The security model (the part that matters)

Generated SQL is **untrusted input**. The LLM's prompt contains user text, so
treating its output as trusted because "our own model wrote it" *is* the
vulnerability. Six layers, cheapest and most decisive first:

| Layer | Blocks |
|---|---|
| 1. Single statement only | Stacked queries — `SELECT 1; DROP TABLE funds` |
| 2. `SELECT`/`WITH` only | Writes, DDL, `PRAGMA`, `ATTACH` at position 0 |
| 3. Keyword denylist | Write verbs smuggled mid-statement, `load_extension`, `readfile` |
| 4. Table allowlist | `sqlite_master` and any table not explicitly permitted |
| 5. Mandatory `LIMIT` | Unbounded `SELECT *` streaming a whole table |
| 6. Read-only connection + query timeout | **Anything layers 1-5 missed** |

Layers 1-5 are regex parsing, and parsing can be wrong. Layer 6 is enforced by
SQLite itself (`file:db?mode=ro`) plus a progress-handler interrupt — that is the
layer that actually holds. The regexes are defence in depth, not the defence.

Comments are stripped *before* keyword scanning, because `SELECT 1 /* */; DROP
TABLE funds` and `SELECT 1 --\nDELETE...` both hide payloads from a naive scan.

**Unsafe SQL is never sent back for repair.** If the model emitted a write
attempt, retrying just gives an injection attempt more turns. It fails closed.

## The self-repair loop

Two failure signals, and the second is the one people forget:

| Signal | Example | How it surfaces |
|---|---|---|
| Execution error | `no such column: fund_type` | Loud — DB raises |
| **Empty result set** | `WHERE net_return > 10` on a column storing `0.1247` | **Silent** — valid SQL, zero rows |

An empty result is treated as repairable, not as success. Real trace from
`python scripts/ask.py --demo`:

```
Q: 有哪些债券型基金
  attempts: 2  rows: 1
  trace: generate -> guard:ok['added LIMIT 100'] -> execute:error(no such column: fund_type)
         -> repair#1 -> guard:ok['added LIMIT 100'] -> execute:1rows
  final SQL: SELECT name, code, risk_level FROM funds WHERE category = '债券型' LIMIT 100

Q: 2024 年收益超过 10% 的基金有哪些
  attempts: 2  rows: 2
  trace: generate -> guard:ok['added LIMIT 100'] -> execute:empty
         -> repair#1 -> guard:ok['added LIMIT 100'] -> execute:2rows
  final SQL: ... WHERE r.year = 2024 AND r.net_return > 0.1 ORDER BY r.net_return DESC
```

The loop is **bounded** (`max_repairs=2`, default 3 generations total). An
unbounded agent loop against a metered API is an incident waiting to happen —
`test_repair_loop_terminates_when_never_fixable` pins the call count at exactly 3.

## Graph

```
              ┌──────────┐
  question ──►│ generate │◄──────────── repair (bounded by max_repairs)
              └────┬─────┘                    ▲
                   │ llm error ──► END        │
                   ▼                          │
              ┌──────────┐                    │
              │  guard   │── unsafe ──► END   │  (fail closed, never repair)
              └────┬─────┘                    │
                   ▼                          │
              ┌──────────┐                    │
              │ execute  │── error/empty ─────┘
              └────┬─────┘
                   │ rows
                   ▼
                  END
```

## Quick start

```bash
pip install -e ".[dev]"

python scripts/ask.py --demo                          # full question set
python scripts/ask.py "回撤最大的基金有哪些"
python scripts/ask.py --json "哪些基金跑赢了基准"
python scripts/ask.py --no-faults "有哪些债券型基金"   # repair loop stays idle

pytest -q          # 66 tests

uvicorn nl2sql.api:app --reload
curl -s localhost:8000/ask -H 'content-type: application/json' \
  -d '{"question":"风险等级 R4 或 R5 的基金有哪些"}' | python -m json.tool
```

### Using a real model

```bash
export LLM_PROVIDER=qwen
export LLM_MODEL=qwen-plus
export LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
export LLM_API_KEY=...      # keep out of git
```

## Schema

Three tables — enough for joins, aggregation and date filtering:

- `funds` — code, name, category, risk_level, manager, inception_date, management_fee
- `nav_history` — code, trade_date, nav
- `annual_returns` — code, year, net_return, benchmark, max_drawdown

Rates and returns are stored as **decimals** (`0.1247` = +12.47%). The schema card
sent to the model says so explicitly, because without that line the model writes
`net_return > 10` and gets zero rows — which is exactly the fault the mock
reproduces and the repair loop fixes.

## API

| Endpoint | Purpose |
|---|---|
| `GET /health` | Liveness |
| `POST /ask` | SQL + rows + attempts + guard changes + trace |
| `POST /ask/stream` | SSE. SQL is emitted before results so a UI can show the query while it runs. |

## Known limitations

- **Schema fits in the prompt.** With 500 tables you need schema *retrieval*
  first — embed table/column descriptions, retrieve the relevant handful, then
  generate. Not implemented here.
- `MockSQLGenerator` is pattern matching, not a model. It covers the demo
  questions and nothing else; real coverage needs a real LLM.
- The guard is SQLite-flavoured. Postgres/MySQL need dialect-specific denylists
  (`COPY`, `INTO OUTFILE`, `dblink`).
- No auth, rate limiting or per-user row-level security. Behind a gateway only.
- Repair uses the raw DB error message. That is effective but leaks schema
  details into the prompt; a hardened version would sanitise it first.
- No result caching and no cost/token accounting.

## Layout

```
nl2sql/
  schema.py     DDL, seed data, and the schema card given to the model
  guard.py      the six-layer SQL validator
  executor.py   read-only connection, timeout interrupt, row cap
  llm.py        LLM protocol + rule-based mock with injected faults
  agent.py      the LangGraph generate/guard/execute/repair loop
  api.py        FastAPI: /ask, /ask/stream
```

## License

MIT
