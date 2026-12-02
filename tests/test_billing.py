from __future__ import annotations

import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pandas as pd

from modules.processor import process_invoice
from modules.storage import InvoiceStore


def po_table(amount=100000, approved=True):
    return pd.DataFrame([{
        "po_number": "PO-101", "vendor_name": "Acme Office Supplies",
        "approved_vendor": approved, "currency": "INR", "po_amount": amount,
        "description": "Office supplies",
    }])


def invoice(number, amount, vendor="Acme Office Supplies"):
    return {"vendor_name": vendor, "invoice_number": number, "invoice_date": "2026-11-29",
            "due_date": "2026-12-29", "po_number": "PO-101", "currency": "INR",
            "line_items": [], "subtotal": amount, "tax": 0, "total_amount": amount}


class BillingRulesTest(unittest.TestCase):
    pdf = b"test invoice text"

    def run_invoice(self, store, data, pos=None):
        with patch("modules.processor._extract_text", return_value=self.pdf.decode()), \
             patch("modules.processor._gemini_extract", return_value=data):
            return process_invoice(self.pdf, f"{data['invoice_number']}.pdf", pos if pos is not None else po_table(), store)

    def test_same_invoice_twice_is_rejected_and_counted_once(self):
        store = InvoiceStore(); data = invoice("INV-001", 40000)
        first = self.run_invoice(store, data); second = self.run_invoice(store, data)
        self.assertEqual(first["decision"], "APPROVED")
        self.assertEqual(second["decision"], "REJECTED")
        self.assertEqual(len(store.list_invoices()), 1)

    def test_duplicate_submission_does_not_increase_cumulative_billing(self):
        store = InvoiceStore(); data = invoice("INV-001", 40000)
        self.run_invoice(store, data); self.run_invoice(store, data)
        self.assertEqual(store.get_po_summary("PO-101", 100000)["previously_approved_amount"], 40000)

    def test_split_invoices_with_different_amounts_are_approved(self):
        store = InvoiceStore()
        results = [self.run_invoice(store, invoice(number, amount)) for number, amount in (("INV-001", 40000), ("INV-002", 30000))]
        self.assertEqual([r["decision"] for r in results], ["APPROVED", "APPROVED"])
        self.assertEqual(results[-1]["billing"]["projected_cumulative_amount"], 70000)
        self.assertEqual(results[-1]["billing"]["remaining_po_balance"], 30000)
        self.assertEqual(store.get_po_summary("PO-101", 100000)["previously_approved_amount"], 70000)

    def test_billing_position_uses_current_invoice_in_projection(self):
        store = InvoiceStore()
        first = self.run_invoice(store, invoice("INV-001", 50000), po_table(120000))
        second = self.run_invoice(store, invoice("INV-002", 50000), po_table(120000))
        self.assertEqual(first["decision"], "APPROVED")
        self.assertEqual(second["billing"]["previously_approved_amount"], 50000)
        self.assertEqual(second["billing"]["current_invoice_amount"], 50000)
        self.assertEqual(second["billing"]["projected_cumulative_amount"], 100000)
        self.assertEqual(second["billing"]["remaining_po_balance"], 20000)
        self.assertEqual(second["billing"]["excess_amount"], 0)

    def test_displayed_result_refreshes_after_database_reset(self):
        store = InvoiceStore()
        result = self.run_invoice(store, invoice("INV-001", 50000), po_table(120000))
        store._records.clear()
        refreshed = store.refresh_result_billing(result)
        self.assertEqual(refreshed["billing"]["previously_approved_amount"], 0)
        self.assertEqual(refreshed["billing"]["projected_cumulative_amount"], 50000)
        self.assertEqual(refreshed["billing"]["remaining_po_balance"], 70000)

    def test_same_amount_different_invoice_numbers_are_not_duplicates(self):
        store = InvoiceStore()
        results = [self.run_invoice(store, invoice(number, 30000)) for number in ("INV-001", "INV-002")]
        self.assertEqual([r["decision"] for r in results], ["APPROVED", "APPROVED"])

    def test_exact_cumulative_total_is_approved(self):
        store = InvoiceStore()
        results = [self.run_invoice(store, invoice(number, amount)) for number, amount in (("INV-001", 40000), ("INV-002", 30000), ("INV-003", 30000))]
        self.assertEqual([r["decision"] for r in results], ["APPROVED", "APPROVED", "APPROVED"])
        self.assertEqual(results[-1]["billing"]["projected_cumulative_amount"], 100000)
        self.assertEqual(results[-1]["billing"]["remaining_po_balance"], 0)
        self.assertEqual(results[-1]["billing"]["excess_amount"], 0)
        self.assertEqual(results[-1]["billing"]["accepted_cumulative_amount"], 100000)

    def test_exceeding_remaining_balance_needs_review(self):
        store = InvoiceStore(); self.run_invoice(store, invoice("INV-001", 70000))
        result = self.run_invoice(store, invoice("INV-002", 40000))
        self.assertEqual(result["decision"], "NEEDS REVIEW")
        self.assertEqual(result["billing"]["projected_cumulative_amount"], 110000)
        self.assertEqual(result["billing"]["remaining_po_balance"], 0)
        self.assertEqual(result["billing"]["excess_amount"], 10000)
        self.assertIn("10,000.00", result["explanation"])
        self.assertEqual(store.get_po_summary("PO-101", 100000)["previously_approved_amount"], 70000)

    def test_rejected_invoice_does_not_increase_cumulative_total(self):
        store = InvoiceStore(); rejected = self.run_invoice(store, invoice("INV-001", 40000, "Acme Office Supplies"), po_table(100000, approved=False))
        self.assertEqual(rejected["decision"], "REJECTED")
        self.assertEqual(store.get_po_summary("PO-101", 100000)["previously_approved_amount"], 0)

    def test_concurrent_submissions_cannot_overapprove(self):
        store = InvoiceStore()
        data_by_text = {b"invoice-a": invoice("INV-A", 60000), b"invoice-b": invoice("INV-B", 60000)}

        def run(pdf):
            with patch("modules.processor._extract_text", return_value=pdf.decode()), \
                 patch("modules.processor._gemini_extract", side_effect=lambda text: data_by_text[pdf]):
                return process_invoice(pdf, pdf.decode(), po_table(), store)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, [b"invoice-a", b"invoice-b"]))
        self.assertEqual(sorted(r["decision"] for r in results), ["APPROVED", "NEEDS REVIEW"])
        self.assertEqual(store.get_po_summary("PO-101", 100000)["previously_approved_amount"], 60000)


if __name__ == "__main__":
    unittest.main()
