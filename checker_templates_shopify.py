"""Shopify product vendor template for the free checker (track NS).

The Shopify product template definition: its extra row check and
registry entry, plus the TF true/false value list its columns use.
checker_templates_core re-exports every name here so existing
callers are unchanged, and checker_templates_shopify is canonical
for patching these names. Pickles of the moved check function made
before this move resolve through the checker_templates_core
re-export; new pickles carry the checker_templates_shopify path.
"""

from checker_templates_backoffice import (  # noqa: F401
    _col,
    _violation,
)


TF = ["true", "false"]


def _shopify_checks(rows, out=None):
    """A row with a blank Title is a variant/image row and must carry the
    product's URL handle."""
    out = [] if out is None else out
    for i, row in enumerate(rows, 1):
        if not row.get("Title", "").strip() and not row.get("URL handle", "").strip():
            out.append(
                _violation(
                    i,
                    "Title",
                    "shopify_title",
                    "Title is blank, so URL handle is needed to "
                    "attach this variant or image row to a product",
                    "",
                )
            )
    return out, len(rows)


SHOPIFY_TEMPLATES = {
    # https://help.shopify.com/en/manual/products/import-export/using-csv#csv-file-description
    "shopify-products": {
        "name": "Shopify product import",
        "vendor": "Shopify",
        "summary": "Check a Shopify product CSV before you import it.",
        "description": (
            "Validates the columns Shopify documents for product imports: URL "
            "handles with only letters, numbers, and dashes, prices and costs "
            "of 0 or more, whole-number inventory and weights, and the fixed "
            "values Shopify accepts for status, tax, inventory tracker, "
            "weight unit, and true/false fields. Rows with a blank Title are "
            "treated as variant or image rows and must carry a URL handle."
        ),
        "source": "https://help.shopify.com/en/manual/products/import-export/using-csv#csv-file-description",
        "must_have": {"Title"},
        "checks": _shopify_checks,
        "columns": [
            _col("Title"),
            _col("URL handle", pattern="[A-Za-z0-9-]+"),
            *[
                _col(n)
                for n in (
                    "Description",
                    "Vendor",
                    "Product category",
                    "Type",
                    "Tags",
                    "Collection",
                )
            ],
            _col("Published on online store", allowed=TF),
            # Shopify: when the Status column is present it needs a value.
            # Columns absent from the file are left out of the contract.
            _col("Status", required=True, allowed=["active", "draft", "archived"]),
            *[_col(f"Option{i} {k}") for i in (1, 2, 3) for k in ("name", "value")],
            _col("SKU"),
            _col("Barcodes"),
            *[
                _col(n, "number", min=0)
                for n in ("Price", "Compare-at price", "Cost per item")
            ],
            _col("Charge tax", allowed=TF),
            _col(
                "Inventory tracker",
                allowed=["shopify", "shipwire", "amazon_marketplace_web"],
            ),
            _col("Inventory quantity", "integer"),
            _col("Continue selling when out of stock", allowed=["deny", "continue"]),
            _col("Weight value (grams)", "integer", min=0),
            _col("Weight unit for display", allowed=["g", "kg", "lb", "oz"]),
            _col("Requires shipping", allowed=TF),
            _col("Fulfillment service"),
            *[
                _col(n)
                for n in (
                    "Product image URL",
                    "Variant image URL",
                    "Image alt text",
                    "SEO title",
                    "SEO description",
                )
            ],
            _col("Image position", "integer", min=1),
            _col("Gift card", allowed=TF),
        ],
    },
}
