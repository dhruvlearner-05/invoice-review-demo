import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from html import escape
from dataclasses import asdict

import streamlit as st
from pypdf.errors import PyPdfError

from invoice_decisions import decide, money, open_ledger, open_postgres, original_pdf, paise, remaining, reset_demo, submit_review
from invoice_reader import read_invoice


ROOT = Path(__file__).resolve().parent
ORDERS = ROOT / "PS-1 sample data" / "purchase_orders.json"
LEDGER = Path(os.environ.get("INVOICE_LEDGER_PATH", ROOT / "invoice_ledger.sqlite3"))
LABELS = {"approved": "Approved", "review": "Needs review", "duplicate": "Duplicate", "rejected": "Rejected"}


def pipeline(panel, source, events, fields=None, status=None, reason="", run=None, error=""):
    stages = ["Read document", "Validate fields", "Invoice arithmetic", "Match vendor", "Check for duplicates",
              "Match purchase order", "Compare PO items", "Check available balance", "Record decision"]
    prefixes = ["Input", "Required fields validated", "Invoice arithmetic", "Vendor matched", "Duplicate check passed",
                "Open purchase order matched", "PO items matched", "Available before this invoice"]
    if not run or (fields and fields.get("raw") is not None):
        stages.insert(1, "Normalize fields")
        prefixes.insert(1, "Normalized fields")
    if run and fields and "items" not in fields:
        stages.remove("Compare PO items")
        prefixes.remove("PO items matched")
    if run and fields and "arithmetic" not in fields:
        stages.remove("Invoice arithmetic")
        prefixes.remove("Invoice arithmetic")
    details = [""] * len(stages)
    current = 0
    for event in events:
        label, _, value = event.partition(" · ")
        if label in prefixes:
            i = prefixes.index(label)
            details[i] = value
            current = i + 1
    scan = [event for event in events if event.startswith("Recognizing text")]
    parts = [scan[-1]] if scan else []
    if fields:
        parts.extend(filter(None, [fields["vendor"], fields["number"], fields["issued"],
                                   fields["po"], f"{fields['currency']} {fields['total']}".strip()]))
    details[0] = " · ".join(parts)
    states = ["Done" if i < current else "Waiting" for i in range(len(stages))]
    if status:
        if status in ("review", "duplicate"):
            stop = min(current, len(prefixes) - 1)
            states[stop] = "Held" if status == "review" else "Flagged"
            details[stop] = reason
            for i in range(stop + 1, len(prefixes)):
                states[i] = "Skipped"
        states[-1] = LABELS[status]
        details[-1] = reason if status == "approved" else f"Saved to run history · Run {run}"
    elif error:
        states = ["Error"] + ["Skipped"] * len(prefixes)
        details[0] = error
    elif source:
        states[current] = "Running"
    if "Invoice arithmetic" in stages:
        i = stages.index("Invoice arithmetic")
        if states[i] == "Done" and details[i].startswith("Line-item arithmetic unavailable"):
            states[i] = "Unavailable"

    icons = {"Done": "✓", "Approved": "✓", "Needs review": "!", "Flagged": "!",
             "Held": "!", "Duplicate": "!", "Error": "×", "Running": "●", "Skipped": "–"}
    rows = []
    for title, state, detail in zip(stages, states, details):
        note = f"<small>{escape(detail).replace(chr(10), '<br>')}</small>" if detail else ""
        rows.append(f'<li class="pipe-{state.lower().replace(" ", "-")}"><i aria-hidden="true">{icons.get(state, "○")}</i>'
                    f'<div><b>{title}</b>{note}</div><em>{state}</em></li>')
    heading = escape(source or "Awaiting an invoice")
    if run:
        heading = f"Run {run} · {heading}"
    panel.html(f'<section class="cw-pipeline"><header>{heading}</header><ol>{"".join(rows)}</ol></section>')


