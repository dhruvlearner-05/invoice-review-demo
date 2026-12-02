import json
import unittest
from pathlib import Path

from invoice_decisions import decide, open_ledger, remaining
from invoice_reader import _parse


EXAMPLE = """SUPPLIER
Aster Supplies
Invoice number: AR-1
Issue date: 2026-11-26
Purchase order: PO-101
Description
Qty
Unit price
Discount
Amount
Office kits
2
100.00
10%
180.00
Subtotal
180.00
Discount
INR 20.00
Sales tax (5%)
INR 8.00
Invoice total
INR 168.00"""


class InvoiceArithmetic(unittest.TestCase):
    def test_discount_and_tax(self):
        result = _parse(EXAMPLE).arithmetic
        self.assertEqual(result["state"], "matched")
        self.assertIn("Calculated total INR 168.00", result["detail"])

    def test_incorrect_components_and_total(self):
        orders = json.loads((Path(__file__).parent / "PS-1 sample data/purchase_orders.json").read_text())
        db = open_ledger()
        self.addCleanup(db.close)
        for old, new, evidence in [
            ("INR 168.00", "INR 169.00", "minus calculated) INR 1.00"),
            ("INR 8.00", "INR 9.00", "Printed sales tax differs"),
            ("10%\n180.00", "10%\n190.00", "Line 1 calculates to 180.00"),
        ]:
            with self.subTest(old=old):
                _, status, detail = decide(db, orders, _parse(EXAMPLE.replace(old, new)))
                self.assertEqual(status, "review")
                self.assertIn(evidence, detail)
                self.assertEqual(remaining(db, orders[0]), 10000000)
