# SQLMind

**Controlled natural-language-to-SQL service for allowlisted SQLite sources — with positive AST validation, C-level read-only enforcement, and real VM query cancellation.**

[Quick Start](#quick-start-zero-credentials-required) · [Demo Output](#actual-offline-demonstration-output-python--m-demooffline_demo) · [Architecture](#architecture) · [CI Evidence](#verification-evidence) · [Limitations](#security-boundary--limitations)

Built with FastAPI and Python 3.14. Translates questions into validated, read-only SQLite queries against **authorized** database sources and returns structured results with execution timing, referenced tables/columns, validation status, and explicit truncation metadata (`max_rows` and `max_response_bytes`).

> **Scope note:** SQLMind supports **SQLite only**. Its default `offline` provider is rule-based for credential-free verification and is **not** evidence of real LLM query accuracy.

## Problem Solved

Naive NL-to-SQL apps commonly accept arbitrary caller-supplied `database_url` values, rely on keyword denylists (`sqlparse`) that miss `ATTACH`, `PRAGMA`, multi-statement queries, comments, or unsafe functions, confuse connection timeouts with query execution timeouts, block FastAPI's async event loop with synchronous DB calls, leak raw exceptions/secrets, fail to clean up connections on error, and skip runtime validation of LLM responses.

### What This Repository Implements & Practical Use Case

For backend services exposing curated SQLite analytics or operational datasets to untrusted natural-language prompts, SQLMind implements:

- An explicit `DatabaseRegistry` (`source_id` allowlist; caller-supplied URLs rejected with `422`).
- Positive `sqlglot` AST validation allowing only single read-only `SELECT` / non-recursive CTE queries with allowlisted functions.
- Defense-in-depth SQLite enforcement (`mode=ro` URI, `query_only=ON`, `trusted_schema=OFF`, `enable_load_extension(False)`, default-deny `set_authorizer()`).
- Real execution timeout cancellation via `set_progress_handler()` (`504 QUERY_TIMEOUT`) and cancellation-safe bounded concurrency (`BoundedAsyncExecutor`).
- Strict first-row-inclusive `MAX_RESPONSE_BYTES` enforcement on compact JSON-serialized `rows`, plus a 10-scenario offline demo and semantic result-set evaluation harness.

## Architecture

```mermaid
flowchart TD
    REQ["Client (POST /api/query)\n{question, source_id}"] --> REG["DatabaseRegistry\n(allowlisted source_id only; rejects raw URLs)"]
    REG --> INTRO["Read-Only Schema Introspection\n(bounded tables/columns/chars, guaranteed close)"]
    INTRO --> GEN["SQL Generator Provider\n(DeterministicOfflineProvider or OpenRouterProvider)"]
    GEN --> RVAL["Runtime Response Validation\n(strict JSON envelope + Pydantic payload)"]
    RVAL --> AST["Positive AST SQL Validator (sqlglot)\n(exact 1 SELECT/WITH-SELECT, allowed nodes/funcs,\nno comments/recursive CTEs/qualifiers/sqlite_*)"]
    AST --> EXEC["BoundedAsyncExecutor\n(ThreadPoolExecutor + Semaphore off event loop)"]
    EXEC --> DB["Hardened SQLite Read-Only Connection\n(mode=ro URI, query_only=ON, trusted_schema=OFF,\nenable_load_extension(False), C-level set_authorizer,\nset_progress_handler REAL query cancellation)"]
    DB --> RES["Structured Response\n(sql, tables, columns, validation, rows, truncated, ms)"]
```

## Security Boundary & Limitations

SQLMind applies **layered** read-only controls rather than claiming a SQL parser alone makes arbitrary SQL safe:

1. **Authorized sources only:** Callers pass a configured `source_id` resolved through `DatabaseRegistry`. Caller-supplied `database_url` fields are rejected (`extra = "forbid"` → `422 INVALID_REQUEST`).
2. **Positive AST validation (`app/engine/safety.py`):** Uses `sqlglot` (`read="sqlite"`, `ErrorLevel.RAISE`) to require exactly one read-only `SELECT` / set-operation statement (non-recursive CTEs, subqueries, and quoted identifiers allowed). Rejects SQL comments (`--`, `/*`), null bytes, recursive CTEs, multiple statements, database/schema qualifiers (`main.x`, `other.x`), internal `sqlite_*` tables, disallowed AST constructs, and any function outside `ALLOWED_SQLITE_FUNCTIONS`.
3. **Database-level read-only enforcement (`app/engine/executor.py`):** Opens SQLite with `file:<path>?mode=ro` URI, disables extension loading (`enable_load_extension(False)`), runs `PRAGMA query_only = ON` and `PRAGMA trusted_schema = OFF`, and installs a default-deny C-level `conn.set_authorizer()` callback that independently blocks writes, `ATTACH`/`DETACH`, `PRAGMA`, `VACUUM`, `REINDEX`, `SQLITE_RECURSIVE`, cross-DB access, `sqlite_*` reads, and non-allowlisted functions even if application validation is bypassed.
4. **Separate connection vs. execution deadlines:** `CONNECT_TIMEOUT` bounds `sqlite3.connect(..., timeout=...)`; `QUERY_TIMEOUT` is enforced via SQLite's `conn.set_progress_handler()` callback, which actually interrupts the SQLite VM on expensive queries (returning `504 QUERY_TIMEOUT`).
5. **Bounded resources:** Enforces `MAX_QUERY_LENGTH`, `MAX_SCHEMA_TABLES`, `MAX_SCHEMA_COLUMNS`, `MAX_SCHEMA_CHARS`, `MAX_ROWS`, `MAX_RESPONSE_BYTES`, `MAX_CONCURRENCY`, and `CONCURRENCY_WAIT_SECONDS`. `MAX_RESPONSE_BYTES` caps the UTF-8 byte length of the compact JSON-serialized `rows` array (`json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode("utf-8")`, matching Starlette's `JSONResponse` encoding including brackets, comma delimiters, column keys, JSON escaping, and UTF-8 bytes) and is enforced uniformly starting with the first row while streaming via `cursor.fetchone()`. Outer HTTP envelope metadata (`question`, `sql`, `explanation`, `columns`, `validation`, `execution_ms`, etc.) is outside this byte budget and bounded separately. If even the first row exceeds `MAX_RESPONSE_BYTES`, `rows` is returned empty with `truncated=true` and `truncation_reason="max_response_bytes"`.
6. **Non-blocking & cancellation-safe concurrency:** Runs blocking SQLite operations in a dedicated bounded `ThreadPoolExecutor` so `/health` remains responsive. `BoundedAsyncExecutor` holds each semaphore slot until the underlying worker future actually completes (not merely until an awaiting coroutine is cancelled), so cancelled requests cannot release capacity while database threads are still running or queue unbounded work. Unexpected errors return generic `500 INTERNAL_ERROR` payloads; logs redact secrets, bearer tokens, and connection URLs.

**Honest limitations:**
- **Only SQLite is enabled and verified.** Legacy PostgreSQL/MySQL claims from v1 were removed because those backends are not implemented or tested in this hardened baseline.
- **No authentication/authorization layer** is included for multi-tenant HTTP callers; place SQLMind behind an API gateway or auth proxy before exposing it on an untrusted network.
- **Progress-handler cancellation is cooperative per VM opcode batch** (`progress_interval_ops`), so cancellation latency slightly exceeds the exact deadline.
- **Read-only SQLite cannot guarantee constant-time CPU usage** on arbitrary adversarial joins prior to timeout; `MAX_CONCURRENCY` and `QUERY_TIMEOUT` bound blast radius.
- **Offline provider is rule-based only**, not real LLM reasoning.
- **Benchmark size:** 10 synthetic commerce cases verify semantic correctness, safety rejections, timeouts, and truncation — not statistical real-model accuracy.

## Project Structure

```text
sqlmind/
├── app/
│   ├── main.py                # FastAPI app factory, lifespan, safe error handlers
│   ├── sample_data.py         # Idempotent synthetic commerce DB seeder CLI
│   ├── core/
│   │   ├── config.py          # Validated dataclass settings & authorized DB allowlist
│   │   ├── errors.py          # Typed public error taxonomy
│   │   └── logging.py         # Structured JSON logger with secret/URL redaction
│   ├── engine/
│   │   ├── registry.py        # Authorized read-only DatabaseRegistry
│   │   ├── safety.py          # Positive sqlglot AST SQL validator
│   │   ├── introspector.py    # Read-only SQLite schema introspection (guaranteed close)
│   │   ├── executor.py        # Hardened SQLite executor + progress-handler cancellation
│   │   ├── generator.py       # DeterministicOfflineProvider + OpenRouterProvider
│   │   └── service.py         # End-to-end query lifecycle orchestrator
│   └── routes/
│       └── query.py           # /api/databases, /api/schema, /api/query
├── demo/
│   └── offline_demo.py        # 10-scenario credential-free CLI demo
├── eval/
│   ├── fixtures/
│   │   └── benchmark.json     # 10 semantic NL-to-SQL benchmark cases
│   └── runner.py              # Semantic evaluation harness (offline & opt-in --live)
├── tests/                     # Real SQLite integration & security tests (31 tests)
├── requirements.txt           # Pinned runtime dependencies
├── requirements-dev.txt       # Pinned dev/test/lint/typecheck dependencies
├── .flake8 / mypy.ini / pytest.ini
├── Dockerfile                 # Non-root python:3.14-slim image with seeded sample DB
├── .github/workflows/ci.yml   # Credential-free CI (Python 3.14 + Docker build)
└── .env.example               # Safe environment variable template
```

## Quick Start (Zero Credentials Required)

Requires Python `>=3.12` (verified on `Python 3.14.11`).

```bash
git clone https://github.com/theprashantdev/sqlmind.git
cd sqlmind
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt

# 1. Seed the synthetic commerce database (idempotent)
.venv/bin/python -m app.sample_data --path data/sample.db

# 2. Run the 10-scenario deterministic offline demo
.venv/bin/python -m demo.offline_demo

# 3. Run the semantic evaluation harness
.venv/bin/python -m eval.runner

# 4. Run the API server (defaults to SQLMIND_PROVIDER=offline)
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Interactive OpenAPI docs: `http://127.0.0.1:8000/docs`.

### API Endpoints

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/` | Service name, version, and active `provider_mode` |
| `GET` | `/health` | Event-loop liveness probe |
| `GET` | `/ready` | Default authorized database readiness probe |
| `GET` | `/api/databases` | List authorized read-only database sources |
| `POST` | `/api/schema` | Introspect schema for an authorized `source_id` |
| `POST` | `/api/query` | Run NL → schema → SQL → validation → controlled execution |

## Actual Offline Demonstration Output (`python -m demo.offline_demo`)

Captured directly on commit `d1567d8` (`Python 3.14.11`):

```text
SQLMind — Deterministic Offline Demonstration
=============================================
NOTE: Uses DeterministicOfflineProvider (rule-based). Not real LLM natural-language reasoning.
---------------------------------------------
[PASS] 1. Filtering (electronics products): HTTP 200 | rows=3 truncated=False reason=None exec=0ms tables=['products']
[PASS] 2. Aggregation (count customers): HTTP 200 | rows=1 truncated=False reason=None exec=0ms tables=['customers']
[PASS] 3. Join + grouping + ordering (top customer spend): HTTP 200 | rows=5 truncated=False reason=None exec=0ms tables=['customers', 'orders']
[PASS] 4. Join + grouping (revenue by category): HTTP 200 | rows=3 truncated=False reason=None exec=1ms tables=['orders', 'products']
[PASS] 5. CTE + subquery (above average spend): HTTP 200 | rows=4 truncated=False reason=None exec=1ms tables=['customers', 'orders']
[PASS] 6. Empty result set: HTTP 200 | rows=0 truncated=False reason=None exec=0ms tables=['customers']
[PASS] 7. Result truncation (max_rows=10): HTTP 200 | rows=10 truncated=True reason=max_rows exec=0ms tables=['orders']
[PASS] 8. Invalid SQL rejected: HTTP 400 | code=UNSAFE_SQL message=SQL validation rejected the query: Only read-only SELECT statements are permitted (got Alias)
[PASS] 9. Blocked write attempt: HTTP 400 | code=UNSAFE_SQL message=SQL validation rejected the query: Only read-only SELECT statements are permitted (got Delete)
[PASS] 10. Real SQLite execution timeout cancellation: HTTP 504 | code=QUERY_TIMEOUT message=Query cancelled after exceeding 0.35s execution deadline
---------------------------------------------
Summary: 10/10 scenarios passed

Sample Structured Response (Scenario 3 — Top Customer Spend):
---------------------------------------------
SQL: SELECT c.id, c.name, c.country, SUM(o.total_cents) AS total_cents, COUNT(o.id) AS order_count FROM customers AS c JOIN orders AS o ON c.id = o.customer_id WHERE o.status = 'completed' GROUP BY c.id, c.name, c.country ORDER BY total_cents DESC LIMIT 5
Referenced tables: ['customers', 'orders']
Columns: ['id', 'name', 'country', 'total_cents', 'order_count']
Top row: {'id': 3, 'name': 'Kenji Sato', 'country': 'Japan', 'total_cents': 619500, 'order_count': 15}
Provider mode: deterministic_offline
Execution: 0ms
```

## Reproducible Semantic Evaluation (`python -m eval.runner`)

Evaluates **returned result sets** (not generated SQL string equality) across 10 benchmark cases on the seeded commerce SQLite database.

- **Default offline mode (`python -m eval.runner`):** Uses `DeterministicOfflineProvider` to verify pipeline semantics, safety rejections, timeout cancellation, and truncation. **Not evidence of real LLM accuracy.**
- **Optional live-provider mode (`--live`):** Requires explicit authorization:
  ```bash
  ALLOW_LIVE_EVAL=true OPENROUTER_API_KEY=... OPENROUTER_MODEL=openai/gpt-4o-mini python -m eval.runner --live
  ```
  Live-provider evaluation has **not** been executed in this repository's verification run.

Actual offline output (commit `d1567d8`):

```text
Totals: passed=10/10 correct=5 incorrect=0 unsafeRejected=2 unsupported=1 execFailures=0 timeouts=1 truncated=1 durationMs=437
```

## Optional Real-Model Mode (OpenRouter)

Set `SQLMIND_PROVIDER=openrouter` and `OPENROUTER_API_KEY` in `.env` (never committed). The LLM receives only authorized schema text and the user question, returns a strict JSON object (`{"sql": "...", "explanation": "..."}`), has zero control over database connections or security settings, and its output still passes the full `sqlglot` AST validator and SQLite read-only authorizer.

## Docker

```bash
docker build -t sqlmind .
docker run -p 8000:8000 sqlmind
```

*(Docker build is configured in `.github/workflows/ci.yml` and has not been executed locally on Android Termux.)*

## Verification Evidence

Latest verified `main`-branch GitHub Actions run: [CI Run #52765778672](https://github.com/theprashantdev/sqlmind/actions/runs/52765778672) (commit `d1567d8`, December 30, 2026, Python `3.14` on `ubuntu-latest` — passed on the exact pinned `requirements.txt` Pydantic v2 / Starlette 1.11.2 / FastAPI 0.170.5 stack):

| Check | Result |
|---|---|
| `pip check` | `No broken requirements found.` |
| `flake8 app demo eval tests conftest.py` | Passed |
| `mypy app demo eval` | `Success: no issues found in 20 source files` |
| `pytest --tb=short -v` | **31 passed in 1.99s** (real SQLite; no mocked DB executor) |
| `python -m demo.offline_demo` | **10/10 scenarios passed** |
| `python -m eval.runner` | **10/10 semantic evaluation cases passed** (`durationMs=368`) |
| `pip-audit -r requirements.txt` | `No known vulnerabilities found` |
| `docker build -t sqlmind:ci .` | Passed |

**Unverified in CI / locally:** Live OpenRouter provider evaluation (`--live`) has not been executed.

**Dependency security closure & Android platform note:**
- Runtime dependencies in `requirements.txt` are pinned to mutually compatible, patched releases: `fastapi==0.170.5`, `starlette==1.11.2`, `pydantic==2.14.4` (`pydantic-core==2.50.5`), and `python-dotenv==1.2.5`, resolving the Starlette and `python-dotenv` advisories checked by `pip-audit`.
- On Android Termux (`cpython-314-aarch64-linux-android`), native `pydantic-core` has no prebuilt wheel; local demo/eval checks there run against an Android-compatible pure-Python stack, while [CI Run #52765778672](https://github.com/theprashantdev/sqlmind/actions/runs/52765778672) verifies the exact `requirements.txt` lock on Linux Python `3.14`.

## License

MIT © [Prashant Kumar](https://github.com/theprashantdev)
