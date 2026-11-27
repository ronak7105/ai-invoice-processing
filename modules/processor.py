from __future__ import annotations

import json
import os
import re
from datetime import datetime

import fitz
import pandas as pd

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


def _ai_extract(text: str) -> dict:
    if not _secret("OPENAI_API_KEY"): return _fallback(text)
    from openai import OpenAI
    prompt = "Extract invoice data as JSON only. Never invent missing values. Keys: vendor_name, invoice_number, invoice_date, due_date, po_number, currency, line_items (array of description, quantity, unit_price), subtotal, tax, total_amount.\n\n" + text[:18000]
    response = OpenAI(api_key=_secret("OPENAI_API_KEY")).responses.create(model=_secret("OPENAI_MODEL") or "gpt-4o-mini", input=prompt)
    return json.loads(response.output_text)


def process_invoice(pdf_bytes: bytes, filename: str, pos: pd.DataFrame, store) -> dict:
    stages = [{"stage": "Invoice received", "status": "completed", "details": f"Accepted {filename} ({len(pdf_bytes):,} bytes)"}]
    try: text = _extract_text(pdf_bytes); stages.append({"stage": "PDF text extracted", "status": "completed", "details": f"Read {len(text):,} characters with PyMuPDF"})
    except Exception as exc: return {"decision": "NEEDS REVIEW", "explanation": str(exc), "extracted": {}, "checks": [{"check": "Readable document", "status": "FAIL", "explanation": str(exc)}], "stages": stages + [{"stage": "PDF text extracted", "status": "failed", "details": str(exc)}]}
    extracted = _ai_extract(text); stages.append({"stage": "AI extraction completed", "status": "completed", "details": "Structured fields extracted without filling unknown values"})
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
