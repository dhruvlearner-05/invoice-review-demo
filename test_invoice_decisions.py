"""Replay the sample PDFs against a fresh ledger with python -m unittest -v."""

import json
import unittest
from pathlib import Path

from invoice_reader import read_invoice

from invoice_decisions import decide, open_ledger, remaining


DATA = Path(__file__).parent / "PS-1 sample data"


class InvoiceSequence(unittest.TestCase):
    def test_four_pdf_uploads(self):
        orders = json.loads((DATA / "purchase_orders.json").read_text())
        db = open_ledger()
        self.addCleanup(db.close)
        cases = [
            ("INV-001.pdf", "approved", "INR 100,000.00 -> INR 40,000.00"),
            ("Aster-resubmission.pdf", "duplicate", "Previously approved in run 1"),
            ("INV-002.pdf", "review", "Exceeds INR 40,000.00 available by INR 5,000.00"),
            ("INV-003.pdf", "review", "Missing PO. Open candidates: PO-101, PO-102"),
        ]
        for filename, expected, evidence in cases:
            with self.subTest(filename=filename):
                run, status, reason = decide(db, orders, read_invoice(DATA / filename), filename)
                self.assertEqual(status, expected)
                self.assertIn(evidence, reason)
                balances = {o["po_number"]: remaining(db, o) for o in orders}
                self.assertEqual(balances, {"PO-101": 4000000, "PO-102": 8000000})
                print(f"Run {run} | {filename} | {status} | {reason}")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 4)


if __name__ == "__main__":
    unittest.main()
