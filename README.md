# Ventus Support

[![CI](https://github.com/mrrobot-05/ventus/actions/workflows/ci.yml/badge.svg)](https://github.com/mrrobot-05/ventus/actions/workflows/ci.yml)

Ventus Support is a portfolio-scale Django demo of an AI-assisted support desk: a
customer asks about an order, **Maya** (the support agent) checks records and
authored policy documents through SQLite FTS5 retrieval, a manager run reviews
any pending refund, and every step appears in a live, event-level Server-Sent
Events (SSE) timeline that staff can also inspect later in a staff console.
It is deliberately **not production infrastructure**: there is no Redis, no
Celery, no Kubernetes, no external vector database and no hosted queue — just
Django, SQLite and a single process, so the whole system can be cloned and run
locally in a few minutes.

![The staff console run detail for support run #18, showing the full event timeline: order lookup, a refund request, and the agent's reply](docs/sse-timeline.png)

## Status

**A working demo, not production infrastructure.** The 200-test suite passes, CI runs on every
push, and the whole flow (chat -> agent run -> manager review -> decision) works end to end
against the seeded demo data. It has not been hardened for real customers, rate-limited, or
deployed.

### Known issues

These are real defects found in a self-audit, listed here rather than left for a reader to find:

- **Customer SSE stream over-shares.** The customer-facing event stream includes manager and
  risk-assessment events that should be staff-only.
- **Run settlement race.** The stale-run reaper can overwrite a run that already succeeded.
- **Refund review can be skipped.** If the support run fails, the pending refund is not handed
  to the manager.
- **Decision without assessment.** `record_decision` does not require a prior risk assessment,
  and a manager run can finish without recording a decision.
- **Re-trigger loop.** Every customer message while a refund is pending re-runs manager and
  risk checks.
- **Timeouts are advisory.** The whole-run deadline is not enforced while a provider call is in
  flight, and the reaper cutoff can terminate a legitimately long run.
- **SQLite write contention.** Connections do not use `transaction_mode=IMMEDIATE`.
- **Demo data resets.** `seed_demo` overwrites user passwords on every run.

### Roadmap

1. Evaluation harness: golden set, recall@k, tool-call accuracy, groundedness, gated in CI.
2. Observability and cost: per-turn traces, p95 latency, cost per resolved ticket.
3. Retrieval ablation: FTS5 vs normalisation/expansion vs hybrid vs reranked, chosen by data.
4. Guardrails: PII redaction before API calls, prompt-injection corpus, groundedness gate.
5. Hardening: fix the known issues above, add rate limits and spend caps.
6. Runtime: Postgres plus a task queue in place of daemon threads, idempotent runs.
7. Interop: an MCP server exposing the same tools to other clients.

## What it does

- **Customer portal** — each demo customer sees only their own orders, with
  status, delivery details, tracking and refund history at `/orders/`.
- **Maya, the support agent** — an order-scoped chat on each order page. Maya can
  read the order and its refund state (`get_order_details`), search the authored
  knowledge base (`search_knowledge`), and open a refund request with a reason
  (`request_refund`). It never approves refunds itself.
- **Manager review** — when a support turn leaves a pending refund, a manager run
  reads the refund details, may call `assess_risk`, and records one approval or
  denial with a note (`record_decision`).
- **Risk assessment** — a nested risk run reads the customer's order and refund
  history and returns a low/medium/high risk verdict to the manager. Its
  failure does not abort the manager run.
- **Authored knowledge base** — five Markdown documents in `knowledge/` are
  ingested into SQLite FTS5 by `manage.py load_knowledge`; agents receive short,
  cited excerpts rather than raw files.
- **Live run timeline** — the chat page subscribes to an SSE stream of
  `AgentEvent` rows: run start, steps, tool calls, tool results, messages,
  decisions and run end/failure. Staff can replay the same trace from the
  console.
- **Staff console** — `/console/` offers queue counts, a pending refund queue
  with staff override, an all-orders view, and a detail page for each agent run
  and its ordered events.
- **Provider-agnostic LLM layer** — one bounded agent loop and one tool contract
  drive Gemini, OpenAI, OpenRouter and Anthropic through a small `httpx` adapter
  each. Tests use a scripted provider and never contact the network.

## Stack

| Layer | Choice |
| --- | --- |
| Language / framework | Python 3.14, Django 6 (`config/settings/`) |
| Database / retrieval | SQLite with FTS5 and WAL (`apps/knowledge/`) |
| LLM transport | `httpx` (Gemini, OpenAI, OpenRouter, Anthropic HTTP APIs) |
| Browser | Server-rendered templates, vanilla JS and SSE (`static/js/chat.js`) |
| Static files | WhiteNoise |

## Architecture

One chat turn follows this path:

```
customer chat POST (/orders/<reference>/chat/, JSON or form)
  -> post_message stores the customer Message
  -> daemon thread (start_support_turn_async) runs the support turn
     -> support AgentRun (tools: order details, FTS5 search, refund request)
        -> optional manager AgentRun when a refund is pending
           -> optional nested risk AgentRun via assess_risk
              -> manager records one decision
  -> every step is an AgentEvent row (run_started ... run_finished/run_failed)
  -> SSE view polls new AgentEvent rows and streams them to the browser
  -> a final turn_complete note closes the browser stream
```

The staff console reads the same `Order`, `RefundRequest`, `AgentRun` and
`AgentEvent` tables directly; it has no separate message bus.

| App | Responsibility |
| --- | --- |
| `apps/agents` | Provider-neutral agent loop, prompts, scoped tools and `providers/` |
| `apps/conversations` | Conversations, messages, runs, events and the SSE endpoint |
| `apps/catalog` | Products, orders, refund rules, seed command and customer pages |
| `apps/knowledge` | Markdown ingestion, FTS5 search and the `load_knowledge` command |
| `apps/console` | Staff-only dashboard, refund queue, orders and run detail |

## Quick start

```bash
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# macOS/Linux:        source .venv/bin/activate
pip install -r requirements.txt
```

On Windows you can also call the interpreter directly as
`.venv\Scripts\python.exe` instead of `python` in the commands below.

```bash
copy .env.example .env          # macOS/Linux: cp .env.example .env
# set at least one API key in .env (a Gemini free-tier key is recommended)
python manage.py migrate
python manage.py load_knowledge
python manage.py seed_demo
python manage.py runserver
```

Open <http://127.0.0.1:8000/orders/> for the customer portal and
<http://127.0.0.1:8000/console/> for the staff console. The landing page is at
`/`, the login page at `/accounts/login/`, and a health check at `/healthz/`.

Seeded demo logins (the seed command is idempotent):

| Role | Username | Password |
| --- | --- | --- |
| Customer | `rhea`, `arjun`, `priya`, `dev` | `ventus-demo` |
| Staff | `staff` | `ventus-staff` |

The passwords can be overridden with `--password`, `--staff-password` or the
`DEMO_PASSWORD` / `DEMO_STAFF_PASSWORD` environment variables. They are demo
credentials only — never reuse them in production.

## Provider configuration

`LLM_PROVIDER=auto` (the default) picks the first provider that has a key, in
this order: **Gemini → OpenAI → OpenRouter → Anthropic**. Set `LLM_PROVIDER` explicitly to
`gemini`, `openai`, `openrouter` or `anthropic` to force one. Gemini's free tier is enough to
walk through the demo.

| Provider | API key environment variable(s) | Default model |
| --- | --- | --- |
| Gemini | `GEMINI_API_KEY` or `GOOGLE_API_KEY` | `gemini-3.5-flash` |
| OpenAI | `OPENAI_API_KEY` | `gpt-6.2-sol` |
| OpenRouter | `OPENROUTER_API_KEY` | `scaledown/toolcall:free` |
| Anthropic | `ANTHROPIC_API_KEY` | `claude-haiku-5-5` |

`LLM_MODEL` overrides the provider default for every provider. `OPENAI_BASE_URL`
points the OpenAI adapter at an OpenAI-compatible endpoint (default
`https://api.openai.com/v1`), and `OPENROUTER_BASE_URL` does the same for the
OpenRouter adapter (default `https://openrouter.ai/api/v1`).

### Other OpenAI-compatible endpoints

Set `LLM_PROVIDER=openai`, `OPENAI_BASE_URL` and `OPENAI_API_KEY`, then choose a
model with `LLM_MODEL`:

- **Hugging Face router** — `https://router.huggingface.co/v1`, with a
  Hugging Face token as the API key.

OpenRouter is a built-in provider; select it with `LLM_PROVIDER=openrouter` and
`OPENROUTER_API_KEY`. Its free models end in `:free` (for example
`google/gemini-2.0-flash:free`), are typically capped at roughly 20
requests/minute and 50 requests/day, and have varying tool support. Runs are
labelled with the provider that served them (`gemini`, `openai`, `openrouter` or
`anthropic`) in the UI and trace, and only tool-capable models work with this
agent.

Free-tier Gemini latency is roughly 20–60 seconds per call, so the time budgets
below leave headroom; if a run outlives the browser stream window, the stream
resumes automatically from its last event so the timeline keeps following it.
A Gemini AI Plus consumer subscription does not raise API limits — the tier of
the Cloud project behind the API key does. Free-tier quota is per minute and
per model, so a multi-run refund flow can hit 429 even with retries.

| Setting | Default | Purpose |
| --- | --- | --- |
| `LLM_TEMPERATURE` | `0.2` | Sampling temperature |
| `LLM_MAX_OUTPUT_TOKENS` | `800` | Cap on reply tokens |
| `LLM_TIMEOUT_SECONDS` | `90` | Per-request HTTP timeout |
| `LLM_MAX_STEPS` | `8` | Maximum tool loop iterations per run |
| `LLM_MAX_RUN_SECONDS` | `300` | Wall-clock budget per run; the stale-run reaper allows every retry attempt (`LLM_TIMEOUT_SECONDS` each) plus 30s |
| `LLM_MAX_RETRIES` | `2` | Extra attempts after a 429 or transient 502/503/504 |
| `LLM_RETRY_MAX_WAIT_SECONDS` | `45` | Max honored wait per retry; a larger provider hint fails immediately |

Retries cover HTTP 429 and transient 5xx (502, 503, 504), never auth errors or
timeouts. They honor a provider's `Retry-After` header or Gemini's
`error.details[].retryDelay` hint (falling back to 2s, then 4s), capped by
`LLM_RETRY_MAX_WAIT_SECONDS`.

With **no API key configured**, Django startup, migrations, management commands
and the test suite all still work. The chat page shows a warning, and sending a
message fails the run with a helpful `ProviderNotConfigured` message that names
the environment variables to set; the browser stream still ends cleanly.
Offline tests inject the scripted provider (`apps/agents/providers/scripted.py`)
and never call an LLM API.

## Five-minute demo

1. Log in as `rhea` and open order `VN-1005` from `/orders/`.
2. Ask a policy question in the chat, for example "What is the refund window for
   accessories?" The timeline shows the support run calling `search_knowledge`
   and citing the authored refund policy.
3. Ask for a refund with a clear reason (at least 10 characters), for example
   "The remote stopped pairing after one week". The support run calls
   `request_refund`.
4. Watch the timeline continue: the support run finishes, a **manager** run
   reads the refund, calls `assess_risk` when useful (which starts the **risk**
   run), and records a decision. If a pending refund already exists after an
   earlier demo run, re-seed with `python manage.py seed_demo --reset`.
5. Log out, log in as `staff`, open `/console/`, then inspect the refund queue,
   the orders view and the run detail page for the run you just watched. Staff
   can approve or deny a pending refund with a note; that override is recorded
   with the staff username.

## Refund rules

These rules live in `apps/catalog/services.py` and `knowledge/refunds.md`.

| Rule | Value |
| --- | --- |
| Appliance window | 30 days from delivery |
| Accessory window | 7 days from delivery |
| Installation | Non-refundable |
| Window start | Delivery day counts as day 1 (offsets `0..window-1`) |
| Pending requests | One pending request per order; a second is blocked |
| Decisions | Approve or deny once with a note and timestamp; the manager run records the decision, and staff decisions also store the staff username |
| Reason length | 10–1000 characters |
| Decision note length | 5–500 characters |

## Tests & checks

```bash
python manage.py test
python manage.py check
python manage.py makemigrations --check --dry-run
ruff check .
ruff format --check .
```

The suite currently contains **200 tests**, all passing. It covers provider
selection and error mapping offline, agent-loop step/time budgets, tool
validation and failures, refund eligibility and decisions, access control for
owner and staff views, and the SSE stream. Development dependencies for the
`ruff` commands are in `requirements-dev.txt`.

## Security notes

- API keys are read only from the environment (`.env` is loaded by
  `config/settings/base.py`) and are never stored in the database; `.env` is
  git-ignored.
- Django's Content Security Policy middleware restricts scripts to `self`; the
  chat UI is a same-origin static file (`static/js/chat.js`), not inline script,
  and no third-party scripts are loaded.
- All state-changing views require POST with CSRF protection and a logged-in
  user. Customer views are scoped to the order owner; console views are
  staff-only and return 404 or redirect otherwise.
- Provider errors are mapped to short messages and API keys are redacted from
  error bodies before they reach a run trace.
- SQLite runs in WAL mode with a busy timeout because the chat turn writes from
  a background daemon thread while the request thread reads and writes.

## Limitations / next steps

- SQLite plus an in-process daemon thread: there is no durable task queue, and
  runs are lost if the process stops mid-turn (stale runs are reaped on the
  next turn).
- Streaming is **event-level**, not token-level: the browser renders persisted
  `AgentEvent` rows, not partial model tokens.
- Designed as a single-process demo; multiple workers would need shared run
  state and a real queue before this design could be scaled out.
- There is no customer signup or password reset flow; accounts come from
  `manage.py seed_demo`.
- The manager's decision is a demo policy for the seeded data, not a real
  business rule; staff always retain the override in the console.
- No rate limiting, per-user quotas or spend controls on LLM calls. Free-tier
  quotas can return HTTP 429 mid-flow, which fails that run with a clear message.

## Project layout

```
coolbreeze-ai/
├── apps/
│   ├── agents/
│   │   ├── providers/          # gemini, openai, openrouter, anthropic, scripted adapters
│   │   ├── config.py           # auto selection, model defaults, key lookup
│   │   ├── loop.py             # bounded, observable agent loop
│   │   ├── tools.py            # support / manager / risk tool sets
│   │   └── service.py          # one chat turn and its async thread
│   ├── catalog/                # models, refund rules, customer views, seed_demo
│   ├── conversations/          # chat page, message API and SSE endpoint
│   ├── knowledge/              # ingestion, FTS5 search, load_knowledge
│   └── console/                # staff dashboard, refunds, orders, run detail
├── config/
│   ├── settings/               # base.py, dev.py, prod.py
│   ├── urls.py
│   └── test_runner.py
├── knowledge/                  # five authored Markdown policy documents
├── static/js/chat.js           # vanilla JS chat client and EventSource
├── templates/                  # pages, chat and staff console views
├── manage.py
├── requirements.txt
├── requirements-dev.txt
└── .env.example
```
