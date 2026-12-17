"""
HackwithHyderabad 4.0 — Streamlit UI for Incident Response Agent
Wraps `agent.py` to showcase Before Memory vs After Memory (Hindsight + Groq).
"""

from __future__ import annotations

import os
import time
import streamlit as st

from agent import (
    DEMO_MEMORIES,
    SAMPLE_INCIDENT_LOG,
    AgentConfig,
    IncidentResponseAgent,
)


COMPARISON_ROWS = [
    {
        "Dimension": "Root Cause Identification",
        "Before Memory (Stateless)": "Generic guess ('traffic spike or undersized pool')",
        "After Memory (Hindsight + Groq)": "Pinpoints reconcile-worker v2.19.0 + ENABLE_ASYNC_RECONCILE_V2=true",
    },
    {
        "Dimension": "Runbook Grounding",
        "Before Memory (Stateless)": "None — generic textbook advice",
        "After Memory (Hindsight + Groq)": "Cites RB-PG-042 with exact pg_terminate_backend SQL & kubectl rollback",
    },
    {
        "Dimension": "Safety Guardrails",
        "Before Memory (Stateless)": "May suggest scaling pool / raising max_connections (OOM risk)",
        "After Memory (Hindsight + Groq)": "Explicitly blocks max_connections > 300 citing INC-2025-114 OOM",
    },
    {
        "Dimension": "Escalation & Ownership",
        "Before Memory (Stateless)": "Generic DBA / on-call guess",
        "After Memory (Hindsight + Groq)": "Routes directly to RB-PG-042 owner (@ananya-sre / #oncall-payments-db)",
    },
]


def sync_streamlit_secrets() -> None:
    """Copy top-level string secrets from st.secrets into os.environ when deployed on Streamlit Cloud."""
    try:
        for key, value in st.secrets.items():
            if isinstance(value, str) and value.strip() and not os.environ.get(key):
                os.environ[key] = value.strip()
    except Exception:
        # No secrets.toml present locally; rely on .env or environment variables
        pass


def run_triage_workflow(log_text: str, offline_mode: bool) -> dict:
    """Execute Before Memory -> Hindsight Retain -> After Memory using IncidentResponseAgent."""
    sync_streamlit_secrets()
    config = AgentConfig.from_env(offline_mode=offline_mode)
    agent = IncidentResponseAgent(config)
    try:
        agent.memory.reset()

        t0 = time.perf_counter()
        before_res, _, _ = agent.triage(log_text, use_memory=False)
        dt_before = time.perf_counter() - t0

        retained_records = []
        for item in DEMO_MEMORIES:
            backend_used = agent.memory.retain(
                content=item["content"],
                record_id=item["record_id"],
                memory_type=item["memory_type"],
                title=item["title"],
                tags=item["tags"],
            )
            retained_records.append(
                {
                    "ID": item["record_id"],
                    "Type": item["memory_type"],
                    "Title": item["title"],
                    "Backend": backend_used,
                }
            )

        t1 = time.perf_counter()
        after_res, recalled, reflection = agent.triage(log_text, use_memory=True)
        dt_after = time.perf_counter() - t1

        return {
            "backend_label": agent.memory.backend_label,
            "fallback_reason": agent.memory.fallback_reason,
            "groq_chain": " -> ".join(config.groq_models),
            "before_res": before_res,
            "dt_before": dt_before,
            "retained_records": retained_records,
            "after_res": after_res,
            "dt_after": dt_after,
            "recalled": recalled,
            "reflection": reflection,
        }
    finally:
        agent.memory.close()


