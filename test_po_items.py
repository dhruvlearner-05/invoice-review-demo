import unittest
from pathlib import Path
import json

from invoice_decisions import decide, open_ledger, remaining
from invoice_reader import _parse


class PurchaseOrderItems(unittest.TestCase):
    def test_price_quantity_and_partial_billing(self):
        orders = json.loads((Path(__file__).parent / "PS-1 sample data/purchase_orders.json").read_text())
        db = open_ledger()
        self.addCleanup(db.close)

        def check(number, po, quantity, rate, description="Workplace consumables kit"):
            total = quantity * rate
            invoice = _parse(f"""SUPPLIER
Aster Supplies
Invoice number: {number}
Issue date: 2026-11-26
Purchase order: {po}
DESCRIPTION
QTY
UNIT PRICE
AMOUNT
{description}
{quantity}
{rate:.2f}
{total:.2f}
Invoice total
INR {total:.2f}""")
            self.assertEqual(invoice.arithmetic["state"], "matched")
            return decide(db, orders, invoice)[1:]

        status, reason = check("A", "PO-102", 80, 990)
        self.assertEqual(status, "review")
        self.assertIn("990.00, PO 1,000.00", reason)
        status, reason = check("B", "PO-102", 81, 1000)
        self.assertEqual(status, "review")
        self.assertIn("Excess quantity: 1", reason)
        self.assertEqual(check("C", "PO-102", 80, 1000, "Other kit")[0], "review")
        self.assertEqual(remaining(db, orders[1]), 8000000)
        self.assertEqual(check("D", "PO-102", 79, 1000)[0], "approved")
        self.assertEqual(remaining(db, orders[1]), 100000)
        self.assertEqual(check("D2", "PO-102", 2, 1000)[0], "review")
        self.assertEqual(check("D3", "PO-102", 1, 1000)[0], "approved")
        self.assertEqual(remaining(db, orders[1]), 0)
        self.assertEqual(check("E", "PO-101", 60, 1000)[0], "approved")
        status, reason = check("F", "PO-101", 45, 1000)
        self.assertEqual(status, "review")
        self.assertIn("remaining 40", reason)
        self.assertEqual(check("G", "PO-101", 40, 1000)[0], "approved")
