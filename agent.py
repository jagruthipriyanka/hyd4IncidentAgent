"""
HackwithHyderabad 4.0 — Incident Response Agent
Powered by Hindsight Memory (retain / recall / reflect) + Groq LLM Fallback Chain.

Features:
- Clear "Before Memory vs After Memory" CLI demo using realistic production error logs
  (Postgres connection pool exhaustion + runbook recall).
- Ordered Groq model fallback:
    1. openai/gpt-oss-120b
    2. qwen/qwen3-32b
    3. llama-3.3-70b-versatile
- Safe Hindsight SDK integration (`hindsight-client`) with automatic Local JSON
  memory fallback so the demo never fails even without a running Hindsight server.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Ensure Windows consoles don't fail on UTF-8 box/status characters
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional dependency fallback
    def load_dotenv(*_args: Any, **_kwargs: Any) -> bool:
        return False

try:
    from rich.console import Console
    from rich.markdown import Markdown
    from rich.panel import Panel
    from rich.table import Table
    from rich.text import Text
    from rich import box

    RICH_AVAILABLE = True
except ImportError:  # pragma: no cover - plain-text fallback
    RICH_AVAILABLE = False

try:
    from groq import Groq

    GROQ_SDK_AVAILABLE = True
except ImportError:
    Groq = None  # type: ignore[assignment]
    GROQ_SDK_AVAILABLE = False

try:
    from hindsight_client import Hindsight

    HINDSIGHT_SDK_AVAILABLE = True
except ImportError:
    Hindsight = None  # type: ignore[assignment]
    HINDSIGHT_SDK_AVAILABLE = False


DEFAULT_GROQ_MODELS = [
    "openai/gpt-oss-120b",
    "qwen/qwen3-32b",
    "llama-3.3-70b-versatile",
]

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "has",
    "have", "in", "into", "is", "it", "its", "of", "on", "or", "that", "the",
    "their", "this", "to", "was", "were", "with", "error", "warn", "warning",
    "info", "fatal", "service", "prod", "production", "log", "logs",
}

SAMPLE_INCIDENT_LOG = """2026-12-17T14:42:11.308Z ERROR [checkout-api] [pod/checkout-api-7c9f8b6d4-k2m9p] POST /v1/orders/confirm -> 503 Service Unavailable (db_acquire_ms=5004, trace_id=9f41c8e2a1b04d72)
2026-12-17T14:42:11.312Z ERROR [checkout-api] psycopg2.pool.PoolError: connection pool exhausted (active=40/40, waiting=164, timeout=5.0s)
2026-12-17T14:42:11.490Z WARN  [pgbouncer] [db=orders_prod user=checkout_svc] pooler client_login_timeout: waiting_clients=164, sv_active=40, sv_idle=0
2026-12-17T14:42:11.815Z FATAL [postgres-primary] [db-prod-01] remaining connection slots are reserved for non-replication superuser connections (max_connections=300, active_sessions=297)
2026-12-17T14:42:12.044Z WARN  [reconcile-worker] [pod/reconcile-worker-5d4b9f-9x7ql] batch_id=rec-20261217-14 holding open DB transaction for 418s (state="idle in transaction", pid=28419)
2026-12-17T14:42:12.502Z ERROR [api-gateway] upstream_timeout route=/v1/orders/confirm p99_latency_ms=5120 error_rate=38.4%"""

DEMO_MEMORIES = [
    {
        "record_id": "INC-2025-114",
        "memory_type": "postmortem",
        "title": "INC-2025-114: Postgres Connection Pool Exhaustion via Reconcile Worker",
        "tags": ["postgres", "pgbouncer", "pool exhausted", "idle in transaction", "reconcile-worker", "checkout-api", "oom"],
        "content": (
            "[POSTMORTEM INC-2025-114] Severity: SEV-1. Service: checkout-api & orders_prod. "
            "Root cause: reconcile-worker opened long-running transactions that stalled in 'idle in transaction' "
            "after ENABLE_ASYNC_RECONCILE_V2=true was enabled, starving PgBouncer (sv_active=40, sv_idle=0) and "
            "exhausting Postgres connection slots ('remaining connection slots are reserved'). "
            "Critical Lesson: An earlier attempt to raise Postgres max_connections from 300 to 600 triggered a "
            "kernel OOM kill (Exit Code 137) on db-prod-01. NEVER raise max_connections above 300 during an outage."
        ),
    },
    {
        "record_id": "RB-PG-042",
        "memory_type": "runbook",
        "title": "RB-PG-042: Postgres & PgBouncer Connection Pool Exhaustion Runbook",
        "tags": ["runbook", "rb-pg-042", "postgres", "pgbouncer", "poolerror", "idle in transaction", "reconcile-worker"],
        "content": (
            "[RUNBOOK RB-PG-042] Owner: #oncall-payments-db (@ananya-sre). "
            "For psycopg2.pool.PoolError / PgBouncer waiting_clients spike / 'remaining connection slots are reserved': "
            "1) Do NOT raise max_connections above 300 or blindly restart checkout-api pods (restarts cause thundering herd). "
            "2) Inspect stuck sessions: SELECT pid, usename, application_name, state, now()-state_change AS age FROM pg_stat_activity WHERE state = 'idle in transaction' ORDER BY age DESC; "
            "3) Terminate leaked reconcile-worker sessions older than 60s: SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name LIKE '%reconcile%' AND state = 'idle in transaction' AND now()-state_change > interval '60 seconds'; "
            "4) Disable the async reconcile flag immediately: kubectl set env deploy/reconcile-worker ENABLE_ASYNC_RECONCILE_V2=false -n prod-payments "
            "5) Confirm PgBouncer recovery (waiting_clients -> 0) and verify idle_in_transaction_session_timeout=30000."
        ),
    },
    {
        "record_id": "DEPLOY-2026-889",
        "memory_type": "change_event",
        "title": "DEPLOY-2026-889: reconcile-worker v2.19.0 rollout",
        "tags": ["deploy", "reconcile-worker", "enable_async_reconcile_v2", "prod-payments"],
        "content": (
            "[CHANGE EVENT DEPLOY-2026-889] 42 minutes ago, ArgoCD synced reconcile-worker:v2.19.0 in namespace "
            "prod-payments, flipping feature flag ENABLE_ASYNC_RECONCILE_V2=true for peak settlement traffic."
        ),
    },
    {
        "record_id": "INC-2025-091",
        "memory_type": "postmortem",
        "title": "INC-2025-091: Redis Cache Eviction Storm on catalog-cache",
        "tags": ["redis", "eviction", "catalog-cache", "ttl"],
        "content": (
            "[POSTMORTEM INC-2025-091] Service: catalog-cache. Root cause: uncached product image payloads lacked TTLs, "
            "triggering Redis maxmemory allkeys-lru eviction spikes. Mitigation: enforce 3600s TTL on catalog:* keys."
        ),
    },
]


@dataclass
class AgentConfig:
    """Runtime configuration loaded from environment variables."""

    groq_api_key: str
    groq_models: list[str]
    hindsight_base_url: str
    hindsight_api_key: str
    hindsight_bank_id: str
    local_memory_path: Path
    offline_mode: bool = False

    @classmethod
    def from_env(cls, offline_mode: bool = False) -> "AgentConfig":
        load_dotenv()
        raw_models = os.getenv("GROQ_MODELS", "").strip()
        models = [m.strip() for m in raw_models.split(",") if m.strip()] if raw_models else list(DEFAULT_GROQ_MODELS)
        hindsight_api_key = os.getenv("HINDSIGHT_API_KEY", "").strip()
        hindsight_base_url = os.getenv("HINDSIGHT_BASE_URL", "").strip()
        if not hindsight_base_url or (hindsight_base_url == "http://localhost:8888" and hindsight_api_key.startswith("hsk_")):
            hindsight_base_url = "https://api.hindsight.ai" if hindsight_api_key.startswith("hsk_") else "http://localhost:8888"
        return cls(
            groq_api_key=os.getenv("GROQ_API_KEY", "").strip(),
            groq_models=models,
            hindsight_base_url=hindsight_base_url,
            hindsight_api_key=hindsight_api_key,
            hindsight_bank_id=os.getenv("HINDSIGHT_BANK_ID", "hyd4-incident-response").strip(),
            local_memory_path=Path(os.getenv("LOCAL_MEMORY_PATH", ".hindsight_local_memory.json")),
            offline_mode=offline_mode,
        )

    def has_valid_groq_key(self) -> bool:
        return bool(self.groq_api_key) and "your_groq_api_key" not in self.groq_api_key.lower()


@dataclass
class RecalledMemory:
    """Normalized memory snippet returned by either Hindsight or Local JSON fallback."""

    record_id: str
    memory_type: str
    text: str
    score: float
    source: str


@dataclass
class LLMResult:
    """Result from Groq fallback chain (or offline simulation fallback)."""

    content: str
    model_used: str
    used_offline_fallback: bool
    attempts: list[str] = field(default_factory=list)


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9_.-]+", text.lower())
    return [t for t in tokens if len(t) > 1 and t not in STOPWORDS]


def _bigrams(tokens: list[str]) -> set[str]:
    return {f"{tokens[i]} {tokens[i + 1]}" for i in range(len(tokens) - 1)}


class LocalJSONMemoryStore:
    """
    Lightweight persistent JSON fallback implementing Hindsight's retain/recall/reflect
    semantics so the agent never fails if Hindsight Server or SDK is unavailable.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.records: list[dict[str, Any]] = self._load()

    def _load(self) -> list[dict[str, Any]]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def _save(self) -> None:
        payload = json.dumps(self.records, indent=2)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(payload, encoding="utf-8")
        except OSError:
            fallback_path = Path(tempfile.gettempdir()) / self.path.name
            fallback_path.write_text(payload, encoding="utf-8")
            self.path = fallback_path

    def reset(self) -> None:
        self.records = []
        try:
            if self.path.exists():
                self.path.unlink()
        except OSError:
            pass

    def retain(
        self,
        content: str,
        record_id: str | None = None,
        memory_type: str = "experience",
        title: str = "",
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
        rid = record_id or f"mem-{digest}"
        entry = {
            "record_id": rid,
            "memory_type": memory_type,
            "title": title or rid,
            "tags": tags or [],
            "content": content,
            "retained_at": datetime.now(timezone.utc).isoformat(),
        }
        # Deduplicate by record_id so repeated demo runs stay clean
        self.records = [r for r in self.records if r.get("record_id") != rid]
        self.records.append(entry)
        self._save()
        return entry

    def recall(self, query: str, top_k: int = 4) -> list[RecalledMemory]:
        if not self.records:
            return []

        q_tokens = _tokenize(query)
        q_set = set(q_tokens)
        q_bigrams = _bigrams(q_tokens)
        q_lower = query.lower()

        scored: list[tuple[float, dict[str, Any]]] = []
        for rec in self.records:
            haystack = f"{rec.get('title', '')} {' '.join(rec.get('tags', []))} {rec.get('content', '')}"
            d_tokens = _tokenize(haystack)
            d_set = set(d_tokens)
            if not d_set:
                continue

            overlap = len(q_set & d_set)
            bigram_overlap = len(q_bigrams & _bigrams(d_tokens))
            tag_hits = sum(1 for tag in rec.get("tags", []) if tag.lower() in q_lower)
            type_boost = 0.15 if rec.get("memory_type") in {"runbook", "postmortem"} else 0.05

            raw_score = (overlap / max(len(q_set), 1)) * 0.55 + min(bigram_overlap * 0.12, 0.24) + min(tag_hits * 0.12, 0.36) + type_boost
            norm_score = round(min(raw_score, 0.99), 3)
            if overlap > 0 or tag_hits > 0:
                scored.append((norm_score, rec))

        scored.sort(key=lambda item: item[0], reverse=True)
        return [
            RecalledMemory(
                record_id=rec["record_id"],
                memory_type=rec.get("memory_type", "experience"),
                text=rec["content"],
                score=score,
                source="local-json-fallback",
            )
            for score, rec in scored[:top_k]
        ]

    def reflect(self, query: str, recalled: list[RecalledMemory] | None = None) -> str:
        items = recalled if recalled is not None else self.recall(query, top_k=4)
        if not items:
            return "No prior incidents or runbooks found in memory bank."

        lines = ["Synthesized Institutional Memory (Hindsight Reflect Pattern):"]
        for item in items:
            snippet = item.text.strip().replace("\n", " ")
            if len(snippet) > 220:
                snippet = snippet[:217] + "..."
            lines.append(f"- [{item.memory_type.upper()} | {item.record_id} | score={item.score}] {snippet}")
        return "\n".join(lines)


class MemoryManager:
    """
    Unified memory facade: attempts Hindsight SDK first (`create_bank`, `retain`,
    `recall`, `reflect`), and seamlessly falls back to LocalJSONMemoryStore if the
    package is missing or the Hindsight server is unreachable.
    """

    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.local_store = LocalJSONMemoryStore(config.local_memory_path)
        self.hindsight_client: Any = None
        self.backend_label = f"Local JSON Fallback ({config.local_memory_path})"
        self.fallback_reason: str | None = None
        self._init_hindsight()

    @staticmethod
    def _close_client(client: Any) -> None:
        if client is None:
            return
        for method_name in ("close", "aclose"):
            method = getattr(client, method_name, None)
            if callable(method):
                try:
                    res = method()
                    # Avoid leaving unawaited coroutine if close is async
                    if hasattr(res, "close"):
                        res.close()
                except Exception:
                    pass
                break
        # Close underlying hindsight_client_api ApiClient/RESTClientObject if present
        api_client = getattr(client, "_api_client", None) or getattr(client, "api_client", None)
        rest_client = getattr(api_client, "rest_client", None) if api_client else None
        pool = getattr(rest_client, "pool_manager", None) if rest_client else None
        if pool is not None and hasattr(pool, "close"):
            try:
                res = pool.close()
                if hasattr(res, "close"):
                    res.close()
            except Exception:
                pass

    def _init_hindsight(self) -> None:
        if self.config.offline_mode:
            self.fallback_reason = "Forced offline mode (--offline)."
            return
        if not HINDSIGHT_SDK_AVAILABLE or Hindsight is None:
            self.fallback_reason = "hindsight-client package not installed."
            return
        client: Any = None
        try:
            kwargs: dict[str, Any] = {"base_url": self.config.hindsight_base_url}
            if self.config.hindsight_api_key:
                kwargs["api_key"] = self.config.hindsight_api_key
            client = Hindsight(**kwargs)
            # Ensure bank exists; if server is down this surfaces immediately
            try:
                client.create_bank(
                    bank_id=self.config.hindsight_bank_id,
                    name="Hyd4 Incident Response Bank",
                    mission=(
                        "SRE incident response memory bank storing postmortems, "
                        "production runbooks, and deployment change events."
                    ),
                    disposition_skepticism=4,
                    disposition_literalism=4,
                    disposition_empathy=2,
                )
            except Exception as bank_exc:
                # Some Hindsight versions raise if bank already exists; verify connectivity via recall
                err_lower = str(bank_exc).lower()
                if any(tok in err_lower for tok in ("connect", "refused", "timed out", "unauthorized", "forbidden", "401", "403")):
                    raise
                client.recall(bank_id=self.config.hindsight_bank_id, query="healthcheck")

            self.hindsight_client = client
            self.backend_label = f"Hindsight SDK ({self.config.hindsight_base_url} | bank={self.config.hindsight_bank_id})"
        except Exception as exc:
            self._close_client(client)
            self.hindsight_client = None
            self.fallback_reason = f"Hindsight server unreachable ({exc.__class__.__name__}: {exc})"

    def _switch_to_fallback(self, exc: Exception) -> None:
        self._close_client(self.hindsight_client)
        self.hindsight_client = None
        self.fallback_reason = f"Hindsight runtime fallback ({exc.__class__.__name__}: {exc})"
        self.backend_label = f"Local JSON Fallback ({self.config.local_memory_path})"

    def close(self) -> None:
        self._close_client(self.hindsight_client)
        self.hindsight_client = None

    def reset(self) -> None:
        self.local_store.reset()

    def retain(
        self,
        content: str,
        record_id: str | None = None,
        memory_type: str = "experience",
        title: str = "",
        tags: list[str] | None = None,
    ) -> str:
        # Always mirror to local fallback store so fallback stays warm and deterministic
        self.local_store.retain(
            content=content,
            record_id=record_id,
            memory_type=memory_type,
            title=title,
            tags=tags,
        )
        if self.hindsight_client is not None:
            try:
                retain_kwargs: dict[str, Any] = {
                    "bank_id": self.config.hindsight_bank_id,
                    "content": content,
                    "metadata": {"memory_type": memory_type, "title": title or (record_id or "")},
                }
                if record_id:
                    retain_kwargs["document_id"] = record_id
                if tags:
                    retain_kwargs["tags"] = tags
                self.hindsight_client.retain(**retain_kwargs)
                return "hindsight-sdk"
            except Exception as exc:
                self._switch_to_fallback(exc)
        return "local-json-fallback"

    def recall(self, query: str, top_k: int = 4) -> list[RecalledMemory]:
        if self.hindsight_client is not None:
            try:
                resp = self.hindsight_client.recall(
                    bank_id=self.config.hindsight_bank_id,
                    query=query,
                )
                raw_results = getattr(resp, "results", resp) or []
                normalized: list[RecalledMemory] = []
                for idx, item in enumerate(list(raw_results)[:top_k]):
                    text = getattr(item, "text", None) or getattr(item, "content", None) or str(item)
                    meta = getattr(item, "metadata", None) or {}
                    m_type = (meta.get("memory_type") if isinstance(meta, dict) else None) or getattr(item, "type", None) or "hindsight"
                    rec_id = getattr(item, "document_id", None) or getattr(item, "id", None) or f"hs-{idx + 1}"
                    raw_scores = getattr(item, "scores", None)
                    if isinstance(raw_scores, dict) and raw_scores:
                        score = float(raw_scores.get("combined") or next(iter(raw_scores.values())))
                    else:
                        score = float(getattr(item, "score", max(0.95 - idx * 0.1, 0.5)))
                    normalized.append(
                        RecalledMemory(
                            record_id=str(rec_id),
                            memory_type=str(m_type),
                            text=text,
                            score=round(score, 3),
                            source="hindsight-sdk",
                        )
                    )
                if normalized:
                    return normalized
            except Exception as exc:
                self._switch_to_fallback(exc)

        return self.local_store.recall(query, top_k=top_k)

    def reflect(self, query: str, recalled: list[RecalledMemory] | None = None) -> str:
        if self.hindsight_client is not None:
            try:
                result = self.hindsight_client.reflect(
                    bank_id=self.config.hindsight_bank_id,
                    query=query,
                )
                text = getattr(result, "text", None) or getattr(result, "answer", None) or str(result)
                if text.strip():
                    return text.strip()
            except Exception as exc:
                self._switch_to_fallback(exc)

        return self.local_store.reflect(query, recalled=recalled)


class GroqClientWithFallback:
    """
    Calls Groq Chat Completions across an ordered list of models:
    openai/gpt-oss-120b -> qwen/qwen3-32b -> llama-3.3-70b-versatile.
    Uses `groq` SDK if installed, or direct Groq REST endpoint via urllib,
    and falls back to a deterministic offline simulation if unreachable/unconfigured.
    """

    GROQ_CHAT_URL = "https://api.groq.com/openai/v1/chat/completions"

    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self._sdk_client = Groq(api_key=config.groq_api_key) if (GROQ_SDK_AVAILABLE and Groq and config.has_valid_groq_key()) else None

    @staticmethod
    def _clean_response(text: str) -> str:
        # Remove Qwen3 <think>...</think> reasoning blocks if returned inline
        cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
        return cleaned.strip()

    def _call_model(self, model: str, system_prompt: str, user_prompt: str) -> str:
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        if self._sdk_client is not None:
            completion = self._sdk_client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0.2,
                max_tokens=2048,
            )
            content = completion.choices[0].message.content or ""
            return self._clean_response(content)

        # Direct REST fallback if `groq` SDK is not installed
        payload = json.dumps(
            {
                "model": model,
                "messages": messages,
                "temperature": 0.2,
                "max_tokens": 2048,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            self.GROQ_CHAT_URL,
            data=payload,
            headers={
                "Authorization": f"Bearer {self.config.groq_api_key}",
                "Content-Type": "application/json",
                "User-Agent": "hyd4-incident-agent/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
        return self._clean_response(content)

    def generate(
        self,
        system_prompt: str,
        user_prompt: str,
        mode: str,
        recalled: list[RecalledMemory],
    ) -> LLMResult:
        attempts: list[str] = []

        if not self.config.offline_mode and self.config.has_valid_groq_key():
            for model in self.config.groq_models:
                try:
                    reply = self._call_model(model, system_prompt, user_prompt)
                    if reply:
                        attempts.append(f"{model}: OK")
                        return LLMResult(
                            content=reply,
                            model_used=model,
                            used_offline_fallback=False,
                            attempts=attempts,
                        )
                    attempts.append(f"{model}: empty response")
                except urllib.error.HTTPError as exc:
                    attempts.append(f"{model}: HTTP {exc.code}")
                except Exception as exc:
                    attempts.append(f"{model}: {exc.__class__.__name__}")
        else:
            reason = "offline mode enabled" if self.config.offline_mode else "GROQ_API_KEY not configured"
            attempts.append(f"Groq skipped ({reason})")

        return LLMResult(
            content=self._offline_simulation(mode=mode, user_prompt=user_prompt, recalled=recalled),
            model_used="offline-deterministic-fallback",
            used_offline_fallback=True,
            attempts=attempts,
        )

    @staticmethod
    def _offline_simulation(mode: str, user_prompt: str, recalled: list[RecalledMemory]) -> str:
        if mode == "before" or not recalled:
            return (
                "### Stateless Triage (No Historical Memory)\n"
                "- **Observed Symptom:** `checkout-api` is returning `503 Service Unavailable` with "
                "`psycopg2.pool.PoolError: connection pool exhausted` and Postgres reporting "
                "`remaining connection slots are reserved`.\n"
                "- **Generic Hypothesis:** Database connection limit (`max_connections=300`) may be too low for "
                "current traffic, or `checkout-api` pods are leaking connections.\n"
                "- **Generic Next Steps (Blind):**\n"
                "  1. Consider increasing Postgres `max_connections` (e.g., to 500+) and reloading config.\n"
                "  2. Restart `checkout-api` pods to clear pooled connections.\n"
                "  3. Check RDS/VM CPU and network latency.\n"
                "- **Blind Spot:** No knowledge of prior `INC-2025-114` OOM failure, no awareness of runbook `RB-PG-042`, "
                "and no link to the `reconcile-worker:v2.19.0` feature flag rollout."
            )

        recalled_ids = ", ".join(m.record_id for m in recalled)
        return (
            f"### Memory-Grounded Triage (Cited: {recalled_ids})\n"
            "- **Root Cause Match (`INC-2025-114` + `DEPLOY-2026-889`):**\n"
            "  `reconcile-worker:v2.19.0` (deployed 42m ago) enabled `ENABLE_ASYNC_RECONCILE_V2=true`, causing "
            "long-lived `'idle in transaction'` sessions (418s on `pid=28419`). Those leaked transactions exhausted "
            "PgBouncer (`sv_active=40, waiting_clients=164`) and hit Postgres `max_connections=300`.\n"
            "- **Critical Guardrail (`INC-2025-114`):**\n"
            "  **DO NOT** raise `max_connections` above `300` (previously caused OOM `Exit Code 137` on `db-prod-01`), "
            "and **DO NOT** mass-restart `checkout-api` pods.\n"
            "- **Exact Remediation (`RB-PG-042`):**\n"
            "  1. Terminate leaked `reconcile-worker` sessions older than 60s:\n"
            "     `SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE application_name LIKE '%reconcile%' AND state = 'idle in transaction' AND now()-state_change > interval '60 seconds';`\n"
            "  2. Disable the faulty feature flag immediately:\n"
            "     `kubectl set env deploy/reconcile-worker ENABLE_ASYNC_RECONCILE_V2=false -n prod-payments`\n"
            "  3. Verify `pgbouncer` `waiting_clients` drops to `0` and confirm `idle_in_transaction_session_timeout=30000`.\n"
            "- **Escalation:** Ping `#oncall-payments-db` (`@ananya-sre`) with `RB-PG-042` execution status."
        )


class IncidentResponseAgent:
    """Orchestrates memory recall, reflection, and Groq-backed incident triage."""

    SYSTEM_PROMPT = (
        "You are an expert Staff Site Reliability Engineer (SRE) Incident Response Agent for HackwithHyderabad 4.0. "
        "Analyze the production error logs concisely. Produce sections for: "
        "1) Root Cause Assessment, 2) Guardrails / What NOT to do, 3) Exact Remediation Steps, 4) Escalation. "
        "If historical memories or runbooks are provided, cite their exact IDs (e.g. RB-PG-042, INC-2025-114) and commands. "
        "If no memory is provided, answer strictly from the raw logs without inventing team-specific runbooks."
    )

    def __init__(self, config: AgentConfig) -> None:
        self.config = config
        self.memory = MemoryManager(config)
        self.llm = GroqClientWithFallback(config)

    def triage(self, error_log: str, use_memory: bool) -> tuple[LLMResult, list[RecalledMemory], str]:
        recalled: list[RecalledMemory] = []
        reflection = ""

        if use_memory:
            recalled = self.memory.recall(error_log, top_k=3)
            reflection = self.memory.reflect(
                f"What prior incidents, change events, and runbooks apply to this outage?\n{error_log}",
                recalled=recalled,
            )
            memory_context = "\n\n".join(
                f"[{m.memory_type.upper()} | {m.record_id} | score={m.score}] {m.text}"
                for m in recalled
            )
            user_prompt = (
                f"## Production Error Log\n```\n{error_log}\n```\n\n"
                f"## Recalled Hindsight Memories\n{memory_context or 'None'}\n\n"
                f"## Hindsight Reflection\n{reflection}\n\n"
                "Provide a crisp, grounded incident response plan."
            )
            mode = "after"
        else:
            user_prompt = (
                f"## Production Error Log\n```\n{error_log}\n```\n\n"
                "You have NO prior incident history or internal runbooks available. "
                "Triage based strictly on the log lines above."
            )
            mode = "before"

        result = self.llm.generate(
            system_prompt=self.SYSTEM_PROMPT,
            user_prompt=user_prompt,
            mode=mode,
            recalled=recalled,
        )
        return result, recalled, reflection


class DemoPrinter:
    """Clean console presenter using Rich when available, with plain-text fallback."""

    def __init__(self) -> None:
        self.console = Console() if RICH_AVAILABLE else None

    def banner(self, title: str, subtitle: str) -> None:
        if self.console:
            self.console.print(
                Panel.fit(
                    f"[bold cyan]{title}[/bold cyan]\n[dim]{subtitle}[/dim]",
                    border_style="cyan",
                )
            )
        else:
            print(f"\n=== {title} ===\n{subtitle}\n" + "=" * 60)

    def section(self, title: str, style: str = "bold yellow") -> None:
        if self.console:
            self.console.rule(f"[{style}]{title}[/{style}]")
        else:
            print(f"\n--- {title} ---")

    def panel(self, title: str, body: str, border: str = "blue", markdown: bool = False) -> None:
        if self.console:
            renderable: Any = Markdown(body) if markdown else Text(body)
            self.console.print(Panel(renderable, title=Text(title), border_style=border))
        else:
            print(f"\n[{title}]\n{body}\n")

    def status(self, agent: IncidentResponseAgent) -> None:
        fallback_chain = " -> ".join(agent.config.groq_models)
        groq_status = (
            "Configured (live API calls enabled)"
            if (agent.config.has_valid_groq_key() and not agent.config.offline_mode)
            else "Offline simulation fallback (set GROQ_API_KEY in .env for live Groq inference)"
        )
        info = (
            f"Memory Backend : {agent.memory.backend_label}\n"
            f"Fallback Note  : {agent.memory.fallback_reason or 'Connected cleanly'}\n"
            f"Groq Chain     : {fallback_chain}\n"
            f"Groq Mode      : {groq_status}"
        )
        self.panel("Runtime Diagnostics", info, border="magenta")

    def memory_table(self, recalled: list[RecalledMemory]) -> None:
        if not recalled:
            self.panel("Recalled Memories", "No memories found (cold-start memory bank).", border="red")
            return
        if self.console:
            table = Table(title="Hindsight Recall Results", box=box.ROUNDED, show_lines=True)
            table.add_column("ID", style="bold cyan", no_wrap=True)
            table.add_column("Type", style="green", no_wrap=True)
            table.add_column("Score", style="yellow", justify="right", no_wrap=True)
            table.add_column("Source", style="dim", no_wrap=True)
            table.add_column("Memory Snippet")
            for item in recalled:
                snippet = item.text if len(item.text) <= 170 else item.text[:167] + "..."
                table.add_row(item.record_id, item.memory_type, f"{item.score:.3f}", item.source, Text(snippet))
            self.console.print(table)
        else:
            for item in recalled:
                print(f"  - [{item.record_id}] ({item.memory_type}, score={item.score:.3f}, {item.source}): {item.text}")

    def comparison_table(self) -> None:
        if self.console:
            table = Table(title="Before Memory vs After Memory Comparison", box=box.ROUNDED, show_lines=True)
            table.add_column("Dimension", style="bold white")
            table.add_column("Before Memory (Stateless)", style="red")
            table.add_column("After Memory (Hindsight + Groq)", style="green")
            table.add_row(
                "Root Cause Identification",
                "Generic guess ('maybe traffic spike or app pool leak')",
                "Pinpoints reconcile-worker v2.19.0 + ENABLE_ASYNC_RECONCILE_V2=true",
            )
            table.add_row(
                "Runbook Grounding",
                "None — generic textbook advice",
                "Cites RB-PG-042 with exact pg_terminate_backend SQL & kubectl rollback",
            )
            table.add_row(
                "Safety Guardrails",
                "Suggests raising max_connections (risks repeat OOM crash)",
                "Explicitly blocks max_connections > 300 citing INC-2025-114 OOM",
            )
            table.add_row(
                "Escalation & Ownership",
                "Unknown",
                "Routes directly to #oncall-payments-db (@ananya-sre)",
            )
            self.console.print(table)
        else:
            print("\nBefore Memory: Generic guess, no runbook, risks OOM by raising max_connections.")
            print("After Memory : Cites INC-2025-114, DEPLOY-2026-889, and RB-PG-042 exact commands.")


def run_before_vs_after_demo(agent: IncidentResponseAgent, ui: DemoPrinter) -> None:
    """Runs the flagship Before Memory vs After Memory CLI demonstration."""
    ui.banner(
        "HackwithHyderabad 4.0 — Incident Response Agent",
        "Hindsight Memory (Retain -> Recall -> Reflect) + Groq Multi-Model Fallback",
    )
    ui.status(agent)

    # Start clean for the "Before Memory" phase so judges see genuine cold-start triage
    agent.memory.reset()

    ui.section("Incoming Production Alert (P1)", style="bold red")
    ui.panel("Production Error Logs (checkout-api / pgbouncer / postgres-primary)", SAMPLE_INCIDENT_LOG, border="red")

    # ---------------- BEFORE MEMORY ----------------
    ui.section("PHASE 1: BEFORE MEMORY (Stateless Triage)", style="bold red")
    t0 = time.perf_counter()
    before_res, _, _ = agent.triage(SAMPLE_INCIDENT_LOG, use_memory=False)
    dt_before = time.perf_counter() - t0
    ui.panel(
        f"Before Memory Output | model={before_res.model_used} | {dt_before:.2f}s",
        before_res.content + f"\n\n*Model attempts: {', '.join(before_res.attempts)}*",
        border="red",
        markdown=True,
    )

    # ---------------- RETAIN MEMORIES ----------------
    ui.section("PHASE 2: HINDSIGHT RETAIN (Ingesting Postmortems, Runbooks & Deploys)", style="bold blue")
    retained_lines: list[str] = []
    for item in DEMO_MEMORIES:
        backend_used = agent.memory.retain(
            content=item["content"],
            record_id=item["record_id"],
            memory_type=item["memory_type"],
            title=item["title"],
            tags=item["tags"],
        )
        retained_lines.append(f"- Retained **{item['record_id']}** ({item['memory_type']}) via `{backend_used}`: {item['title']}")
    ui.panel("Memory Bank Populated (4 Operational Records)", "\n".join(retained_lines), border="blue", markdown=True)

    # ---------------- AFTER MEMORY ----------------
    ui.section("PHASE 3: AFTER MEMORY (Hindsight Recall + Reflect + Groq Triage)", style="bold green")
    t1 = time.perf_counter()
    after_res, recalled, reflection = agent.triage(SAMPLE_INCIDENT_LOG, use_memory=True)
    dt_after = time.perf_counter() - t1

    ui.memory_table(recalled)
    ui.panel("Hindsight Reflect Synthesis", reflection, border="cyan")
    ui.panel(
        f"After Memory Output | model={after_res.model_used} | {dt_after:.2f}s",
        after_res.content + f"\n\n*Model attempts: {', '.join(after_res.attempts)}*",
        border="green",
        markdown=True,
    )

    # ---------------- COMPARISON ----------------
    ui.section("PHASE 4: IMPACT SUMMARY", style="bold cyan")
    ui.comparison_table()


def run_interactive(agent: IncidentResponseAgent, ui: DemoPrinter) -> None:
    """Interactive CLI mode to retain custom runbooks or triage live pasted logs."""
    ui.banner("Incident Response Agent — Interactive Mode", "Commands: :retain <text> | :recall <query> | :quit")
    ui.status(agent)
    if not agent.memory.local_store.records:
        for item in DEMO_MEMORIES:
            agent.memory.retain(
                content=item["content"],
                record_id=item["record_id"],
                memory_type=item["memory_type"],
                title=item["title"],
                tags=item["tags"],
            )

    while True:
        try:
            raw = input("\n[paste error log or command] > ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nExiting.")
            break
        if not raw:
            continue
        if raw in {":quit", ":exit", "exit", "quit"}:
            break
        if raw.startswith(":retain "):
            text = raw[len(":retain "):].strip()
            backend = agent.memory.retain(content=text, memory_type="manual")
            print(f"Retained into {backend}.")
            continue
        if raw.startswith(":recall "):
            q = raw[len(":recall "):].strip()
            ui.memory_table(agent.memory.recall(q, top_k=4))
            continue

        res, recalled, _ = agent.triage(raw, use_memory=True)
        ui.memory_table(recalled)
        ui.panel(f"Triage ({res.model_used})", res.content, border="green", markdown=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="HackwithHyderabad 4.0 Incident Response Agent (Hindsight Memory + Groq Fallback)",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        help="Path to an error log file to triage using retained memories.",
    )
    parser.add_argument(
        "--interactive",
        action="store_true",
        help="Start interactive triage/memory shell after loading demo memories.",
    )
    parser.add_argument(
        "--reset-memory",
        action="store_true",
        help="Clear local JSON fallback memory before running.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Force deterministic offline fallback (skip network calls to Groq and Hindsight).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config = AgentConfig.from_env(offline_mode=args.offline)
    agent = IncidentResponseAgent(config)
    ui = DemoPrinter()

    try:
        if args.reset_memory:
            agent.memory.reset()

        if args.log_file:
            if not args.log_file.exists():
                print(f"Error: log file not found: {args.log_file}", file=sys.stderr)
                return 1
            if not agent.memory.local_store.records:
                for item in DEMO_MEMORIES:
                    agent.memory.retain(
                        content=item["content"],
                        record_id=item["record_id"],
                        memory_type=item["memory_type"],
                        title=item["title"],
                        tags=item["tags"],
                    )
            log_text = args.log_file.read_text(encoding="utf-8", errors="replace")
            res, recalled, _ = agent.triage(log_text, use_memory=True)
            ui.status(agent)
            ui.memory_table(recalled)
            ui.panel(f"Triage ({res.model_used})", res.content, border="green", markdown=True)
            return 0

        if args.interactive:
            run_interactive(agent, ui)
            return 0

        run_before_vs_after_demo(agent, ui)
        return 0
    finally:
        agent.memory.close()


if __name__ == "__main__":
    raise SystemExit(main())
