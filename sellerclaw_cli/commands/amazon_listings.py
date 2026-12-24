from __future__ import annotations

import typer

from sellerclaw_cli._command_group import Cmd, LONG_TIMEOUT_SECONDS, SYNC_STOCK_PARTIAL_HELP, body_field, build_group, flag
from sellerclaw_cli.commands._listing_shape import LISTING_ENTRY_SHAPE

NAME = "amazon-listings"

# Amazon listings: reads come from the unified SellerClaw mirror (warmed on connect + refreshed
# periodically); pass --live on search to hit Amazon directly. Stock sync is always live.
SPECS = (
    Cmd(
        "list",
        "GET",
        "/agent/stores/{store_id}/listings",
        summary=(
            f"{LISTING_ENTRY_SHAPE} "
            "List the store's Amazon listings from the SellerClaw mirror. `total` is the filter-aware "
            "match count, not the size of this page — page through the rest with `--offset`."
        ),
        flags=(
            flag(
                "status",
                choices=("active", "published", "draft", "withdrawn"),
                help="Mirror status to filter by; omit for all.",
            ),
            flag("search", help="Match title, SKU, or remote id."),
            flag("limit", type=int, minimum=1, maximum=100, default=25, help="Max listings per page."),
            flag("offset", type=int, minimum=0, default=0, help="Results to skip (paging)."),
        ),
    ),
    Cmd(
        "summary",
        "GET",
        "/agent/stores/{store_id}/listings/summary",
        summary=(
            "Aggregate stats over the store's Amazon listings (row count, total & zero stock, "
            "price min/max/avg, currencies). FBA offers, stocked in Amazon's warehouse, count in "
            "amazon_warehouse_rows, not as zero stock. Use this instead of listing every row for an "
            "overview."
        ),
        flags=(
            flag(
                "status",
                choices=("active", "published", "draft", "withdrawn"),
                help="Mirror status to filter by; omit for all.",
            ),
        ),
    ),
    Cmd(
        "search",
        "GET",
        "/agent/stores/{store_id}/listings/search",
        summary=(
            f"{LISTING_ENTRY_SHAPE} "
            "Search one store's Amazon listings by title, SKU, or remote id. Default: the local "
            "mirror (carries a SellerClaw id for chat cards). Pass --live to query Amazon directly "
            "for current price/stock (no SellerClaw id)."
        ),
        flags=(
            flag("q", required=True, help="Search text (matched as a substring of title/SKU/remote id)."),
            flag(
                "type",
                help="Live-search field: sku (default) or asin; ignored by the mirror.",
            ),
            flag(
                "live",
                type=bool,
                help="Query Amazon live instead of the mirror — current price/stock, but no SellerClaw id.",
            ),
            flag("limit", type=int, minimum=1, maximum=100, default=25, help="Max listings per page."),
        ),
    ),
    Cmd(
        "sync-stock",
        "POST",
        "/agent/stores/{store_id}/listings/sync-stock",
        summary=(
            "Change the price and/or merchant quantity of existing Amazon offers on the marketplace right now — it "
            "lands in this call, no publish needed (`listings set-price-stock` does the same by "
            "SellerClaw listing id, across stores) "
            '(body: {"items": [{"sku": "...", "quantity": 5, "price": 19.99}]}). '
            "Amazon manages FBA quantity itself."
        ),
        body=(
            body_field(
                "items",
                type=dict,
                repeatable=True,
                help="Offers to update, each {sku, quantity?, price?} (remote_id works for an "
                "offer we already mirror). " + SYNC_STOCK_PARTIAL_HELP,
            ),
        ),
    ),
    Cmd(
        "find-asin",
        "POST",
        "/agent/amazon/stores/{store_id}/catalog/search",
        summary=(
            "Find the Amazon catalog item (ASIN) to sell on — the first step of publishing. "
            "Search by barcode for an exact match, or by keywords for candidates. Keyword hits are "
            "candidates only: confirm the right one before drafting, because offering on the wrong "
            "catalog item can get the seller suspended. No page of this product: draft a new one "
            "('draft' with 'new_pages'). A page of the same product the seller may not sell on is "
            "opened by Amazon's approval, not by a second page."
        ),
        body=(
            body_field("keywords", help="Product name or search text, e.g. 'wireless earbuds ANC'."),
            body_field(
                "identifiers",
                repeatable=True,
                help="Exact lookup by product identifier (a barcode, or an ASIN itself).",
            ),
            body_field(
                "identifiers_type",
                help="Kind of identifier passed: ASIN, UPC, EAN, GTIN, ISBN, JAN, MINSAN, SKU.",
            ),
            body_field("limit", type=int, help="Max candidates to return (1-20, default 10)."),
        ),
        read_only=True,
    ),
    Cmd(
        "draft",
        "POST",
        "/agent/amazon/stores/{store_id}/listings/draft",
        job_poll_path="/agent/stores/{store_id}/bulk-listing-jobs/{job_id}",
        timeout=LONG_TIMEOUT_SECONDS,
        summary=(
            "Create local DRAFTS from catalog products before publishing. Each product is one of two "
            "things. An offer on a page Amazon has: every variation names its OWN ASIN in 'asins' "
            "(use 'find-asin' first), the page owns the title, images and description, and an ASIN "
            "the store already sells is rejected. Or a new page Amazon does not have: name the "
            "product in 'new_pages', where {} is enough to start, and a product with variations gets "
            "one page for all of them. The job's answer says what each new page still lacks "
            "('new_page.needed') and what to do next ('new_page.next_step'). Nothing is sent to "
            "Amazon here."
        ),
        body=(
            body_field(
                "product_ids",
                repeatable=True,
                required=True,
                help="Catalog product UUIDs to stage as Amazon drafts.",
            ),
            body_field(
                "asins",
                type=dict,
                help='ASIN to sell on, keyed by variation SKU, e.g. {"SKU-1": "B07N4M94X4"}.',
            ),
            body_field(
                "asin_titles",
                type=dict,
                help="Catalog titles of the chosen ASINs, keyed by SKU — kept as proof of what was matched.",
            ),
            body_field(
                "new_pages",
                type=dict,
                help="Products Amazon has no page for, by catalog product id: {product_id: {product_type?, "
                "title?, description?, brand?, barcode?, barcode_exempt?, facts?, variation_theme?, "
                "variations?}}. {} is enough to start; the rest is taken from the catalog or named as "
                "missing. 'brand' and 'barcode' come from the owner, never from the supplier. 'variations' "
                "is keyed by catalog SKU: {barcode?, facts?, photo?}.",
                example={"<product uuid>": {}},
            ),
            body_field(
                "sell_prices",
                type=dict,
                help="Prices by catalog SKU, instead of the store's markup.",
            ),
            body_field(
                "condition_type",
                help="Condition of the goods, e.g. new_new (default), used_good, refurbished_refurbished.",
            ),
        ),
    ),
    Cmd(
        "list-product-types",
        "GET",
        "/agent/amazon/stores/{store_id}/product-types",
        summary=(
            "Product types Amazon suggests for a title, best first. Needed only when the draft of a "
            "new page took none or the wrong one: a draft takes the first suggestion by itself."
        ),
        flags=(
            flag("title", required=True, help="The product in plain words, e.g. 'dog puzzle feeder'."),
        ),
    ),
    Cmd(
        "get-product-type",
        "GET",
        "/agent/amazon/stores/{store_id}/product-types/{name}",
        summary=(
            "What a new page of one product type has to say: the required facts with the values Amazon "
            "takes, the optional ones by name, and what its variations may differ by. 'field' in the "
            "answer is the key a fact is sent under in 'facts'; 'owner_only' ones are asked of the owner."
        ),
        flags=(
            flag(
                "field",
                repeatable=True,
                help="Describe this field in full, with every value Amazon takes.",
            ),
        ),
    ),
    Cmd(
        "check-new-pages",
        "POST",
        "/agent/amazon/stores/{store_id}/new-pages/check",
        timeout=LONG_TIMEOUT_SECONDS,
        summary=(
            "Have Amazon check drafts of new pages. Creates nothing on Amazon. Answers one page per "
            "listing: its 'stage', what is 'needed', what Amazon refused ('refusals') and 'next_step'. "
            "Run it again after every change to the page."
        ),
        body=(
            body_field(
                "listing_ids",
                repeatable=True,
                required=True,
                help="The listings' own ids. Up to 60 variations between them in one call.",
            ),
        ),
        read_only=True,
    ),
    Cmd(
        "publish-new-pages",
        "POST",
        "/agent/amazon/stores/{store_id}/new-pages/publish",
        summary=(
            "Ask the owner to have new pages created on Amazon. Always waits for the owner's own yes, "
            "whatever their approval setting: a page's brand and barcode cannot be changed once it "
            "exists. After the yes the pages are sent by themselves; do not publish them again. Amazon "
            "must have accepted 'check-new-pages' on each page as it is now, and a page edited after "
            "the ask needs a new one. Show the owner what the answer lists in 'pages', brand and "
            "barcode first."
        ),
        body=(
            body_field(
                "listing_ids",
                repeatable=True,
                required=True,
                help="The listings' own ids: up to 20 pages with up to 60 variations between them.",
            ),
            body_field(
                "variation_ids",
                repeatable=True,
                help="Only these variations of the listings above, to go ahead without the ones that are "
                "not ready. The others can be asked about later and join the same page.",
            ),
        ),
    ),
    Cmd(
        "publish",
        "POST",
        "/agent/amazon/stores/{store_id}/listings/publish",
        timeout=LONG_TIMEOUT_SECONDS,
        summary=(
            "Publish DRAFT offers on pages Amazon already has. A new page first goes through "
            "'publish-new-pages'; once the owner has agreed to it, this sends it again "
            '(body: {"listing_ids": ["<uuid>", ...]}). Async: Amazon only *accepts* the submission, '
            "so rows stay draft (publish_state 'submitted') until the offer actually goes live — "
            "poll publish-status for the result. A row the seller is not allowed to list fails on "
            "its own without failing the batch."
        ),
        body=(
            body_field(
                "listing_ids",
                repeatable=True,
                required=True,
                help="The listings' own ids ('listing_id' from list/search; a variation's id is refused) to publish to the store.",
            ),
        ),
    ),
    Cmd(
        "publish-status",
        "GET",
        "/agent/amazon/stores/{store_id}/listings/{listing_id}/publish-status",
        summary=(
            "Check where an offer got to: publish_state is submitted (still settling), done (live — "
            "read 'sale_blockers', what keeps shoppers from buying it, such as zero_stock), error "
            "(see 'issues', and 'restrictions' for the Seller Central approval link), or timeout."
        ),
    ),
    Cmd(
        "withdraw",
        "POST",
        "/agent/amazon/stores/{store_id}/listings/withdraw",
        summary=(
            "Remove our offers from Amazon (body: {\"listing_ids\": [...], \"variation_ids\": [...]}, "
            "at least one). 'listing_ids' takes every offer of each listing off; 'variation_ids' takes "
            "single offers off (a variation's own id from list/search). The catalog items stay — they "
            "were never ours. The rows are kept for history. Returns one entry per listing."
        ),
        body=(
            body_field(
                "listing_ids",
                repeatable=True,
                help="The listings' own ids ('listing_id' from list/search): every offer of each is withdrawn.",
            ),
            body_field(
                "variation_ids",
                repeatable=True,
                help="Single offers to withdraw, by the variation's own id ('variation_id' from list/search).",
            ),
        ),
    ),
    Cmd(
        "update",
        "PATCH",
        "/agent/amazon/stores/{store_id}/listings/{variation_id}",
        summary=(
            "Change one Amazon offer or draft. Price and quantity: named by the offer's own id (a "
            "'variation_id' from list/search; a single-offer listing's 'listing_id' works too), pushed "
            "to Amazon immediately when the offer is live. The draft of a new page: 'new_page' with the "
            "listing's own id in place of 'variation_id' changes it for every variation, with a "
            "variation's id for that one alone; the answer says what the page still lacks. A draft can also move between the two "
            "kinds: 'asin' puts it on a page Amazon has, and 'new_page' with a 'product_type' makes it "
            "a new page. A live offer's ASIN cannot be changed: withdraw and draft again."
        ),
        body=(
            body_field("sell_price", type=float, help="New price for this offer."),
            body_field("quantity", type=int, help="New merchant-fulfilled stock quantity."),
            body_field("asin", help="Drafts only: the existing Amazon page to sell this product on."),
            body_field("asin_title", help="The title that page has in the Amazon catalog, for the record."),
            body_field(
                "new_page",
                type=dict,
                help="What to change on the draft of a new page; what is left out stays: {product_type?, "
                "title?, description?, brand?, barcode?, barcode_exempt?, condition_type?, images?, facts?, "
                "variation_theme?, variations?}. 'facts' are added by Amazon's field name, null takes one "
                "off. 'images' is every photo in order, the main one first. 'variations' is keyed by "
                "variation_id: {barcode?, facts?, photo?}; a variation's own 'photo' is its main one and "
                "goes before the 'images'.",
                example={"brand": "<as the owner states it>", "facts": {"color": "Green"}},
            ),
        ),
    ),
)

app = build_group(
    NAME,
    "Amazon listings: read offers (mirror, --live on search), sync price/stock, publish an offer on a "
    "page Amazon has (find-asin → draft → publish), or create a page it does not have (draft with "
    "new_pages → check-new-pages → publish-new-pages, on the owner's yes).",
    SPECS,
)


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name=NAME)
