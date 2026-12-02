"""Zamp Invoice Intelligence - single Streamlit entry point."""
from __future__ import annotations

import io
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

from modules.processor import process_invoice
from modules.storage import InvoiceStore

st.set_page_config(page_title="Zamp Invoice Intelligence", page_icon="🧾", layout="wide")

ROOT = Path(__file__).parent
PO_PATH = ROOT / "purchase_orders.csv"


@st.cache_data
def load_pos() -> pd.DataFrame:
    return pd.read_csv(PO_PATH)


def css() -> None:
    st.markdown("""
    <style>
    .stApp { background: #f7f9fc; }
    [data-testid="stSidebar"] { background: #101828; }
    [data-testid="stSidebar"] * { color: #eef4ff; }
    .hero { background: linear-gradient(135deg,#123b8e,#2563eb); color:white; padding:28px 32px; border-radius:18px; margin-bottom:22px; }
    .hero h1 { margin:0; font-size:2.1rem; } .hero p { margin:8px 0 0; opacity:.85; }
    .decision { padding:18px 22px; border-radius:14px; font-size:1.35rem; font-weight:700; margin:12px 0; }
    .approved { background:#dcfce7; color:#166534; } .rejected { background:#fee2e2; color:#991b1b; } .review { background:#fef3c7; color:#92400e; }
    .stage { padding:8px 12px; border-left:4px solid #2563eb; background:white; margin:5px 0; border-radius:4px; }
    </style>
    """, unsafe_allow_html=True)


def stage_view(stages: list[dict]) -> None:
    for s in stages:
        icon = "✅" if s["status"] == "completed" else "⚠️"
        st.markdown(f'<div class="stage">{icon} <b>{s["stage"]}</b> — {s["details"]}</div>', unsafe_allow_html=True)


def render_result(result: dict) -> None:
    d = result["decision"].lower().replace("needs review", "review")
    st.markdown(f'<div class="decision {d}">{result["decision"]} &nbsp; <small>{result["explanation"]}</small></div>', unsafe_allow_html=True)
    billing = result.get("billing") or {}
    if billing.get("approved_po_amount") is not None:
        st.subheader("PO billing position")
        metrics = st.columns(6)
        metric_values = [
            ("Approved PO amount", billing.get("approved_po_amount")),
            ("Previously approved", billing.get("previously_approved_amount")),
            ("Current invoice", billing.get("current_invoice_amount")),
            ("Cumulative projection", billing.get("projected_cumulative_amount")),
            ("Remaining balance", billing.get("remaining_po_balance")),
            ("Excess amount", billing.get("excess_amount")),
        ]
        for column, (label, value) in zip(metrics, metric_values):
            column.metric(label, f"{float(value or 0):,.2f}")
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Extracted invoice")
        st.json(result["extracted"])
    with c2:
        st.subheader("Validation checks")
        st.dataframe(pd.DataFrame(result["checks"]), use_container_width=True, hide_index=True)
    st.subheader("Execution trace")
    stage_view(result["stages"])


def process_page(store: InvoiceStore, pos: pd.DataFrame) -> None:
    st.header("Process invoice")
    st.caption("Upload a PDF or run one of the prepared demonstrations. Python rules control the final decision; AI is used only for extraction.")
    demo = st.selectbox("Quick demo", ["Upload a PDF", "Happy path", "Duplicate invoice", "Amount mismatch", "Missing information", "Unapproved vendor"])
    uploaded = st.file_uploader("Invoice PDF", type=["pdf"], disabled=demo != "Upload a PDF")
    if demo != "Upload a PDF":
        sample = ROOT / "sample_invoices" / {
            "Happy path": "happy_path.pdf", "Duplicate invoice": "duplicate_invoice.pdf",
            "Amount mismatch": "amount_mismatch.pdf", "Missing information": "missing_information.pdf",
            "Unapproved vendor": "unapproved_vendor.pdf",
        }[demo]
        uploaded = io.BytesIO(sample.read_bytes()); uploaded.name = sample.name
        st.info(f"Loaded demonstration file: {sample.name}")
    if uploaded:
        st.download_button("Download selected PDF", uploaded.getvalue(), uploaded.name, "application/pdf")
        if st.button("Run processing pipeline", type="primary"):
            with st.spinner("Running invoice pipeline..."):
                result = process_invoice(uploaded.getvalue(), uploaded.name, pos, store)
            st.session_state["last_result"] = result
    if st.session_state.get("last_result"):
        current_result = store.refresh_result_billing(st.session_state["last_result"])
        if current_result is None:
            st.session_state.pop("last_result", None)
            st.info("This result is no longer present in the current database. Process the invoice again to refresh it.")
        else:
            st.session_state["last_result"] = current_result
            render_result(current_result)