def review_upload(db, orders, database_errors, activity):
    with st.form("invoice"):
        st.subheader("Review an invoice")
        upload = st.file_uploader("Upload an invoice", type=["pdf", "png", "jpg", "jpeg"],
                                  help="Choose a PDF or a clear, upright PNG or JPEG scan. Scans are read with OCR.")
        submitted = st.form_submit_button("Check invoice", type="primary")
    activity.subheader("Run activity")
    panel = activity.empty()
    if not submitted or upload is None:
        if submitted:
            st.info("Choose an invoice PDF or image first.")
        last = db.execute("""SELECT id, source, fields, status, reason, events FROM runs
            LEFT JOIN run_activity ON run_id=id ORDER BY id DESC LIMIT 1""").fetchone()
        if last:
            run, source, fields, status, reason, events = last
            if events:
                pipeline(panel, source, json.loads(events), json.loads(fields), status, reason, run)
            else:
                activity.caption(f"Run {run} · {source}")
                activity.text(f"{LABELS[status]} · {reason}")
        else:
            pipeline(panel, "", [])
        return

    events = []
    fields = {}
    def update(message):
        events.append(message)
        pipeline(panel, upload.name, events, fields)

    pipeline(panel, upload.name, events)
    try:
        upload.seek(0)
        invoice = read_invoice(upload, report=update)
    except (PyPdfError, OSError, ValueError, IndexError, KeyError, RuntimeError):
        pipeline(panel, upload.name, events, error="Could not read the file. Try a clear image or an unlocked PDF.")
        return
    fields = asdict(invoice)
    try:
        run, status, reason = decide(db, orders, invoice, upload.name, report=update,
                                     pdf=upload.getvalue(), read_events=tuple(events))
    except database_errors:
        activity.error("Could not save the decision. Check the ledger and retry.")
        return
    pipeline(panel, upload.name, events, fields, status, reason, run)


def manual_review(db, orders, database_errors):
    notice = st.session_state.pop("review_result", None)
    if notice:
        run, status, reason = notice
        show = {"approved": st.success, "review": st.warning, "duplicate": st.info, "rejected": st.error}[status]
        show(f"Manual review · Run {run} · **{LABELS[status]}** · {reason}")
    pending = db.execute("""SELECT id, source, fields, reason FROM runs
        WHERE status='review' AND NOT EXISTS
        (SELECT 1 FROM manual_reviews WHERE parent_id=runs.id) ORDER BY id DESC""").fetchall()
    if not pending:
        st.caption("No invoices awaiting review.")
        return
    st.subheader(f"Manual review ({len(pending)})")
    cases = {run: (source, json.loads(fields), reason) for run, source, fields, reason in pending}
    run = st.selectbox("Choose a run", list(cases), format_func=lambda n: f"Run {n} · {cases[n][0]}")
    source, invoice, reason = cases[run]
    with st.container(border=True):
        st.warning(f"Held for review · {reason}")
        st.text(f"{invoice['vendor']} · {invoice['currency']} {invoice['total']} · {source}")
        reference = invoice["number"] or source
        if reason.startswith("Missing ") and not reason.startswith("Missing PO."):
            with st.expander("Draft email to vendor"):
                st.code(f"Subject: Corrected invoice requested · {reference}\n\n"
                        f"Hello,\n\nWe received {reference}. Please send a corrected invoice "
                        f"showing the following information: {reason.removeprefix('Missing ')}."
                        "\n\nThank you,\nAccounts Payable", language=None)
        else:
            with st.expander("Follow-up for procurement", expanded=True):
                st.text(f"Investigate {reference}. {reason}. "
                        "Verify the source document and purchasing records before payment.")
        is_image = Path(source).suffix.lower() in {".png", ".jpg", ".jpeg"}
        kind = "image" if is_image else "PDF"
        if st.toggle(f"View original {kind}", key=f"view_pdf_{run}"):
            contents = original_pdf(db, run)
            if contents is None:
                st.info("This older run has no saved document. Upload the original again to create a review with a preview.")
            else:
                if is_image:
                    st.image(contents)
                    mime = "image/png" if contents.startswith(b"\x89PNG") else "image/jpeg"
                else:
                    st.pdf(contents, height=520)
                    mime = "application/pdf"
                st.download_button(f"Download original {kind}", contents, file_name=source, mime=mime)
        if reason.startswith("Missing PO."):
            st.caption("Approving records an exception. The amount stays unallocated until the PO is reconciled.")
        elif reason.startswith("Exceeds "):
            st.caption("Approving authorizes the overage and may take the PO balance below zero.")
        elif reason.startswith("PO item check:"):
            st.caption("Confirm the billed items with procurement. Approving records an exception and charges the invoice to this PO.")
        elif reason.startswith("Expired PO:"):
            st.caption("Ask procurement to verify or extend the PO validity before approving.")
        check, reject_col = st.columns(2)
        approve = check.button("Approve invoice", type="primary", key=f"approve_{run}")
        reject = reject_col.button("Reject invoice", key=f"reject_{run}")
        if approve or reject:
            st.session_state.review_action = (run, "rejection" if reject else "approval")
        pending_action = st.session_state.get("review_action")
        if pending_action and pending_action[0] == run:
            action = pending_action[1]
            with st.form(f"review_reason_{run}_{action}"):
                explanation = st.text_area(f"Reason for {action} (required)")
                confirm = st.form_submit_button(f"Confirm {action}", type="primary")
                cancel = st.form_submit_button("Cancel")
            if cancel:
                del st.session_state.review_action
                st.rerun()
            if not confirm:
                return
            try:
                result = submit_review(db, orders, run, reviewer_reason=explanation,
                                       reject=action == "rejection")
            except ValueError as exc:
                st.warning(str(exc))
            except database_errors:
                st.error("Could not save the review. Please retry.")
            else:
                del st.session_state.review_action
                st.session_state.review_result = result
                st.rerun()


