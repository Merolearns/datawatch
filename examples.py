"""Example contract gallery: fictional recurring files with no vendor standard.

Each example is a contract a bookkeeper, agency, or freelancer might agree
with a client for a file that arrives on a schedule, plus a small fictional
sample file with planted errors so a visitor can see the fix list before
trusting the checker with a real delivery. Everything here is invented:
no real client, company, or person appears in the samples.

The shape mirrors checker.TEMPLATES (name, summary, description, must_have,
columns) so the same gated checker, save-as-recurring flow, and contract
builder serve both. Examples have no vendor source. Two of them also carry
cross-field rules (contract "cross_rules": clicks not over impressions,
due date on or after issue date) because those are the checks the column
rules alone cannot express; the pages list them beside the columns.
"""


from examples_operations import OPERATIONS_EXAMPLES, _col  # noqa: F401

EXAMPLES = {
    **OPERATIONS_EXAMPLES,
    "ad-spend-export": {
        "planted_errors": 6,
        "name": "Ad spend export",
        "summary": "Example contract for a daily or weekly advertising export.",
        "description": (
            "One row per campaign per day, gross spend excluding platform "
            "credits and refunds: the date, campaign, channel, "
            "impressions, clicks, spend, and conversions. Counts and "
            "spend cannot go below zero, clicks cannot pass "
            "impressions, and the channel must use the agreed words, "
            "so a platform rename does not split one channel into two "
            "in the client report."
        ),
        "breaks": (
            "A negative spend row, usually a credit pasted into the wrong "
            "column, makes a campaign look profitable when it is not. "
            "More clicks than impressions means two exports were merged "
            "wrong, and every click-through rate after it is fiction. A "
            "blank campaign name drops its spend from every total. A new "
            "channel spelling creates a phantom channel with one row, and "
            "the month-over-month comparison stops making sense."
        ),
        "must_have": {"date", "campaign", "channel", "spend"},
        "checks": None,
        "columns": [
            _col("date", "date", required=True),
            _col("campaign", required=True),
            _col(
                "channel",
                required=True,
                allowed=["search", "social", "display", "email"],
            ),
            _col("impressions", "integer", min=0),
            _col("clicks", "integer", min=0),
            _col("spend", "number", required=True, min=0),
            _col("conversions", "integer", min=0),
        ],
        "cross_rules": [
            {"kind": "compare", "left": "clicks", "op": "lte",
             "right": "impressions"},
        ],
        "sample": (
            "date,campaign,channel,impressions,clicks,spend,conversions\n"
            "2026-11-01,Winter sale,search,18200,640,412.30,58\n"
            "2026-11-01,Winter sale,social,25400,512,286.10,31\n"
            "2026-11-02,Winter sale,search,17950,601,-412.30,54\n"
            "2026-11-02,,social,22100,470,251.75,27\n"
            "2026-11-03,Clearance,display,9800,many,96.40,6\n"
            "2026-11-03,Clearance,Paid Social,11200,388,203.55,19\n"
            "11/04/2026,Winter sale,email,5300,210,0,44\n"
            "2026-11-04,Winter sale,search,9000,12000,150.00,10\n"
        ),
    },
    "bank-transactions": {
        "planted_errors": 3,
        "name": "Bank transactions list",
        "summary": "Example contract for a bank or card transaction export.",
        "description": (
            "One row per transaction: a unique transaction id, the date, "
            "a description, and the signed amount, where money out is "
            "negative and money in is positive. The type and category "
            "must use the agreed words. Amounts may be negative here, so "
            "there is no minimum; the contract checks shape, not sign."
        ),
        "breaks": (
            "A duplicated transaction id, common when exports overlap by a "
            "day, double-counts money in or out and the reconciliation "
            "never balances. A blank amount hides a real transaction. A "
            "new category word scatters one kind of spending across two "
            "report lines."
        ),
        "must_have": {"transaction_id", "date", "description", "amount"},
        "checks": None,
        "columns": [
            _col("transaction_id", required=True, unique=True),
            _col("date", "date", required=True),
            _col("description", required=True),
            _col("amount", "number", required=True),
            _col("balance", "number"),
            _col("type", allowed=["debit", "credit"]),
            _col(
                "category",
                allowed=[
                    "income",
                    "rent",
                    "payroll",
                    "supplies",
                    "software",
                    "fees",
                    "other",
                ],
            ),
        ],
        "sample": (
            "transaction_id,date,description,amount,balance,type,category\n"
            "TXN-9001,2026-11-01,Client payment - Acme Studio,2400.00,8120.44,credit,income\n"
            "TXN-9002,2026-11-02,Office rent,-1500.00,6620.44,debit,rent\n"
            "TXN-9002,2026-11-02,Office rent,-1500.00,6620.44,debit,rent\n"
            "TXN-9003,2026-11-03,Printer paper,-64.20,6556.24,debit,supplies\n"
            "TXN-9004,2026-11-04,Software subscription,,6491.24,debit,software\n"
            "TXN-9005,2026-11-05,Bank fee,-12.00,6479.24,charge,fees\n"
            "TXN-9006,2026-11-06,Client payment - Harbor Books,975.50,7454.74,credit,income\n"
        ),
    },
    "invoice-register": {
        "planted_errors": 6,
        "name": "Invoice register",
        "summary": "Example contract for the list of invoices a client sends monthly.",
        "description": (
            "One row per invoice, excluding credit notes: a unique invoice "
            "number, the customer, "
            "issue and due dates, the amount and tax, the status, and the "
            "currency. The due date cannot fall before the issue date. "
            "Amounts cannot go below zero, and status must use "
            "the agreed words, so paid, overdue, and void invoices are "
            "never mixed together by a spelling variant."
        ),
        "breaks": (
            "A duplicated invoice number overstates what customers owe. A "
            "due date before the issue date makes the invoice overdue "
            "before it exists, and the aging report cries wolf. A "
            "blank due date hides an invoice from the overdue report, so "
            "nobody chases it. A status typed as Paid with a capital "
            "letter falls out of the paid total and the aging report "
            "disagrees with the ledger."
        ),
        "must_have": {
            "invoice_number",
            "customer",
            "issue_date",
            "due_date",
            "amount",
            "status",
        },
        "checks": None,
        "columns": [
            _col("invoice_number", required=True, unique=True),
            _col("customer", required=True),
            _col("issue_date", "date", required=True),
            _col("due_date", "date", required=True),
            _col("amount", "number", required=True, min=0),
            _col("tax_amount", "number", min=0),
            _col(
                "status",
                required=True,
                allowed=["draft", "sent", "paid", "overdue", "void"],
            ),
            _col("currency", allowed=["USD", "EUR", "GBP"]),
        ],
        "cross_rules": [
            {"kind": "date_order", "left": "issue_date",
             "right": "due_date"},
        ],
        "sample": (
            "invoice_number,customer,issue_date,due_date,amount,tax_amount,status,currency\n"
            "INV-2001,Acme Studio,2026-11-01,2026-12-01,1200.00,96.00,paid,USD\n"
            "INV-2002,Blue Door Cafe,2026-11-03,2026-12-03,845.50,67.64,sent,USD\n"
            "INV-2002,Blue Door Cafe,2026-11-03,2026-12-03,845.50,67.64,sent,USD\n"
            "INV-2003,Harbor Books,2026-11-05,,430.00,34.40,overdue,USD\n"
            "INV-2004,Acme Studio,2026-11-08,2026-12-08,-210.00,0,void,USD\n"
            "INV-2005,Blue Door Cafe,2026-11-10,2026-12-10,612.25,48.98,Paid,USD\n"
            "INV-2006,Harbor Books,2026-11-12,2026-12-12,980.00,78.40,sent,US dollars\n"
            "INV-2007,Acme Studio,2026-11-15,2026-11-10,300.00,24.00,sent,USD\n"
        ),
    },
}
