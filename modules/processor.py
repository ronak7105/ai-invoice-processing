from __future__ import annotations

import json
import os
import re
from typing import Optional

import fitz
import pandas as pd
from pydantic import BaseModel, Field, ValidationError

TOLERANCE = 0.02

def _secret(name: str):
    value = os.getenv(name)
    if value:
        return value
    try:
        import streamlit as st
        return st.secrets.get(name)
    except Exception:
        return None


class LineItem(BaseModel):
    description: Optional[str] = None
    quantity: Optional[float] = None
    unit_price: Optional[float] = None


class InvoiceExtraction(BaseModel):
    vendor_name: Optional[str] = None
    invoice_number: Optional[str] = None
    invoice_date: Optional[str] = None
    due_date: Optional[str] = None
    po_number: Optional[str] = None
    currency: Optional[str] = None
    line_items: list[LineItem] = Field(default_factory=list)
    subtotal: Optional[float] = None
    tax: Optional[float] = None
    total_amount: Optional[float] = None


def _extract_text(pdf_bytes: bytes) -> str:
    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    text = "\n".join(p.get_text() for p in doc).strip()
    if not text:
        try:
            import pytesseract
            from PIL import Image
            text = "\n".join(pytesseract.image_to_string(Image.frombytes("RGB", [p.rect.width, p.rect.height], p.get_pixmap().samples)) for p in doc)
        except Exception:
            pass
    if not text: raise ValueError("The PDF contains no readable text. Please upload a text PDF or a scanned PDF with a readable image.")
    return text


def _fallback(text: str) -> dict:
    def find(pattern):
        m = re.search(pattern, text, re.I); return m.group(1).strip() if m else None
    amount = find(r"(?:^|\n)\s*(?:total|amount due)\s*:\s*(?:INR|I|₹|Rs\.?|[$])?\s*([\d,]+(?:\.\d+)?)")
    return {"vendor_name": find(r"vendor\s*:\s*(.+)"), "invoice_number": find(r"invoice\s*(?:number|no)\s*:\s*(.+)"), "invoice_date": find(r"invoice date\s*:\s*(.+)"), "due_date": find(r"due date\s*:\s*(.+)"), "po_number": find(r"po\s*(?:number|no)\s*:\s*(.+)"), "currency": find(r"currency\s*:\s*(\w+)"), "line_items": [], "subtotal": None, "tax": None, "total_amount": float(amount.replace(",", "")) if amount else None}


def _gemini_extract(text: str) -> dict:
    """Extract and validate invoice data with Google's official Gen AI SDK."""
    api_key = _secret("GEMINI_API_KEY")
    if not api_key:
        if str(_secret("GEMINI_DEMO_MODE")).lower() in {"1", "true", "yes"}:
            return _fallback(text)
        raise RuntimeError("GEMINI_API_KEY is not configured. Add it in Streamlit Secrets before processing invoices.")
    try:
        from google import genai
        from google.genai import types
        client = genai.Client(api_key=api_key)
        prompt = ("Extract the invoice into the supplied schema. Never invent values: use null for unknown scalar fields and an empty array when line items are not present. "
                  "Preserve dates as YYYY-MM-DD when unambiguous. Return only structured JSON.\n\nInvoice text:\n" + text[:18000])
        response = client.models.generate_content(
            model=_secret("GEMINI_MODEL") or "gemini-2.5-flash-lite",
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=InvoiceExtraction,
                temperature=0,
            ),
        )
        raw = response.text
        if not raw:
            raise ValueError("Gemini returned an empty response")
        return InvoiceExtraction.model_validate_json(raw).model_dump()
    except ValidationError as exc:
        raise RuntimeError(f"Gemini returned malformed invoice JSON: {exc}") from exc
    except Exception as exc:
        message = str(exc)
        lowered = message.lower()
        if "429" in lowered or "resource_exhausted" in lowered or "quota" in lowered:
            raise RuntimeError("Gemini free-tier quota is exhausted. Check AI Studio rate limits and retry later.") from exc
        if "401" in lowered or "403" in lowered or "api key" in lowered or "permission" in lowered:
            raise RuntimeError("Gemini API key is invalid or lacks permission for the selected model.") from exc
        raise RuntimeError(f"Gemini extraction failed due to a network or service error: {message}") from exc


