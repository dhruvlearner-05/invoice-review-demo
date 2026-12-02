# Invoice Review Demo

[Open the live Streamlit app](https://invoice-review-demo-8n4vfzvxh5svfvzahopcp2.streamlit.app/)

An accounts payable analyst uploads an invoice, follows its checks against a purchase order (PO), and sees why it was approved, flagged as a duplicate, or held for review. The app accepts text PDFs, scanned PDFs, and PNG or JPEG images. The included invoices and purchase orders are fictional.

## Try a three-invoice demo

Open **Process invoice**, choose a sample below, and click **Check invoice**. On GitHub, open each PDF and use **Download raw file** to save it. The expected balances assume a fresh demo ledger. The hosted ledger is shared, so **Reset demo** clears everyone’s runs, reviews, and saved uploads and restarts numbering at Run 1.

| Upload in order | What to look for |
| --- | --- |
| [1. Exact match](PS-1%20sample%20data/Reference%20matching/01-exact.pdf) | The pipeline normalizes `P.O. 0101` to `PO-101`. The ₹10,000 approval reduces the PO balance from ₹1,00,000 to ₹90,000. |
| [2. Reformatted duplicate](PS-1%20sample%20data/Reference%20matching/02-reformatted-duplicate.pdf) | The same vendor’s invoice number uses different punctuation. The app identifies the prior approval and preserves the balance. |
| [3. Ambiguous PO](PS-1%20sample%20data/Reference%20matching/03-ambiguous-po.pdf) | The invoice cites `PO-103`. Both `PO-101` and `PO-102` are plausible, so the app lists the candidates and holds the invoice for manual review. |

Open **Dashboard** to inspect balances and run history. In **Review queue**, open the original document and inspect the hold reason. Approvals and rejections require a reviewer explanation, which is saved with the decision. Use the [other sample invoices](PS-1%20sample%20data/) to try OCR, expiry dates, arithmetic discrepancies, and partial billing.

## How the checks work

- **Read and normalize.** The reader extracts labelled fields from text or uses OCR for images and scanned pages. The pipeline shows the original and normalized references. Numeric dates such as `02/12/2026` use day-first order.
- **Recalculate the invoice.** For supported item tables, the app checks quantities, rates, discounts, tax, and printed totals. It shows the calculated total, stated total, and difference. An unreadable layout can require review.
- **Match procurement records.** The app checks the vendor, previously approved invoices, PO reference and validity, then compares each billed item with the agreed rate and remaining quantity. Multiple invoices can draw on one PO.
- **Record the outcome.** An approval against a matched PO consumes its balance. A duplicate or held invoice leaves funds available. The pipeline shows where processing stopped and which checks were skipped.

## Run locally

From the repository root in Windows PowerShell, using Python 3.11:

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py
```

Open the local URL printed in the terminal. By default, the app stores history in `invoice_ledger.sqlite3`. To run the automated checks:

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

## Deploy on Streamlit Community Cloud

Choose `app.py` as the entry point and Python 3.11 in **Advanced settings**. Keep `requirements.txt`, `packages.txt`, and the `PS-1 sample data` directory in the repository. To persist the shared ledger across restarts, set the following value in **Streamlit Secrets** using the full connection string from your PostgreSQL provider:

```toml
DATABASE_URL = "your-postgresql-connection-string"
```

The app creates its ledger tables on first connection. Check for **Ledger storage · PostgreSQL** in the app header to verify the connection. Keep the actual database credential in Secrets.