def dashboard(store: InvoiceStore) -> None:
    st.header("Dashboard")
    records = store.list_invoices()
    df = pd.DataFrame(records)
    totals = {"Total processed": len(df), "Approved": 0, "Rejected": 0, "Pending review": 0}
    if not df.empty:
        counts = df["final_decision"].value_counts().to_dict(); totals.update({"Approved": counts.get("APPROVED", 0), "Rejected": counts.get("REJECTED", 0), "Pending review": counts.get("NEEDS REVIEW", 0)})
    cols = st.columns(4)
    for col, (label, value) in zip(cols, totals.items()): col.metric(label, value)
    if not df.empty:
        left, right = st.columns(2)
        with left: st.plotly_chart(px.pie(df, names="final_decision", title="Decision mix", hole=.55), use_container_width=True)
        with right: st.subheader("Recent activity"); st.dataframe(df.head(10), use_container_width=True, hide_index=True)
    else: st.info("No invoices processed in this session yet. Use Process invoice to begin.")


def history(store: InvoiceStore) -> None:
    st.header("Invoice history")
    df = pd.DataFrame(store.list_invoices())
    if df.empty: st.info("No saved invoice records yet."); return
    q = st.text_input("Search invoice number, vendor, or PO")
    status = st.multiselect("Decision", sorted(df["final_decision"].unique()), default=list(sorted(df["final_decision"].unique())))
    view = df[df.final_decision.isin(status)]
    if q: view = view[view.astype(str).apply(lambda x: x.str.contains(q, case=False).any(), axis=1)]
    st.dataframe(view, use_container_width=True, hide_index=True)


def purchase_orders(pos: pd.DataFrame) -> None:
    st.header("Purchase orders")
    q = st.text_input("Search POs")
    view = pos[pos.astype(str).apply(lambda x: x.str.contains(q, case=False).any(), axis=1)] if q else pos
    st.dataframe(view, use_container_width=True, hide_index=True)


def scenarios(store: InvoiceStore, pos: pd.DataFrame) -> None:
    st.header("Test scenarios")
    st.caption("These are deterministic fixtures for the four required edge cases. Run them individually or use the Process invoice page for a narrated pipeline trace.")
    cases = [("Duplicate invoice", "duplicate_invoice.pdf", "REJECTED"), ("Amount mismatch", "amount_mismatch.pdf", "NEEDS REVIEW"), ("Missing information", "missing_information.pdf", "NEEDS REVIEW"), ("Unapproved vendor", "unapproved_vendor.pdf", "REJECTED")]
    for label, filename, expected in cases:
        with st.container(border=True):
            a, b, c = st.columns([3, 2, 1]); a.write(f"**{label}**"); b.caption(f"Expected: {expected}")
            if c.button("Run", key=filename):
                st.session_state["scenario_result"] = process_invoice((ROOT / "sample_invoices" / filename).read_bytes(), filename, pos, store)
    if st.session_state.get("scenario_result"):
        current_result = store.refresh_result_billing(st.session_state["scenario_result"])
        if current_result is not None:
            st.session_state["scenario_result"] = current_result
            render_result(current_result)


def main() -> None:
    css(); st.markdown('<div class="hero"><h1>🧾 Invoice Intelligence</h1><p>AI-assisted AP decisions with an auditable business-rule trail.</p></div>', unsafe_allow_html=True)
    pos = load_pos()
    if "invoice_store" not in st.session_state: st.session_state["invoice_store"] = InvoiceStore()
    store = st.session_state["invoice_store"]
    with st.sidebar:
        st.markdown("## Zamp AP Console"); page = st.radio("Navigate", ["Dashboard", "Process invoice", "Invoice history", "Purchase orders", "Test scenarios"])
        st.divider(); st.caption(f"Storage: {store.mode}"); st.caption("Tolerance: 2%")
    # Keep routing as statements. A bare conditional expression here evaluates
    # to the selected page function's None return value, which Streamlit magic
    # renders as a visible "None" at the bottom of every page.
    if page == "Dashboard":
        dashboard(store)
    elif page == "Process invoice":
        process_page(store, pos)
    elif page == "Invoice history":
        history(store)
    elif page == "Purchase orders":
        purchase_orders(pos)
    elif page == "Test scenarios":
        scenarios(store, pos)


if __name__ == "__main__": main()