def reset_control(db):
    with st.popover("Reset demo"):
        st.warning("Clear all invoice runs, reviews and activities from this ledger for everyone using it? Both PO balances will return to their starting amounts.")
        if st.button("Confirm reset", type="primary"):
            reset_demo(db)
            st.session_state.clear()
            st.rerun()


def main():
    st.set_page_config(page_title="Invoice review | Cedar Works", page_icon="🌿", layout="wide")
    st.html("""<style>
    .stMainBlockContainer {max-width:1180px;padding-top:3.4rem}
    .cw-header {background:#173f32;color:#fff;border-radius:18px;padding:28px 34px;
      display:flex;align-items:flex-end;justify-content:space-between;flex-wrap:wrap;gap:16px;
      border-bottom:5px solid #b9d978}
    .cw-brand {font:600 .76rem/1.4 'Inter',sans-serif;letter-spacing:.1em;text-transform:uppercase;color:#cbe3b9}
    .cw-header h1 {font:normal clamp(2.4rem,5vw,3.8rem)/1.06 'Georgia',serif;
      letter-spacing:-.045em;color:white;margin:10px 0 0;padding:0}
    .cw-ledger {font:500 .85rem/1.4 'Inter',sans-serif;color:#e0ede0}
    [data-testid="stForm"] {background:white;border-radius:15px;padding:1.35rem}
    [data-testid="stFileUploaderDropzone"] {border:1px dashed #8ca996}
    .cw-pipeline {background:#fff;border:1px solid #ccd9cf;border-radius:16px;overflow:hidden;color:#203d32}
    .cw-pipeline header {background:#edf4eb;padding:14px 20px;font-weight:600;overflow-wrap:anywhere}
    .cw-pipeline ol {list-style:none;margin:0;padding:15px 20px}
    .cw-pipeline li {display:grid;grid-template-columns:24px minmax(0,1fr) auto;gap:12px;
      align-items:start;position:relative;margin:0;padding:7px 0 16px;line-height:1.35}
    .cw-pipeline li:not(:last-child)::after {content:"";position:absolute;left:11px;top:31px;bottom:-7px;width:2px;background:#d7e2d8}
    .cw-pipeline i {background:#eef1ed;color:#53655c;border-radius:50%;width:24px;height:24px;
      display:grid;place-items:center;font-style:normal;font-weight:700}
    .cw-pipeline small {display:block;margin-top:4px;color:#53655c;overflow-wrap:anywhere}
    .cw-pipeline em {font:600 .74rem/1.7 sans-serif;background:#f0f2ef;color:#53655c;padding:1px 8px;border-radius:12px}
    .cw-pipeline :is(.pipe-approved,.pipe-done,.pipe-running) :is(i,em) {background:#e0f2e5;color:#17643d}
    .cw-pipeline :is(.pipe-held,.pipe-needs-review,.pipe-flagged,.pipe-duplicate,.pipe-error) :is(i,em) {background:#fff0cd;color:#80500a}
    </style>""")
    orders = json.loads(ORDERS.read_text(encoding="utf-8"))
    database_url = os.getenv("DATABASE_URL")
    if not database_url:
        from streamlit.errors import StreamlitSecretNotFoundError
        try:
            database_url = st.secrets.get("DATABASE_URL")
        except StreamlitSecretNotFoundError:
            pass
    database_errors = (sqlite3.Error,)
    if database_url:
        import psycopg
        database_errors += (psycopg.Error,)
    try:
        ledger = open_postgres(database_url) if database_url else open_ledger(LEDGER)
    except database_errors:
        st.error("Could not open the invoice ledger. Check the database connection settings.")
        return
    with closing(ledger) as db:
        storage = "PostgreSQL" if database_url else "Local SQLite"
        st.html(f"""<header class="cw-header"><div><div class="cw-brand">Cedar Works · Accounts payable</div>
                <h1>Invoice review</h1></div><span class="cw-ledger">Ledger storage · {storage}</span></header>""")
        reset_control(db)
        process, dashboard, queue = st.tabs(["Process invoice", "Dashboard", "Review queue"])
        intake, activity = process.columns([2, 3], gap="large")
        balances = dashboard
        with intake:
            review_upload(db, orders, database_errors, activity)
        with balances.container(border=True):
            st.subheader("Purchase orders")
            for order in orders:
                available = remaining(db, order)
                total = paise(order["total_inr"])
                st.metric(f"{order['po_number']} · available", money(available))
                used = 1 - available / total
                st.progress(max(0.0, min(1.0, used)), text=f"{used:.0%} used of {money(total)}")

        with queue:
            manual_review(db, orders, database_errors)
        with dashboard:
            st.subheader("Run history")
            rows = db.execute("""SELECT id, created, source, fields, status, reason, parent_id
                FROM runs LEFT JOIN manual_reviews ON result_id=id ORDER BY id DESC""")
            history = []
            for run, created, source, fields, status, reason, parent in rows:
                invoice = json.loads(fields)
                history.append({"Run": run, "Time (UTC)": created, "File": source,
                                "Invoice": invoice["number"], "Vendor": invoice["vendor"],
                                "PO": invoice["po"], "Total": f"{invoice['currency']} {invoice['total']}".strip(),
                                "Decision": LABELS[status], "Reason": reason, "Reviewed run": parent})
            if history:
                selected = st.radio("Filter by decision", ["All decisions", *LABELS.values()],
                                    horizontal=True, label_visibility="collapsed")
                visible = [row for row in history if selected == "All decisions" or row["Decision"] == selected]
                if visible:
                    st.dataframe(visible, hide_index=True, column_order=[
                        "Run", "Decision", "Invoice", "Total", "Reason", "PO", "Reviewed run", "Vendor", "File", "Time (UTC)"
                    ])
                else:
                    st.caption("No runs match this decision.")
            else:
                st.caption("Upload an invoice to record the first decision.")


if __name__ == "__main__":
    main()
