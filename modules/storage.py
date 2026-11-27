from __future__ import annotations

import os
from datetime import datetime, timezone

def _secret(name: str):
    value = os.getenv(name)
    if value:
        return value
    try:
        import streamlit as st
        return st.secrets.get(name)
    except Exception:
        return None


class InvoiceStore:
    """Supabase persistence with an explicit in-memory demo fallback."""
    def __init__(self):
        self.mode = "Supabase" if _secret("SUPABASE_URL") and _secret("SUPABASE_KEY") else "Local demo (session only)"
        self._records = []
        self._checks = []
        self._logs = []
        self._client = None
        if self.mode == "Supabase":
            try:
                from supabase import create_client
                self._client = create_client(_secret("SUPABASE_URL"), _secret("SUPABASE_KEY"))
            except Exception:
                self.mode = "Local demo (session only)"

    def save(self, result: dict) -> None:
        now = datetime.now(timezone.utc).isoformat()
        row = {"invoice_number": result["extracted"].get("invoice_number"), "vendor_name": result["extracted"].get("vendor_name"), "invoice_date": result["extracted"].get("invoice_date"), "po_number": result["extracted"].get("po_number"), "invoice_amount": result["extracted"].get("total_amount"), "currency": result["extracted"].get("currency"), "final_decision": result["decision"], "decision_explanation": result["explanation"], "processing_timestamp": now}
        if self._client:
            saved = self._client.table("invoices").insert(row).execute(); invoice_id = saved.data[0]["id"] if saved.data else None
            if invoice_id:
                self._client.table("validation_results").insert([{"invoice_id": invoice_id, "check_name": c["check"], "status": c["status"], "explanation": c["explanation"]} for c in result["checks"]]).execute()
                self._client.table("processing_logs").insert([{"invoice_id": invoice_id, "processing_stage": s["stage"], "status": s["status"], "details": s["details"]} for s in result["stages"]]).execute()
        else:
            row["id"] = len(self._records) + 1; self._records.append(row)
        self._logs.extend({"invoice_id": row.get("id"), "processing_stage": s["stage"], "status": s["status"], "timestamp": now, "details": s["details"]} for s in result["stages"])

    def list_invoices(self):
        if self._client: return self._client.table("invoices").select("*").order("processing_timestamp", desc=True).execute().data
        return list(reversed(self._records))
