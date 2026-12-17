# HackwithHyderabad 4.0 — Incident Response Agent

An SRE Incident Response & Triage CLI Agent powered by **Hindsight Memory** (`retain`, `recall`, `reflect`) and **Groq** high-speed inference with multi-model fallback and resilient local JSON memory fallback.

---

## The Problem

During a P1 production outage (such as **Postgres connection pool exhaustion** cascading into `503 Service Unavailable` across `checkout-api`), on-call engineers face two failure modes:

1. **Tribal Knowledge Loss:** Critical postmortems, deployment changes, and exact remediation runbooks sit buried across Slack threads, Notion docs, and old tickets.
2. **Stateless AI Triage:** Standard LLM wrappers only see the raw stack trace. Without institutional memory, they give generic—and sometimes dangerous—advice (e.g., suggesting *"increase Postgres `max_connections`"*, when a past SEV-1 postmortem proved that raising `max_connections` above `300` causes an OOM crash on `db-prod-01`).

**This agent solves that** by giving the Groq-powered SRE agent persistent operational memory via **Hindsight**, turning generic guesses into runbook-grounded incident response.

---

## Hindsight Memory Flow

Instead of stuffing raw logs into a static prompt, the agent follows Hindsight's three-verb memory lifecycle:

```mermaid
flowchart LR
    Logs["Production Error Logs\n(PgBouncer / Postgres / API)"] --> Recall["1. RECALL\nSearch Hindsight Bank\n(or Local JSON Fallback)"]
    Docs["Postmortems, Runbooks\n& Deploy Events"] --> Retain["RETAIN\nIngest & Index\nOperational Memory"]
    Retain --> Bank[("Hindsight Memory Bank\nhyd4-incident-response")]
    Bank --> Recall
    Recall --> Reflect["2. REFLECT\nSynthesize Root Causes\n& Mandatory Guardrails"]
    Logs --> Groq["3. GROQ INFERENCE\nopenai/gpt-oss-120b\n-> qwen/qwen3-32b\n-> llama-3.3-70b-versatile"]
    Reflect --> Groq
    Groq --> Output["Grounded Incident Plan\n(Citations + Exact SQL/kubectl)"]
```

### Resilience & Fallback Architecture

- **Hindsight SDK + Local JSON Fallback:** Attempts `hindsight_client.Hindsight` (`create_bank`, `retain`, `recall`, `reflect`) first. If `hindsight-client` is not installed or the Hindsight server is unreachable, it seamlessly falls back to `LocalJSONMemoryStore` (`.hindsight_local_memory.json`) using weighted lexical, bigram, and tag scoring—so a live hackathon demo never crashes.
- **Groq Model Fallback Chain:** Queries models in strict priority order:
  1. `openai/gpt-oss-120b`
  2. `qwen/qwen3-32b`
  3. `llama-3.3-70b-versatile`
  
  If a model hits rate limits, errors, or `GROQ_API_KEY` is not set, it falls through cleanly and includes an offline simulation fallback (`--offline` or missing key).

---

## How to Run

### 1. Install Dependencies

```bash
pip install -r requirements.txt
```

*(Even with only Python stdlib + `python-dotenv` + `rich`, `agent.py` still runs using direct Groq REST calls and the Local JSON memory fallback.)*

### 2. Configure Environment

Copy `.env.example` to `.env` and add your Groq API key:

```bash
cp .env.example .env
```

Edit `.env`:
```env
GROQ_API_KEY=gsk_your_actual_key_here
GROQ_MODELS=openai/gpt-oss-120b,qwen/qwen3-32b,llama-3.3-70b-versatile
HINDSIGHT_BASE_URL=http://localhost:8888
HINDSIGHT_BANK_ID=hyd4-incident-response
```

### 3. (Optional) Connect Hindsight Cloud or Local Hindsight Server

- **Hindsight Cloud:** Set `HINDSIGHT_BASE_URL=https://api.hindsight.ai` and `HINDSIGHT_API_KEY=hsk_...` in `.env` (if `HINDSIGHT_API_KEY` starts with `hsk_`, `agent.py` automatically defaults to `https://api.hindsight.ai`).
- **Local Hindsight Server (Docker):**
```bash
docker run -p 8888:8888 ghcr.io/vectorize-io/hindsight:latest
```
If neither Hindsight Cloud nor a local server is reachable, `agent.py` automatically falls back to `.hindsight_local_memory.json`.

### 4. Run the Before Memory vs After Memory Demo

```bash
python agent.py
```

This runs all 4 phases:
1. **Phase 1 — Before Memory:** Triages the Postgres/PgBouncer/reconcile-worker outage cold (generic hypotheses, no runbook, risks OOM).
2. **Phase 2 — Hindsight Retain:** Ingests `INC-2025-114` (postmortem), `RB-PG-042` (runbook), `DEPLOY-2026-889` (recent rollout), and `INC-2025-091` (unrelated Redis noise).
3. **Phase 3 — After Memory:** Runs `recall` + `reflect` + Groq triage, citing `RB-PG-042`, blocking `max_connections > 300`, and providing the exact `pg_terminate_backend` SQL and `kubectl set env` rollback command.
4. **Phase 4 — Impact Summary:** Side-by-side comparison table.

### 5. Run the Streamlit UI

```bash
streamlit run app.py
```

Click **Run Incident Triage** to run the same Before Memory vs After Memory workflow side-by-side in your browser with the Hindsight memory trace (`Retain → Recall → Reflect`) and comparison table.

### Useful CLI Flags

```bash
# Force offline deterministic demo (no network/API calls)
python agent.py --offline

# Triage a custom log file using retained memories
python agent.py --log-file path/to/prod.log

# Interactive mode (:retain, :recall, or paste live logs)
python agent.py --interactive

# Reset local fallback memory before running
python agent.py --reset-memory
```
