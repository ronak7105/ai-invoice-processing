from __future__ import annotations

import os
import re
import threading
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


def normalize_identity(value) -> str | None:
    """Normalize vendor/invoice identity for stable duplicate detection."""
    if value is None:
        return None
    normalized = re.sub(r"[^a-z0-9]", "", str(value).casefold())
    return normalized or None


class InvoiceStore:
    """Supabase persistence with a thread-safe in-memory demo fallback."""

    def __init__(self):
        self.mode = "Supabase" if _secret("SUPABASE_URL") and _secret("SUPABASE_KEY") else "Local demo (session only)"
        self._records: list[dict] = []
        self._logs: list[dict] = []
        self._lock = threading.RLock()
        self._client = None
        if self.mode == "Supabase":
            try:
                from supabase import create_client
                self._client = create_client(_secret("SUPABASE_URL"), _secret("SUPABASE_KEY"))
            except Exception:
                self.mode = "Local demo (session only)"

    @staticmethod
    def _identity(extracted: dict) -> tuple[str | None, str | None]:
        return normalize_identity(extracted.get("vendor_name")), normalize_identity(extracted.get("invoice_number"))

    def find_duplicate(self, extracted: dict):
        vendor_norm, invoice_norm = self._identity(extracted)
        if not vendor_norm or not invoice_norm:
            return None
        if self._client:
            response = (self._client.table("invoice_identities").select("canonical_invoice_id")
                        .eq("vendor_name_normalized", vendor_norm)
                        .eq("invoice_number_normalized", invoice_norm)
                        .limit(1).execute())
            return response.data[0] if response.data else None
        with self._lock:
            return next((r for r in self._records
                         if r.get("vendor_name_normalized") == vendor_norm
                         and r.get("invoice_number_normalized") == invoice_norm), None)

    def get_po_summary(self, po_number: str | None, approved_po_amount: float | None = None) -> dict:
        if not po_number:
            return {"approved_po_amount": approved_po_amount, "previously_approved_amount": 0.0}
        if self._client:
            rows = (self._client.table("invoices").select("invoice_amount")
                    .eq("po_number", po_number).eq("final_decision", "APPROVED").execute().data)
            previous = sum(float(row.get("invoice_amount") or 0) for row in rows)
            return {"approved_po_amount": approved_po_amount, "previously_approved_amount": previous}
        with self._lock:
            previous = sum(float(row.get("invoice_amount") or 0) for row in self._records
                           if row.get("po_number") == po_number and row.get("final_decision") == "APPROVED")
        return {"approved_po_amount": approved_po_amount, "previously_approved_amount": previous}

    def refresh_result_billing(self, result: dict) -> dict | None:
        """Refresh a displayed result from current storage, not session snapshots."""
        extracted = result.get("extracted") or {}
        billing = result.get("billing") or {}
        po_number = extracted.get("po_number")
        po_amount = billing.get("approved_po_amount")
        current = float(extracted.get("total_amount") or 0)
        if not po_number or po_amount is None:
            return result

        records = self.list_invoices()
        vendor_norm, invoice_norm = self._identity(extracted)
        matching_identity = [row for row in records
                             if row.get("vendor_name_normalized") == vendor_norm
                             and row.get("invoice_number_normalized") == invoice_norm]
        if self._client and vendor_norm and invoice_norm and not matching_identity:
            # The database was reset or the result was never persisted; do not
            # keep presenting a stale session-state result as current.
            return None

        previous = sum(float(row.get("invoice_amount") or 0) for row in records
                       if row.get("po_number") == po_number and row.get("final_decision") == "APPROVED")
        if result.get("decision") == "APPROVED":
            previous -= sum(float(row.get("invoice_amount") or 0) for row in matching_identity
                            if row.get("final_decision") == "APPROVED")
            previous = max(previous, 0.0)
        duplicate = any(check.get("check") == "Duplicate invoice" and check.get("status") == "FAIL"
                        for check in result.get("checks", []))
        projected = previous if duplicate else previous + current
        billing.update({
            "previously_approved_amount": previous,
            "current_invoice_amount": current,
            "projected_cumulative_amount": projected,
            "remaining_po_balance": max(float(po_amount) - projected, 0.0),
            "excess_amount": max(projected - float(po_amount), 0.0),
        })
        result["billing"] = billing
        return result

    @staticmethod
    def _set_check(result: dict, name: str, status: str, explanation: str) -> None:
        for check in result.setdefault("checks", []):
            if check.get("check") == name:
                check.update(status=status, explanation=explanation)
                return
        result["checks"].append({"check": name, "status": status, "explanation": explanation})

    def _apply_commit_result(self, result: dict, data: dict) -> dict:
        billing = result.setdefault("billing", {})
        billing.update({key: data.get(key, billing.get(key)) for key in (
            "approved_po_amount", "previously_approved_amount", "current_invoice_amount",
            "projected_cumulative_amount", "accepted_cumulative_amount",
            "remaining_po_balance", "excess_amount"
        )})
        if data.get("duplicate"):
            result["decision"] = "REJECTED"
            result["explanation"] = "Duplicate invoice detected: the normalized vendor and invoice number were already submitted."
            self._set_check(result, "Duplicate invoice", "FAIL", result["explanation"])
        elif data.get("overbilling"):
            result["decision"] = "NEEDS REVIEW"
            result["explanation"] = (f"Cumulative PO billing would exceed the approved PO amount by "
                                      f"{float(data.get('excess_amount') or 0):,.2f}. "
                                      f"Previously approved {float(data.get('previously_approved_amount') or 0):,.2f} + "
                                      f"current invoice {float(data.get('current_invoice_amount') or 0):,.2f} = "
                                      f"{float(data.get('projected_cumulative_amount') or 0):,.2f}; "
                                      f"PO limit {float(data.get('approved_po_amount') or 0):,.2f}.")
            self._set_check(result, "Cumulative PO billing", "FAIL", result["explanation"])
        result["stages"].append({"stage": "Results saved to Supabase" if self._client else "Results saved to local demo store",
                                 "status": "completed", "details": f"Persisted in {self.mode}"})
        return result

    def finalize(self, result: dict) -> dict:
        """Persist one submission and atomically reserve approved PO balance."""
        extracted = result.get("extracted", {})
        vendor_norm, invoice_norm = self._identity(extracted)
        payload = dict(result)
        payload["vendor_name_normalized"] = vendor_norm
        payload["invoice_number_normalized"] = invoice_norm

        if self._client:
            response = self._client.rpc("finalize_invoice_result", {"p_invoice": payload}).execute()
            data = response.data or {}
            if isinstance(data, list):
                data = data[0] if data else {}
            return self._apply_commit_result(result, data)

        with self._lock:
            duplicate = (vendor_norm and invoice_norm and next((r for r in self._records
                         if r.get("vendor_name_normalized") == vendor_norm
                         and r.get("invoice_number_normalized") == invoice_norm), None))
            billing = result.setdefault("billing", {})
            po_amount = billing.get("approved_po_amount")
            previous = sum(float(row.get("invoice_amount") or 0) for row in self._records
                           if row.get("po_number") == extracted.get("po_number") and row.get("final_decision") == "APPROVED")
            current = float(extracted.get("total_amount") or 0)
            projected = previous if duplicate else previous + current
            excess = max(projected - float(po_amount or 0), 0.0) if po_amount is not None else 0.0
            effective_decision = result["decision"]
            overbilling = bool(not duplicate and effective_decision == "APPROVED" and excess > 0)
            data = {"duplicate": bool(duplicate), "overbilling": overbilling,
                    "approved_po_amount": po_amount, "previously_approved_amount": previous,
                    "current_invoice_amount": current, "projected_cumulative_amount": projected,
                    "accepted_cumulative_amount": previous + current if effective_decision == "APPROVED" and not overbilling and not duplicate else previous,
                    "remaining_po_balance": max(float(po_amount or 0) - projected, 0.0) if po_amount is not None else None,
                    "excess_amount": excess}
            result = self._apply_commit_result(result, data)
            if not duplicate:
                now = datetime.now(timezone.utc).isoformat()
                row = {"id": len(self._records) + 1, "invoice_number": extracted.get("invoice_number"),
                       "vendor_name": extracted.get("vendor_name"), "invoice_date": extracted.get("invoice_date"),
                       "po_number": extracted.get("po_number"), "invoice_amount": extracted.get("total_amount"),
                       "currency": extracted.get("currency"), "final_decision": result["decision"],
                       "decision_explanation": result["explanation"], "processing_timestamp": now,
                       "vendor_name_normalized": vendor_norm, "invoice_number_normalized": invoice_norm}
                self._records.append(row)
                self._logs.extend({"invoice_id": row["id"], "processing_stage": s["stage"], "status": s["status"],
                                   "timestamp": now, "details": s["details"]} for s in result["stages"])
            return result

    def save(self, result: dict) -> None:
        """Compatibility path for failed extraction results with no identity."""
        if result.get("extracted"):
            self.finalize(result)
            return
        now = datetime.now(timezone.utc).isoformat()
        row = {"id": len(self._records) + 1, "invoice_number": None, "vendor_name": None,
               "invoice_date": None, "po_number": None, "invoice_amount": None, "currency": None,
               "final_decision": result["decision"], "decision_explanation": result["explanation"],
               "processing_timestamp": now}
        with self._lock:
            self._records.append(row)

    def list_invoices(self):
        if self._client:
            return self._client.table("invoices").select("*").order("processing_timestamp", desc=True).execute().data
        with self._lock:
            return list(reversed(self._records))
