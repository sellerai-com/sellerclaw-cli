from __future__ import annotations

import typer

from sellerclaw_cli._command_group import Cmd, body_field, build_group, flag

NAME = "catalog"

SPECS = (
    Cmd(
        "overview",
        "GET",
        "/agent/products/overview",
        summary="Catalog summary: total products, counts by status, out-of-stock count.",
    ),
    Cmd(
        "list",
        "GET",
        "/agent/products",
        summary=(
            "List catalog products, optionally narrowed by any mix of criteria (all AND-combined). "
            "With no criteria and no --limit it returns the whole catalog; 'total' always carries "
            "the full match count, so a truncated page is visible."
        ),
        flags=(
            flag(
                "status",
                help="Filter by catalog status.",
                choices=("sourced", "active", "archived"),
            ),
            flag("supplier_provider", help="Filter by supplier provider code, e.g. 'cj'."),
            flag(
                "supplier_id",
                help="One supplier (the product's 'supplier_id'); tells price-list suppliers apart.",
            ),
            flag(
                "supplier_product_id",
                repeatable=True,
                help=(
                    "Supplier-side product id: finds the catalog row sourced from that supplier "
                    "item. This is the 'do I already have this product?' check — run it before "
                    "sourcing a product a second time. Pair with --supplier-provider. Repeat to "
                    "check a batch in one call; ids missing from the answer are not in the catalog."
                ),
            ),
            flag(
                "sku",
                repeatable=True,
                help="Exact SKU of any variation (finds the product it belongs to). Repeat for a batch.",
            ),
            flag(
                "published_in",
                help="Store id or domain: only products on sale there (a live listing).",
            ),
            flag(
                "not_published_in",
                help=(
                    "Store id or domain: only products not on sale there. Each row's "
                    "'store_listing_status' is 'draft' or 'withdrawn' when such a listing exists there."
                ),
            ),
            flag("q", help="Free text: substring of the name or any variation SKU."),
            flag(
                "sort",
                choices=("newest", "cost_desc", "cost_asc", "stock_asc", "stock_desc"),
                help=(
                    "Order of the whole match, applied before --limit: cost = the highest unit cost "
                    "among the variations, stock = their total; products without the figure come "
                    "last. 'cost_desc' --limit 5 is the five most expensive; 'stock_asc' shows what "
                    "runs out first. Default newest."
                ),
            ),
            flag("limit", type=int, minimum=1, maximum=500, help="Max results (default: no cap)."),
            flag("offset", type=int, minimum=0, default=0, help="Results to skip (paging)."),
        ),
    ),
    Cmd("get", "GET", "/agent/products/{product_id}", summary="Get one product by id."),
    Cmd(
        "search",
        "GET",
        "/agent/products",
        summary=(
            "Find catalog products by name or SKU (case-insensitive substring). Returns the "
            "matching products, each with its id for a 'get' follow-up. For an exact SKU or a "
            "supplier-item lookup use `catalog list --sku` / `--supplier-product-id`."
        ),
        flags=(
            flag("q", required=True, help="Search text (matched as a substring of the name or any variation SKU)."),
            flag("limit", type=int, minimum=1, maximum=500, default=100, help="Max results."),
            flag("offset", type=int, minimum=0, default=0, help="Results to skip (paging)."),
            flag(
                "status",
                help="Also filter by status.",
                choices=("sourced", "active", "archived"),
            ),
        ),
    ),
    Cmd(
        "create",
        "POST",
        "/agent/products",
        summary=(
            "Create products (batch; the body accepts an array of products). The answer is "
            "`{results, errors}`, not the `{items, total}` the read commands return: `results` "
            "holds one entry per created product and `errors` one per item that was refused, so a "
            "partly-accepted batch is readable without a follow-up read."
        ),
        body=(
            body_field(
                "items",
                type=dict,
                repeatable=True,
                required=True,
                help=(
                    "Array of products to create. Each item: name*, description*, category*, "
                    "variations* (array of {sku?, barcode?, supplier_variant_id?, name?, "
                    "available_quantity?, shipping_cost?, purchase_price?, images?, attributes?, "
                    "weight_grams?, box_id?}; each option needs a sku, a barcode or a "
                    "supplier_variant_id; the seller's own goods need just a sku or a barcode: the "
                    "option is keyed by its sku (else barcode) and named by its attributes or the product's "
                    "name, and stock and shipping_cost default to 0), and optional images, brand, "
                    "country_of_origin "
                    "(two-letter code), weight_grams, box_id and attributes — the product's own "
                    'characteristics, e.g. {"Material": "100% Cotton", "Care": "Machine wash '
                    'cold"}; marketplace item '
                    "specifics are built from them, so state every known fact there rather than only "
                    "in the description. A variation's attributes are its axes (Color, Size). "
                    "barcode is the variation's GTIN/UPC/EAN "
                    "— marketplaces identify the item by it and Walmart refuses a listing without "
                    "one. weight_grams is what one unit of the goods weighs, without the box (the "
                    "box's own weight is added when a parcel is sent); eBay refuses a listing under "
                    "a calculated-rate shipping policy without it. Omit it when the weight is "
                    "unknown — never send 0 or a guess. box_id is one of the seller's boxes "
                    "(`shipping-boxes list`); a product with no supplier that names none gets the "
                    "seller's default box, a supplier's product gets none. State weight_grams and "
                    "box_id on the product; on a variation only when the variations differ. "
                    "Supplier binding (supplier_id, "
                    "supplier_product_id, supplier_provider) must be all set together or all "
                    "omitted. supplier_warehouse_id is the supplier warehouse the goods ship from "
                    "(`suppliers list-warehouses`); omitted, the supplier's only warehouse is "
                    "used, and a supplier with several refuses the item with the list."
                ),
            ),
        ),
    ),
    Cmd(
        "create-from-listings",
        "POST",
        "/agent/products/from-listings",
        summary=(
            "Copy the seller's own marketplace listings into catalog products, grouped the way you "
            "name them — title, description, photos, brand, category, barcode, SKU and quantity "
            "come from the listings. Each product is answered on its own: created, "
            "already_in_catalog (its SKUs already are that product; nothing new is made) or "
            "refused with a code and the reason. The listings are not linked to the products. "
            "The products have no cost; `prices` (by SKU, in `prices_currency`) are the listings' "
            "own, ready to shelve them at the same prices. `fulfilment` says who ships: "
            "`marketplace` from its warehouse, or the `seller`."
        ),
        body=(
            body_field(
                "products",
                type=dict,
                repeatable=True,
                required=True,
                help=(
                    "Up to 50 products. Each: variations* (array of {listing_id, options?}) and an "
                    "optional name (defaults to the first listing's title). One listing per "
                    "variation, each listing in one product only. A product made from several "
                    'listings needs options on each, with the same keys — {"Size": "M"}; a product '
                    "made from one takes none."
                ),
                example=[
                    {
                        "name": "Lavender soy candle",
                        "variations": [
                            {"listing_id": "<listing-uuid>", "options": {"Size": "8 oz"}},
                            {"listing_id": "<listing-uuid>", "options": {"Size": "16 oz"}},
                        ],
                    }
                ],
            ),
        ),
    ),
    Cmd(
        "update",
        "PATCH",
        "/agent/products/{product_id}",
        summary=(
            "Update ONE product's metadata (name, description, images, category, status, brand, "
            "country of origin, characteristics, weight, shipping box) — the "
            "product id is a positional, so a set of products needs `catalog bulk-update` (up to "
            "200 in one call) or, for a whole catalog, the `catalog-file` import. A listing built "
            "from this product keeps its own copy of the text and pictures, so those change "
            "nothing already on a marketplace. Copy for one store belongs to its listing: "
            "'products' on the draft call for a new one, `listings bulk-update` and a publish for "
            "an existing one. Weight and box are the exception: the product's listings follow "
            "them unless a listing was given its own, and a live one's marketplace is sent the new "
            "parcel on its own (TikTok Shop: with the next publish)."
        ),
        body=(
            body_field("name", help="New product name."),
            body_field("description", help="New product description."),
            body_field(
                "images",
                type=str,
                repeatable=True,
                help=(
                    "Replacement list of image URLs for the catalog product. Seeds the gallery of "
                    "listings created from here on; existing listings keep theirs."
                ),
            ),
            body_field("category", help="New category (breadcrumb string, e.g. 'A > B > C')."),
            body_field(
                "status",
                choices=("sourced", "active", "archived"),
                help="New catalog status.",
            ),
            body_field(
                "brand",
                help=(
                    "Manufacturer's brand. Marketplaces publish it as a native field or a category "
                    "aspect. A placeholder like 'No brand' is read as unbranded, not as a name."
                ),
            ),
            body_field(
                "country_of_origin",
                help="Two-letter country code where the goods were made, e.g. 'PT'.",
            ),
            body_field(
                "attributes",
                type=dict,
                help=(
                    "The product's own characteristics, one value each, e.g. "
                    '{"Material": "70% Polyester, 25% Lyocell", "Care": "Machine wash cold"}. '
                    "Marketplace item specifics are built from them when a listing is drafted. "
                    "Replaced wholesale, not merged: send the full map you want ({} clears it). "
                    "Not the variation axes (Color, Size) — those live on each variation."
                ),
            ),
            body_field(
                "weight_grams",
                type=int,
                # ``null`` is a real instruction here — "back to unknown" — and is the only way to
                # undo a wrong weight. Omitting the key means something different (leave it alone).
                nullable=True,
                help=(
                    "What one unit of the goods weighs, in grams, without the box — applied to "
                    "every variation. eBay prices calculated-rate postage from it (plus the box's "
                    "own weight) and refuses a listing that carries none. Send null to clear it "
                    "back to unknown; omit the field to leave it alone. Never send 0 or a guess — a "
                    "buyer is charged real postage from this number."
                ),
            ),
            body_field(
                "box_id",
                nullable=True,
                help=(
                    "The seller's shipping box the goods ship in (`shipping-boxes list`), applied "
                    "to every variation. null takes the product out of any box; omit the field to "
                    "leave it alone."
                ),
            ),
        ),
    ),
    Cmd(
        "bulk-update",
        "POST",
        "/agent/products/bulk-update",
        summary=(
            "Update the metadata of many catalog products in ONE call — the batch answer to "
            "`catalog update`, which takes a single product id. Use it to fix a set of names, "
            "brands, categories or statuses at once (up to 200 products); a whole-catalog load "
            "belongs in the `catalog-file` import instead. Items are isolated: a stale id or "
            "somebody else's product is reported on its own line while the rest still apply, so "
            "the reply is `{items: [{product_id, ok, error, product}]}` in the order sent — never "
            "one 404 that loses the whole batch. A listing built from a product keeps its own copy "
            "of the content until it is republished; weight and box are the exception, as in "
            "`catalog update`."
        ),
        body=(
            body_field(
                "items",
                type=dict,
                repeatable=True,
                required=True,
                help=(
                    "Array of {product_id*, patch*}. `patch` takes the same fields as `catalog "
                    "update`: name, description, images, category, status, brand, "
                    "country_of_origin, attributes, weight_grams, box_id. Omit a field to leave it "
                    "unchanged; weight_grams and box_id accept an explicit null to clear them "
                    "(weight unknown, no box)."
                ),
                example=[
                    {"product_id": "<uuid>", "patch": {"name": "Cat Litter Mat"}},
                    {"product_id": "<uuid>", "patch": {"brand": "ACME", "category": "Pet Supplies > Cats"}},
                    {"product_id": "<uuid>", "patch": {"weight_grams": 450, "box_id": "<box uuid>"}},
                    {"product_id": "<uuid>", "patch": {"weight_grams": None}},
                ],
            ),
        ),
    ),
    Cmd(
        "markup",
        "GET",
        "/agent/products/markup",
        summary=(
            "Which of these products carry a markup of their own, and where it applies. A row with "
            "no sales_channel_id applies wherever the product is sold; one naming a store applies "
            "there and outranks the general one. A product with no row here is priced by its "
            "store's markup, which `channels get` reports."
        ),
        flags=(
            flag(
                "product_ids",
                repeatable=True,
                required=True,
                help="Catalog product id to read the markup of (repeat for several, up to 200).",
            ),
        ),
    ),
    Cmd(
        "set-markup",
        "POST",
        "/agent/products/markup",
        summary=(
            "Give these products a markup of their own, overriding their store's default for them "
            "— cost x this percent, and like any markup the price goes on following the supplier's "
            "cost. That is what separates it from a hand-set sell price, which holds its number and "
            "takes the listing off catalog pricing for good. Not applied here: the markup is what "
            "the seller earns on every sale, so the change is staged for the owner and answered "
            "`202` with `status: pending_approval`. A batch is one approval, not one per product. "
            "Omit `sales_channel_id` to apply it wherever these products are sold; name a store to "
            "apply it there only, and the store-specific one wins. `markup_percent` as null "
            "WITHDRAWS their own markup, handing them back to the store's default — which is not "
            "the same as 0, and 0 pins them at cost."
        ),
        body=(
            body_field(
                "product_ids",
                repeatable=True,
                required=True,
                help="Catalog product ids to price this way (1-200).",
                example=["<uuid>"],
            ),
            body_field(
                "sales_channel_id",
                help=(
                    "Store this markup applies to. Omit it for every store that sells these "
                    "products."
                ),
            ),
            body_field(
                "markup_percent",
                type=float,
                help=(
                    "Percent over cost (0-500; 30 = +30%). Null withdraws the products' own "
                    "markup."
                ),
                example=30,
            ),
        ),
    ),
    Cmd(
        "set-prices",
        "PATCH",
        "/agent/products/{product_id}/prices",
        summary=(
            "Set the purchase price (supplier cost). Body: {\"purchase_price\": 9.50} applies to "
            "all variations; {\"variations\": [{\"supplier_variant_id\": ..., \"purchase_price\": ...}]} "
            "targets each. The buyer-facing sell price is derived at publish time as cost x "
            "channel markup, not set here."
        ),
        body=(
            body_field(
                "purchase_price",
                type=float,
                help="Broadcast purchase price (supplier cost) applied to every variation.",
            ),
            body_field(
                "variations",
                type=dict,
                repeatable=True,
                help=(
                    "Per-variation prices: array of {supplier_variant_id*, purchase_price?}. "
                    "Mutually exclusive with the broadcast price above."
                ),
            ),
        ),
    ),
    Cmd(
        "set-variations",
        "PATCH",
        "/agent/products/{product_id}/variations",
        summary=(
            "Correct a product's per-variation facts in place: stock, SKU, barcode, weight, "
            "shipping box, shipping cost, purchase price. Use this instead of deleting and "
            "re-creating a product "
            "to change one of them — the product id survives, and with it every listing built from "
            "it and every order line pointing back at it. Top-level fields apply to all variations "
            "(what a single-variation product wants); `variations` targets them one by one. Stock "
            "is refused on a product sourced from an integrated supplier (CJ Dropshipping, "
            "AliExpress, Supliful): the supplier states it and the periodic check overwrites it. "
            "So is the purchase price, except at a supplier that states none (Supliful): there the "
            "owner's figure is the cost and is kept."
        ),
        body=(
            body_field(
                "available_quantity",
                type=int,
                help="Units in stock, applied to every variation.",
            ),
            body_field("sku", help="Seller's code, applied to every variation."),
            body_field(
                "barcode",
                nullable=True,
                clearable=True,
                help="GTIN/UPC/EAN, applied to every variation. null clears it.",
            ),
            body_field(
                "weight_grams",
                type=int,
                nullable=True,
                clearable=True,
                help=(
                    "What one unit of the goods weighs in grams, without the box, applied to every "
                    "variation. null clears it back to unknown."
                ),
            ),
            body_field(
                "box_id",
                nullable=True,
                help=(
                    "The seller's shipping box (`shipping-boxes list`), applied to every "
                    "variation. null takes them out of any box."
                ),
            ),
            body_field(
                "purchase_price",
                type=float,
                help="Supplier cost, applied to every variation.",
            ),
            body_field(
                "shipping_cost",
                type=float,
                help="Per-unit shipping cost from the supplier, applied to every variation.",
            ),
            body_field(
                "purchase_currency",
                help=(
                    "ISO-4217 code the cost is stated in, e.g. EUR. Relabels only — it does not "
                    "convert the amount, so restate the cost too when the supplier changed money."
                ),
            ),
            body_field(
                "variations",
                type=dict,
                repeatable=True,
                help=(
                    "Per-variation edits: array of {supplier_variant_id*, sku?, barcode?, "
                    "available_quantity?, purchase_price?, shipping_cost?, weight_grams?, box_id?, "
                    "purchase_currency?} — weight and box per variation only when the variations "
                    "really differ. Mutually exclusive with the top-level fields above."
                ),
            ),
        ),
    ),
    Cmd(
        "set-supplier",
        "PATCH",
        "/agent/products/{product_id}/supplier",
        summary=(
            "Record who supplies this product, or that nobody does. `supplier_id` is the "
            "SellerClaw supplier row's id from `suppliers list-accounts` — never a provider name "
            "and never an id from the supplier's own system; the provider is read off that row. "
            "For a supplier with no integration, create the row first with "
            "`suppliers create-account`. Send supplier_id: null to unbind — the product stays in "
            "the catalog and live on its channels, it just stops being anyone's goods."
        ),
        body=(
            body_field(
                "supplier_id",
                nullable=True,
                clearable=True,
                help="Supplier row id (UUID). null unbinds the product from its supplier.",
            ),
            body_field(
                "supplier_product_id",
                help=(
                    "The code this supplier knows the item by — their article number. Required "
                    "when binding a product that has none yet: an order placed with them quotes it."
                ),
            ),
            body_field(
                "supplier_product_url",
                help=(
                    "The item's page at the supplier. Kept verbatim, and only for suppliers whose "
                    "URLs we cannot rebuild ourselves."
                ),
            ),
            body_field(
                "supplier_warehouse_id",
                help=(
                    "The supplier warehouse the goods ship from (`suppliers list-warehouses`). "
                    "Omitted: the product keeps its warehouse when it stays with the same "
                    "supplier, else takes the supplier's only one; a supplier with several "
                    "refuses with the list."
                ),
            ),
        ),
    ),
    Cmd(
        "set-supplier-warehouse",
        "PATCH",
        "/agent/products/{product_id}/supplier-warehouse",
        summary=(
            "Move a product to another warehouse of the supplier it already has — where its "
            "shipping is priced from. Only suppliers with no integration have warehouses "
            "(`suppliers list-warehouses`)."
        ),
        body=(
            body_field(
                "supplier_warehouse_id",
                required=True,
                help="The warehouse's id from `suppliers list-warehouses`.",
            ),
        ),
    ),
    Cmd("delete", "DELETE", "/agent/products/{product_id}", summary="Delete a product."),
    Cmd(
        "source-from-supplier",
        "POST",
        "/agent/products/source-from-supplier",
        summary="Add one supplier product to the catalog (3 supplier calls, any variant count).",
        body=(
            body_field("supplier_provider", required=True, help="Provider slug, e.g. 'cj'."),
            body_field("supplier_product_id", required=True, help="Supplier-side product id."),
            body_field(
                "destination",
                type=dict,
                required=True,
                help="Where it ships: {country_code* (ISO-3166 alpha-2), zip_code*}.",
            ),
            body_field(
                "max_variants",
                type=int,
                help="Cap variants imported (default 500, 1-2000).",
            ),
        ),
    ),
)

app = build_group(NAME, "Internal SellerClaw product catalog.", SPECS)


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name=NAME)
