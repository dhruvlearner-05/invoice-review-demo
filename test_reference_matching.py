import json
import unittest
from pathlib import Path

from invoice_decisions import decide, open_ledger, remaining
from invoice_normalization import invoice_ref, possible_po
from invoice_reader import read_invoice


class ReferenceMatching(unittest.TestCase):
    def test_demo_and_legacy_duplicate(self):
        data = Path(__file__).parent / "PS-1 sample data"
        docs = data / "Reference matching"
        orders = json.loads((data / "purchase_orders.json").read_text())
        db = open_ledger()
        self.addCleanup(db.close)
        invoice = read_invoice(docs / "01-exact.pdf")
        events = []
        self.assertEqual(decide(db, orders, invoice, report=events.append)[1], "approved")
        self.assertTrue(any("P.O. 0101 → PO-101" in event for event in events))
        # Previously written approval keys retained the original separators.
        db.execute("UPDATE runs SET number='nm/2026/001' WHERE id=1")
        db.commit()
        duplicate = read_invoice(docs / "02-reformatted-duplicate.pdf")
        self.assertEqual(decide(db, orders, duplicate)[1], "duplicate")
        ambiguous = read_invoice(docs / "03-ambiguous-po.pdf")
        _, status, detail = decide(db, orders, ambiguous)
        self.assertEqual(status, "review")
        self.assertIn("PO-101, PO-102", detail)
        self.assertEqual(remaining(db, orders[0]), 9000000)
        self.assertEqual(remaining(db, orders[1]), 8000000)

    def test_conservative_reference_rules(self):
        self.assertEqual(len({invoice_ref(n) for n in ("INV-002", "Inv/2026/002", "002/26")}), 3)
        self.assertTrue(possible_po("PO-1O1", "PO-101"))