def main() -> None:
    st.set_page_config(
        page_title="HackwithHyderabad 4.0 — Incident Response Agent",
        page_icon="🚨",
        layout="wide",
    )

    st.title("🚨 HackwithHyderabad 4.0 — Incident Response Agent")
    st.caption(
        "Before Memory vs After Memory Demo powered by **Hindsight Memory** "
        "(`Retain → Recall → Reflect`) and **Groq** multi-model fallback."
    )

    with st.sidebar:
        st.subheader("Runtime Settings")
        offline_mode = st.toggle(
            "Force Offline Simulation Mode",
            value=False,
            help="Skip live Groq and Hindsight calls and use deterministic local fallbacks.",
        )
        sync_streamlit_secrets()
        preview_cfg = AgentConfig.from_env(offline_mode=offline_mode)
        st.markdown(f"**Groq Fallback Chain:**\n`{' → '.join(preview_cfg.groq_models)}`")
        st.markdown(f"**Hindsight Endpoint:**\n`{preview_cfg.hindsight_base_url}`")
        st.markdown(f"**Memory Bank:**\n`{preview_cfg.hindsight_bank_id}`")
        st.markdown(
            f"**Groq Key Status:** "
            f"{'Configured' if (preview_cfg.has_valid_groq_key() and not offline_mode) else 'Offline / Fallback'}"
        )

    error_log = st.text_area(
        "Production Error Logs",
        value=SAMPLE_INCIDENT_LOG,
        height=175,
        help="Default logs simulate a Postgres/PgBouncer pool exhaustion triggered by reconcile-worker.",
    )

    run_clicked = st.button("Run Incident Triage", type="primary", use_container_width=True)

    if run_clicked:
        if not error_log.strip():
            st.warning("Please paste production error logs before running triage.")
            return

        with st.spinner("Running Before Memory vs After Memory triage (Hindsight + Groq)..."):
            result = run_triage_workflow(error_log.strip(), offline_mode=offline_mode)
        st.session_state["triage_result"] = result

    result = st.session_state.get("triage_result")
    if not result:
        st.info("Click **Run Incident Triage** to compare stateless triage against Hindsight memory-grounded triage.")
        return

    st.success(
        f"**Memory Backend:** `{result['backend_label']}` | "
        f"**Status:** {result['fallback_reason'] or 'Connected cleanly'}"
    )

    m1, m2, m3 = st.columns(3)
    m1.metric("Before Memory Model", result["before_res"].model_used, f"{result['dt_before']:.2f}s")
    m2.metric("After Memory Model", result["after_res"].model_used, f"{result['dt_after']:.2f}s")
    m3.metric("Memories Recalled", str(len(result["recalled"])), "from 4 retained records")

    st.divider()
    st.subheader("Before Memory vs After Memory Triage")
    col_before, col_after = st.columns(2)

    with col_before:
        st.markdown("### ❌ Before Memory (Stateless)")
        st.caption(f"Attempts: {', '.join(result['before_res'].attempts)}")
        with st.container(border=True):
            st.markdown(result["before_res"].content)

    with col_after:
        st.markdown("### ✅ After Memory (Hindsight + Groq)")
        st.caption(f"Attempts: {', '.join(result['after_res'].attempts)}")
        with st.container(border=True):
            st.markdown(result["after_res"].content)

    st.divider()
    st.subheader("Hindsight Memory Trace (`Retain → Recall → Reflect`)")

    with st.expander("1. Retained Operational Records (4)", expanded=False):
        st.table(result["retained_records"])

    with st.expander("2. Recalled Memories", expanded=True):
        if result["recalled"]:
            recall_rows = [
                {
                    "ID": m.record_id,
                    "Type": m.memory_type,
                    "Score": f"{m.score:.3f}",
                    "Source": m.source,
                    "Snippet": m.text if len(m.text) <= 220 else m.text[:217] + "...",
                }
                for m in result["recalled"]
            ]
            st.table(recall_rows)
        else:
            st.warning("No memories recalled.")

    with st.expander("3. Hindsight Reflect Synthesis", expanded=True):
        st.markdown(result["reflection"])

    st.divider()
    st.subheader("Before Memory vs After Memory Comparison")
    st.table(COMPARISON_ROWS)


if __name__ == "__main__":
    main()
