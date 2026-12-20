"""WooCommerce vendor template for the free checker (track NH).

The WooCommerce product template definition: its extra row checks
and registry entry. checker_templates_core re-exports every name
here so existing callers are unchanged. checker_templates_woo is
canonical for patching these names: the moved checks resolve
their helpers in this module's namespace, so rebinding a moved
name or a helper on checker_templates_core does not affect them,
and that old-path patching is unsupported. A repo-wide audit at
track NH found no patch, setattr, or mock target on the old core
paths for the moved names or their helpers, in tests or in
application code.

Pickles: no application module uses pickle at all, so these
functions are only ever pickled inside tests, in process. No
function pickle persists in a cache, queue, database, or session
across a deploy, so a rollback to code without this module has
no stored leaf-path pickles to fail on. Old pickles recorded
under the checker_templates_core path still resolve through the
core re-export.
"""

from checker_templates_backoffice import (  # noqa: F401
    _col,
    _num,
    _violation,
)


_WOO_TYPES = {
    "simple",
    "variable",
    "grouped",
    "external",
    "variation",
    "virtual",
    "downloadable",
}


def _woocommerce_checks(rows, out=None):
    out = [] if out is None else out
    checks = 0
    for i, row in enumerate(rows, 1):
        raw_type = row.get("Type", "").strip()
        if raw_type:
            checks += 1
            tokens = [t.strip() for t in raw_type.split(",") if t.strip()]
            bad = [t for t in tokens if t not in _WOO_TYPES]
            if bad:
                out.append(
                    _violation(
                        i,
                        "Type",
                        "woocommerce_type",
                        "Type must use WooCommerce product types: "
                        + ", ".join(sorted(_WOO_TYPES)),
                        raw_type,
                    )
                )
            if "variation" in tokens:
                checks += 1
                if not row.get("Parent", "").strip():
                    out.append(
                        _violation(
                            i,
                            "Parent",
                            "woocommerce_variation",
                            "Variation rows need a Parent SKU or id",
                            row.get("Parent", ""),
                        )
                    )
        stock = row.get("Stock", "").strip()
        if stock:
            checks += 1
            if stock != "parent" and _num(stock) is None:
                out.append(
                    _violation(
                        i,
                        "Stock",
                        "woocommerce_stock",
                        "Stock must be a number, parent, or blank",
                        stock,
                    )
                )
    return out, checks


WOOCOMMERCE_TEMPLATES = {
    # https://woocommerce.com/document/product-csv-importer-exporter/
    # https://github.com/woocommerce/woocommerce/blob/trunk/plugins/woocommerce/sample-data/sample_products.csv
    "woocommerce-products": {
        "name": "WooCommerce product import",
        "vendor": "WooCommerce",
        "summary": "Check a WooCommerce product CSV before you import it.",
        "description": (
            "Name is the one column WooCommerce marks required. Type, "
            "visibility, tax status, and published values must use the "
            "documented fixed values, prices are numbers without currency "
            "symbols, and variation rows need a Parent. "
            "Dimension headers carry your store unit; the official sample "
            "uses Weight (lbs) and Length (in), so rename those headers to "
            "match your store before importing."
        ),
        "source": "https://woocommerce.com/document/product-csv-importer-exporter/",
        "must_have": {"Name"},
        "checks": _woocommerce_checks,
        "columns": [
            _col("ID", "integer"),
            _col("Type"),
            _col("SKU", unique=True),
            _col("Name", required=True),
            _col("Published", allowed=["1", "0", "-1", "2", "true", "false"]),
            _col("Is featured?", allowed=["1", "0"]),
            _col(
                "Visibility in catalog",
                allowed=["visible", "catalog", "search", "hidden"],
            ),
            _col("Short description"),
            _col("Description"),
            _col("Date sale price starts", "date"),
            _col("Date sale price ends", "date"),
            _col("Tax status", allowed=["taxable", "shipping", "none"]),
            _col("Tax class"),
            _col("In stock?", allowed=["1", "0"]),
            _col("Stock"),
            _col("Backorders allowed?", allowed=["1", "0", "notify"]),
            _col("Sold individually?", allowed=["1", "0"]),
            *[
                _col(n, "number", min=0)
                for n in (
                    "Weight (lbs)",
                    "Length (in)",
                    "Width (in)",
                    "Height (in)",
                    "Sale price",
                    "Regular price",
                )
            ],
            _col("Allow customer reviews?", allowed=["1", "0"]),
            *[
                _col(n)
                for n in (
                    "Purchase note",
                    "Categories",
                    "Tags",
                    "Shipping class",
                    "Images",
                    "Download limit",
                    "Download expiry days",
                    "Parent",
                    "Grouped products",
                    "Upsells",
                    "Cross-sells",
                    "External URL",
                    "Button text",
                )
            ],
            _col("Position", "integer"),
            _col("Attribute 1 name"),
            _col("Attribute 1 value(s)"),
            _col("Attribute 1 visible", allowed=["1", "0"]),
            _col("Attribute 1 global", allowed=["1", "0"]),
            _col("Attribute 2 name"),
            _col("Attribute 2 value(s)"),
            _col("Attribute 2 visible", allowed=["1", "0"]),
            _col("Attribute 2 global", allowed=["1", "0"]),
            _col("Download 1 name"),
            _col("Download 1 URL"),
            _col("Download 2 name"),
            _col("Download 2 URL"),
        ],
    },
}
