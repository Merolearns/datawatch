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


def _col(
    name,
    col_type="string",
    required=False,
    unique=False,
    min=None,
    max=None,
    pattern=None,
    allowed=None,
):
    return {
        "name": name,
        "type": col_type,
        "required": required,
        "unique": unique,
        "min": min,
        "max": max,
        "pattern": pattern,
        "allowed": allowed,
    }


EXAMPLES = {
    "monthly-sales-export": {
        "planted_errors": 6,
        "name": "Monthly client sales export",
        "summary": "Example contract for the sales file a client sends every month.",
        "description": (
            "One row per order, with returns and cancellations carried by "
            "the status column rather than negative rows: a unique order "
            "id, the order date, who "
            "bought, what they bought, how many, and at what price. "
            "Quantities and prices cannot go below zero, a discount cannot "
            "pass 100 percent, and channel and status must use the agreed "
            "words, so a renamed value shows up here instead of silently "
            "splitting a report category in two."
        ),
        "breaks": (
            "A duplicated order id double-counts revenue. A negative "
            "quantity or a discount over 100 percent makes the month look "
            "smaller than it was. A blank customer or a new channel word "
            "drops the row out of every grouped report, and nobody notices "
            "until the totals stop matching the bank."
        ),
        "must_have": {"order_id", "order_date", "customer", "quantity", "unit_price"},
        "checks": None,
        "columns": [
            _col("order_id", "integer", required=True, unique=True),
            _col("order_date", "date", required=True),
            _col("customer", required=True),
            _col("product", required=True),
            _col("quantity", "integer", required=True, min=1),
            _col("unit_price", "number", required=True, min=0),
            _col("discount_pct", "number", min=0, max=100),
            _col("channel", allowed=["online", "retail", "wholesale"]),
            _col("status", allowed=["completed", "refunded", "cancelled"]),
        ],
        "sample": (
            "order_id,order_date,customer,product,quantity,unit_price,discount_pct,channel,status\n"
            "1001,2026-11-02,Acme Studio,Notebook,12,4.50,0,online,completed\n"
            "1002,2026-11-03,Blue Door Cafe,Mug,24,9.00,10,wholesale,completed\n"
            "1002,2026-11-03,Blue Door Cafe,Mug,24,9.00,10,wholesale,completed\n"
            "1003,2026-11-05,,Desk lamp,2,39.99,0,retail,completed\n"
            "1004,2026-11-06,Acme Studio,Chair,-1,129.00,0,online,completed\n"
            "1005,2026-11-08,Harbor Books,Bookmark,100,1.25,140,wholesale,completed\n"
            "1006,11/09/2026,Harbor Books,Tote bag,40,14.00,5,phone,completed\n"
            "1007,2026-11-10,Blue Door Cafe,Apron,6,18.50,,retail,refunded\n"
        ),
    },
    "payroll-hours": {
        "planted_errors": 5,
        "name": "Payroll hours sheet",
        "summary": "Example contract for the hours file that feeds payroll.",
        "description": (
            "One row per employee per two-week pay period: who they are, "
            "the period "
            "end date, regular and overtime hours, and the hourly rate. "
            "Regular hours are capped at 80 for a two-week period and "
            "overtime at 40 (raise both caps for a monthly period when "
            "you review the contract), so a decimal point in the wrong "
            "place is "
            "caught before it becomes a paycheck. Each employee appears "
            "once, so nobody is paid twice for the same period."
        ),
        "breaks": (
            "A duplicated employee row pays that person twice. Hours with "
            "a slipped decimal (400 instead of 40.0) overpay by thousands. "
            "A blank rate either stops the payroll run or, worse, pays "
            "zero and the mistake surfaces as an angry phone call."
        ),
        "must_have": {
            "employee_id",
            "employee_name",
            "pay_period_end",
            "regular_hours",
            "hourly_rate",
        },
        "checks": None,
        "columns": [
            _col("employee_id", required=True, unique=True),
            _col("employee_name", required=True),
            _col("pay_period_end", "date", required=True),
            _col("regular_hours", "number", required=True, min=0, max=80),
            _col("overtime_hours", "number", min=0, max=40),
            _col("hourly_rate", "number", required=True, min=0),
            _col(
                "department",
                allowed=["operations", "sales", "support", "warehouse"],
            ),
        ],
        "sample": (
            "employee_id,employee_name,pay_period_end,regular_hours,overtime_hours,hourly_rate,department\n"
            "E-101,Jordan Lee,2026-11-15,80,4,22.50,warehouse\n"
            "E-102,Priya Nair,2026-11-15,76.5,0,31.00,support\n"
            "E-102,Priya Nair,2026-11-15,76.5,0,31.00,support\n"
            "E-103,Sam Ortiz,2026-11-15,400,2,19.75,operations\n"
            "E-104,Alex Kim,2026-11-15,64,-3,27.00,sales\n"
            "E-105,Morgan Reed,2026-11-15,72,6,,operations\n"
            "E-106,Taylor Brooks,2026-11-15,80,10,24.25,marketing\n"
        ),
    },
    "inventory-count": {
        "planted_errors": 4,
        "name": "Inventory count",
        "summary": "Example contract for a stock count from a warehouse or shop.",
        "description": (
            "One row per SKU in one location per count, excluding backorder "
            "and adjustment rows: the SKU in the agreed format, "
            "where it was counted, how many are on hand, what each one "
            "cost, and when it was last counted. Quantities and costs "
            "cannot go below zero, and each SKU appears once, so the "
            "valuation total is built from one row per item."
        ),
        "breaks": (
            "A negative quantity usually means returns were netted against "
            "stock by hand, and the valuation quietly shrinks. A "
            "duplicated SKU double-counts its value. A SKU typed with "
            "spaces instead of dashes will not match the sales file, so "
            "the item looks unsold and unstocked at the same time."
        ),
        "must_have": {"sku", "location", "quantity_on_hand"},
        "checks": None,
        "columns": [
            _col("sku", required=True, unique=True, pattern="[A-Za-z0-9-]+"),
            _col(
                "location",
                required=True,
                allowed=["North warehouse", "South warehouse", "Shop floor"],
            ),
            _col("quantity_on_hand", "integer", required=True, min=0),
            _col("unit_cost", "number", min=0),
            _col("last_counted", "date"),
        ],
        "sample": (
            "sku,location,quantity_on_hand,unit_cost,last_counted\n"
            "NB-100,North warehouse,240,2.10,2026-11-28\n"
            "MG-220,South warehouse,96,4.75,2026-11-28\n"
            "MG-220,South warehouse,96,4.75,2026-11-28\n"
            "DL-310,Shop floor,-4,18.00,2026-11-29\n"
            "CH 410,North warehouse,15,62.50,2026-11-29\n"
            "BK-520,,500,0.40,2026-11-30\n"
            "TB-610,Shop floor,38,,2026-11-30\n"
        ),
    },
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