def process_invoice(pdf_bytes: bytes, filename: str, pos: pd.DataFrame, store) -> dict:
    stages = [{"stage": "Invoice received", "status": "completed", "details": f"Accepted {filename} ({len(pdf_bytes):,} bytes)"}]
    try: text = _extract_text(pdf_bytes); stages.append({"stage": "PDF text extracted", "status": "completed", "details": f"Read {len(text):,} characters with PyMuPDF"})
    except Exception as exc: return {"decision": "NEEDS REVIEW", "explanation": str(exc), "extracted": {}, "checks": [{"check": "Readable document", "status": "FAIL", "explanation": str(exc)}], "stages": stages + [{"stage": "PDF text extracted", "status": "failed", "details": str(exc)}]}
    try:
        extracted = _gemini_extract(text)
        extraction_mode = "Gemini structured JSON" if _secret("GEMINI_API_KEY") else "Explicit local demo mode"
        stages.append({"stage": "AI extraction completed", "status": "completed", "details": f"{extraction_mode}; unknown values remain null"})
    except Exception as exc:
        explanation = str(exc)
        stages.append({"stage": "AI extraction completed", "status": "failed", "details": explanation})
        result = {"decision": "NEEDS REVIEW", "explanation": explanation, "extracted": {}, "checks": [{"check": "AI extraction", "status": "FAIL", "explanation": explanation}], "stages": stages}
        try:
            store.save(result)
            result["stages"].append({"stage": "Results saved to Supabase", "status": "completed", "details": f"Persisted in {store.mode}"})
        except Exception as save_exc:
            result["stages"].append({"stage": "Results saved to Supabase", "status": "failed", "details": str(save_exc)})
        return result
    checks = []
    required = ["vendor_name", "invoice_number", "invoice_date", "po_number", "currency", "total_amount"]
    missing = [f for f in required if not extracted.get(f)]
    checks.append({"check": "Required information", "status": "FAIL" if missing else "PASS", "explanation": f"Missing: {', '.join(missing)}" if missing else "All required fields present"})
    po = pos[pos.po_number.astype(str).str.upper() == str(extracted.get("po_number", "")).upper()]
    stages.append({"stage": "Purchase order matched", "status": "completed", "details": f"{len(po)} matching PO record(s)"})
    if po.empty: checks.append({"check": "PO match", "status": "FAIL", "explanation": "No matching purchase order found"})
    else:
        row = po.iloc[0]; approved = str(row.approved_vendor).lower() == "true"
        checks += [{"check": "Approved vendor", "status": "PASS" if approved else "FAIL", "explanation": "Vendor is approved" if approved else "Vendor is not approved"}, {"check": "Currency", "status": "PASS" if str(row.currency).upper() == str(extracted.get("currency")).upper() else "FAIL", "explanation": f"PO currency {row.currency}; invoice currency {extracted.get('currency')}"}]
        amount = float(extracted.get("total_amount") or 0); po_amount = float(row.po_amount); delta = abs(amount - po_amount) / po_amount if po_amount else 1
        checks.append({"check": "Amount tolerance", "status": "PASS" if delta <= TOLERANCE else "FAIL", "explanation": f"PO {po_amount:,.2f}; invoice {amount:,.2f}; variance {delta:.2%}"})
    duplicate = any(str(r.get("invoice_number")) == str(extracted.get("invoice_number")) and extracted.get("invoice_number") for r in store.list_invoices())
    checks.append({"check": "Duplicate invoice", "status": "FAIL" if duplicate else "PASS", "explanation": "Invoice number already processed" if duplicate else "No prior invoice with this number"})
    stages += [{"stage": "Information validated", "status": "completed", "details": f"{len(checks)} business checks evaluated"}, {"stage": "Business rules executed", "status": "completed", "details": "2% amount tolerance applied"}]
    failures = [c for c in checks if c["status"] == "FAIL"]
    hard_reject = duplicate or any(c["check"] == "Approved vendor" and c["status"] == "FAIL" for c in checks)
    decision = "REJECTED" if hard_reject else "NEEDS REVIEW" if failures else "APPROVED"
    explanation = ("Duplicate invoice detected." if duplicate else "Vendor is not approved." if hard_reject else "; ".join(c["explanation"] for c in failures) if failures else "All required fields, PO checks, and tolerance rules passed.")
    stages.append({"stage": "Decision generated", "status": "completed", "details": f"{decision}: {explanation}"})
    result = {"decision": decision, "explanation": explanation, "extracted": extracted, "checks": checks, "stages": stages + [{"stage": "Results saved to Supabase", "status": "completed", "details": f"Persisted in {store.mode}"}]}
    store.save(result); return result
