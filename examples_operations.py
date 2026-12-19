"""Operations example contracts: sales, payroll, and inventory.

These are three of the fictional example contracts in examples.EXAMPLES,
split out so the gallery data stays in focused modules. Everything here
is invented: no real client, company, or person appears in the samples,
and the pages label them as examples. Patch target: leaf-internal calls
resolve names in this module, so patch examples_operations (not
examples) for the column helper and these entries.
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


OPERATIONS_EXAMPLES = {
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
}
