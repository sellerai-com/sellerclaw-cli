from __future__ import annotations

import typer

from sellerclaw_cli._command_group import Cmd, body_field, build_group, flag

NAME = "listings"

# Channel-agnostic access to the user's mirrored marketplace listings (Shopify, eBay, Amazon, …),
# keyed by the SellerClaw listing id. This is the group that reads ONE listing by id and the group
# that finds listings by any criterion — the per-channel groups (``shopify-listings``, …) own only
# the channel-specific publish/draft operations, because a SellerClaw listing id is not scoped to a
# channel and reading it through a channel group would be a lie.
SPECS = (
    Cmd(
        "get",
        "GET",
        "/agent/listings/{listing_id}",
        summary=(
            "Get one listing by its SellerClaw id, from any connected store. Use this to resolve "
            "a listing the owner referenced (e.g. an @-mentioned listing card carries this id). "
            "The listing's own id ('listing_id' — what drafting, publishing and every list hand back) "
            "answers with the whole listing: the header once plus 'variations', each variation's own "
            "id, sku, stock, option axes and whatever differs. A single-variation listing, and a "
            "variation's own id, answer with that one row."
        ),
    ),
    Cmd(
        "adopt-marketplace-version",
        "POST",
        "/agent/listings/{variation_id}/adopt-marketplace-version",
        summary=(
            "Throw away ONE VARIATION's unpublished local edits and keep what the last download read "
            "from the marketplace — takes the variation's own id (the 'variation_id' in a search "
            "entry's 'variations'; the listing's id is refused with the variations to pick from). "
            "Local and instant: it calls no marketplace. NOT needed to follow "
            "the channel — a download already adopts whatever the marketplace changed on its own, so "
            "reach for this only to abandon edits you would otherwise publish (an edit is recorded "
            "locally and only leaves on publish; this is the one place one disappears unsent). Say "
            "which pending edits it will drop before running it. Needs a prior download of this "
            "listing to have something to keep — refresh the store's listings first "
            "(`listings sync`) if it has never been read."
        ),
    ),
    Cmd(
        "search",
        "GET",
        "/agent/listings/search",
        summary=(
            "Find listings across every connected store by any mix of criteria (all AND-combined). "
            "Free text (--q: title / SKU / marketplace id), the catalog product they were published "
            "from (--product-id), an exact --sku or --remote-id, one store (--store-id), a whole "
            "channel (--platform), or a lifecycle --status. No criteria = the most recently updated "
            "listings. ONE ENTRY PER LISTING, not per variation: a 4-variant product is one result "
            "carrying 'listing_id' (the listing's own id — what a publish, an update or a readiness "
            "check takes; a variation's id is refused there with the listing id to use instead), "
            "'variation_count', the price range and the total stock, and 'variations' with only what "
            "tells the variations apart — each one's own 'variation_id', its sku, its stock, the "
            "changing option axes, and any price / status / picture that differs. A listing of one "
            "variation has no 'variations': its sku, price and stock are on the entry. A matched "
            "listing comes back whole, so searching one SKU returns that listing with all its "
            "variations named. 'total' counts listings; 'variation_rows' counts the rows behind "
            "them. For each variation's own full figures use 'listings variable'."
        ),
        flags=(
            flag("q", help="Free text: substring of the title, SKU, or marketplace id."),
            flag(
                "product_id",
                help=(
                    "Catalog product id: returns every listing published from it, one entry each "
                    "with its variations folded. The only product -> listings route there is."
                ),
            ),
            flag(
                "group_id",
                help=(
                    "Variation group id: the whole listing that group names, as one entry. This is "
                    "the id drafting and publishing hand back, so it is the one you already hold."
                ),
            ),
            flag("store_id", help="Restrict to one store (sales channel id, see `channels list`)."),
            flag("sku", repeatable=True, help="Exact SKU match (case-insensitive). Repeat for a batch."),
            flag(
                "remote_id",
                repeatable=True,
                help="Exact marketplace id (Shopify gid, eBay item id, …). Repeat for a batch.",
            ),
            flag(
                "not_in_catalog",
                type=bool,
                help=(
                    "Only listings linked to no catalog product (found on the store, not "
                    "published from the catalog)."
                ),
            ),
            flag(
                "platform",
                help="Restrict to one channel.",
                choices=(
                    "shopify",
                    "ebay",
                    "amazon",
                    "etsy",
                    "walmart",
                    "wix",
                    "woocommerce",
                    "bigcommerce",
                    "tiktok_shop",
                ),
            ),
            flag(
                "status",
                help=(
                    "Lifecycle status of the row. A draft is a listing you have not published yet "
                    "-- the same row, not a separate object; publishing moves it to 'published'. "
                    "'withdrawn' (taken off sale, restorable) and 'removed' are NOT 'unpublished'."
                ),
                choices=("draft", "active", "published", "withdrawn", "removed"),
            ),
            flag(
                "has_unpublished_changes",
                type=bool,
                help=(
                    "true = listings with edits recorded locally that have not reached the channel "
                    "yet. This is the set to publish, and the first step of updating live listings."
                ),
            ),
            flag(
                "changed_since",
                help=(
                    "Only listings something actually changed on since this moment (ISO-8601). "
                    "Read from the change history, not the row's updated_at -- the background "
                    "stock sync bumps that on rows nobody touched."
                ),
            ),
            flag(
                "changed_by",
                repeatable=True,
                help=(
                    "Who changed it; repeat the flag to combine (e.g. --changed-by owner "
                    "--changed-by agent = 'changed by a person')."
                ),
                choices=("owner", "agent", "sync", "marketplace", "unknown"),
            ),
            flag(
                "sale_state",
                repeatable=True,
                help=(
                    "Whether a shopper can buy it; repeat to combine. --sale-state out_of_stock "
                    "--sale-state not_selling = 'what is not selling': live listings with nothing "
                    "to sell, or that the channel hides, is reviewing, refused or lost. A live "
                    "listing nobody can buy is still status 'active', so --status cannot ask this."
                ),
                choices=("selling", "out_of_stock", "not_selling", "not_published"),
            ),
            flag("limit", type=int, minimum=1, maximum=200, default=25, help="Max results per page."),
            flag("offset", type=int, minimum=0, default=0, help="Results to skip (paging)."),
        ),
    ),
    Cmd(
        "history",
        "GET",
        "/agent/listings/history",
        summary=(
            "What has changed on your listings, newest first -- who changed it and whether it "
            "reached the channel. The question a listing row cannot answer: a price on the row is "
            "just a number, here it is 'the agent set it at 14:02 and it reached eBay at 14:06', or "
            "'the supplier sync moved it'. Use it to check your own work after an edit "
            "(--changed-by is on 'search'; here use --source agent --since), to explain a value "
            "(--field price), and to find what is still owed to the channel (--only-undelivered). "
            "Entries are never deleted: a delivered edit keeps its delivered_at, and an edit "
            "dropped by taking the marketplace's version stays as 'discarded'. Each entry names the "
            "listing by its own id; an edit made to every variation at once is ONE entry, and "
            "'variation_ids' appears only when it touched some of them. 'total' counts the changes "
            "as recorded (one per variation), so a page can stand for more of them than it lists."
        ),
        flags=(
            flag(
                "listing_id",
                help="One listing's history: the listing's own id reads every variation, a variation's id just its own.",
            ),
            flag("store_id", help="Restrict to one store (sales channel id, see `channels list`)."),
            flag(
                "field",
                repeatable=True,
                help="Only these fields (e.g. price, quantity, title, status). Repeat to combine.",
            ),
            flag(
                "source",
                repeatable=True,
                help=(
                    "Who made the change. 'sync' is our own upkeep (supplier stock, markup "
                    "recompute); 'marketplace' is their own value as a download read it; 'unknown' "
                    "means the write path did not declare itself. Repeat to combine."
                ),
                choices=("owner", "agent", "sync", "marketplace", "unknown"),
            ),
            flag("since", help="Only changes at or after this moment (ISO-8601)."),
            flag("until", help="Only changes at or before this moment (ISO-8601)."),
            flag(
                "only_undelivered",
                type=bool,
                help="Only edits still waiting for a publish to carry them to the channel.",
            ),
            flag("limit", type=int, minimum=1, maximum=200, default=50, help="Max results per page."),
            flag("offset", type=int, minimum=0, default=0, help="Results to skip (paging)."),
        ),
    ),
    Cmd(
        "variable",
        "GET",
        "/agent/listings/variable",
        summary=(
            "Get one WHOLE variable listing on one store — every variation folded under a single "
            "header (status span, price range, total stock, copy, gallery) plus 'variations' — "
            "each variation's own id, sku, stock, option axes and whatever differs — and the "
            "listing's open problems. Name it with --group-id (the listing's own id, 'listing_id' on "
            "every list entry) plus --store-id (its id or its domain). Report it to the owner as ONE "
            "variable listing (one card), never as N separate rows."
        ),
        flags=(
            flag(
                "group_id",
                required=True,
                help=(
                    "The listing's own id — 'listing_id' on any list or search entry "
                    "(`listings search --product-id <uuid>` turns a catalog product into one). Works for a listing found on the store as well as one published from the "
                    "catalog, and it does not change when a draft goes live."
                ),
            ),
            flag(
                "store_id",
                required=True,
                help="The store: its sales channel id or its domain (see `channels list`).",
            ),
        ),
    ),
    Cmd(
        "sync",
        "POST",
        "/agent/stores/{store_id}/listings/sync",
        summary=(
            "Re-read one store's catalog from its marketplace into the SellerClaw mirror. Reads "
            "otherwise come from the mirror, which refreshes on a schedule and can be hours or days "
            "behind. Queues the job and returns the mirror's current synced_at: poll the store's "
            "listings until synced_at moves past it. Use before an irreversible step, or after a "
            "change made outside SellerClaw that should be reflected back."
        ),
    ),
    # --- Bulk draft workflow: see drafts -> check readiness -> bulk-fix -> bulk publish ---
    Cmd(
        "drafts",
        "GET",
        "/agent/listings/drafts",
        summary=(
            "List one store's draft listings — the ones prepared locally but not yet published. One "
            "entry per listing: its 'listing_id' (the id a publish or a bulk-update takes) and "
            "'variations' naming each variation by its own id, sku and stock, plus a quick 'ready' "
            "flag and 'blocking_fields', so you can see which drafts still need work before a bulk "
            "publish. 'ready' is true only when EVERY variation would publish, "
            "because that is what a publish judges. Scoped to one store (--store-id is required): "
            "you work a store at a time, and a store already fixes the channel. For the full, "
            "product-group-aware readiness (the same one a publish enforces) use "
            "'listings readiness'."
        ),
        flags=(
            flag(
                "store_id",
                required=True,
                help="The store to list drafts for (sales channel id, see `channels list`).",
            ),
            flag("limit", type=int, minimum=1, maximum=200, default=50, help="Max results per page."),
            flag("offset", type=int, minimum=0, default=0, help="Results to skip (paging)."),
        ),
    ),
    Cmd(
        "readiness",
        "POST",
        "/agent/listings/readiness",
        summary=(
            "Dry-run publish readiness for a set of listings — no marketplace call, no changes. Each "
            "id must be the listing's own (variation-group) id: a variation's id is refused with the "
            "listing id to use instead, because readiness belongs to the whole listing. For "
            "each id: 'ready' plus the blocking 'issues' that would stop a publish (the same checks "
            "the real publish runs, so the answer can't drift) and soft 'hints' worth fixing first "
            "(e.g. no image). Product-group-aware: one broken variant marks the whole product "
            "not-ready. Run this before a bulk publish to see exactly what to fix."
        ),
        body=(
            body_field(
                "listing_ids",
                repeatable=True,
                required=True,
                help=(
                    "The listings' own ids to check. A variation's id is refused with the listing id "
                    "to use instead (use_instead)."
                ),
            ),
        ),
        read_only=True,
    ),
    Cmd(
        "check",
        "POST",
        "/agent/listings/consistency-check",
        summary=(
            "Flag the odd-one-out in a batch before publishing: a price far from the batch median "
            "(a likely typo), or the only listing missing an image or a description when the others "
            "have them. Advisory only — nothing here blocks a publish. Ids are the listings' own — "
            "a variation's is refused with the listing id to use instead, so a 20-size product "
            "cannot outvote the batch. Set 'group_by_category' to "
            "compare each listing only against others in its own marketplace category."
        ),
        body=(
            body_field(
                "listing_ids",
                repeatable=True,
                required=True,
                help=(
                    "The listings' own ids to compare. A variation's id is refused with the listing "
                    "id to use instead (use_instead)."
                ),
            ),
            body_field(
                "group_by_category",
                type=bool,
                help="Compare each listing only against others in its marketplace category.",
            ),
        ),
        read_only=True,
    ),
    Cmd(
        "set-price-stock",
        "POST",
        "/agent/listings/price-stock",
        summary=(
            "Change price and/or stock on the marketplace NOW, for listings in any of the owner's "
            "stores (eBay, Shopify, Amazon, Walmart, WooCommerce, Wix, Etsy, BigCommerce, TikTok "
            "Shop) — the call to use for 'reprice these', 'set stock to 0', 'raise prices 10%'. "
            "Each item is a listing_id (the listing's own id from `listings search`) plus "
            "variation_id when the listing has several variations, and a price and/or quantity: "
            "only what you send changes. Each item comes back with its own ok/error — one store's "
            "refusal never sinks the others. A price set here is the owner's decision and stays: "
            "on a listing that followed supplier cost x markup the answer says "
            "follows_catalog_price=false, so tell the owner its price no longer tracks the "
            "supplier. Only listings on sale take a push — a draft goes through `listings "
            "bulk-update` and its publish; the seller's SellerCart shop is changed with `listings "
            "bulk-update`, live at once."
        ),
        body=(
            body_field(
                "items",
                type=dict,
                repeatable=True,
                required=True,
                help=(
                    "Up to 100 changes, each {listing_id, variation_id?, price?, quantity?, "
                    "compare_at_price?}; price and/or quantity required (compare_at_price, the "
                    "'was' price, shows on Shopify only)."
                ),
                example=[
                    {"listing_id": "<uuid>", "price": 24.99},
                    {"listing_id": "<uuid>", "variation_id": "<uuid>", "quantity": 0},
                ],
            ),
        ),
    ),
    Cmd(
        "bulk-update",
        "POST",
        "/agent/listings/bulk-update",
        summary=(
            "Apply per-listing changes to many listings at once — published ones too, not only "
            "drafts — and get each one's fresh readiness back in the same call. Body: 'items' is a "
            "list of {listing_id, patch:{title?, description?, brand?, sell_prices?, quantities?, "
            "images?, variation_images?, videos?, attributes?, variation_options?, weight_grams?, "
            "box_id?, sync_package?}} — the "
            "listing_id is the listing's own id, and a "
            "variation's id is refused up front with the listing id to use instead (the whole "
            "batch, before anything is written); sell_prices / quantities are keyed by SKU. Nothing "
            "reaches a marketplace here: each edit is written locally and recorded as owed, and the "
            "next publish delivers it — except a live listing's weight and box, which go out on "
            "their own within minutes (Walmart at most hourly; TikTok Shop with the next publish). "
            "A field a channel's publish cannot carry is refused with the "
            "reason — item specifics ('attributes') go to eBay, Etsy, TikTok Shop, Walmart and "
            "SellerCart; videos go to Shopify, Wix, SellerCart and eBay; an Amazon offer takes price/stock "
            "only (its copy and photos belong to the ASIN card), and the draft of a new Amazon page is "
            "changed with `amazon-listings update`. The seller's own "
            "SellerCart shop is the exception to the debt: that row *is* the shop, so the edit is "
            "on the page as soon as this returns and there is no publish to wait for — never tell "
            "the owner a shop change is queued. One failing item does not sink the rest. To change "
            "a price or stock on the marketplace right now instead, use `listings set-price-stock`."
        ),
        body=(
            body_field(
                "items",
                type=list,
                required=True,
                help=(
                    "List of {listing_id, patch}. patch keys: title, description, brand (the "
                    "brand as the owner names it; \"\" clears it), sell_prices "
                    "(SKU->price), quantities (SKU->qty), images (the listing's whole gallery in "
                    "publish order — the first is the cover, and the list replaces what was "
                    "there), variation_images (variation listing id -> photo URL, null clears one), "
                    "videos (Shopify, Wix, SellerCart and eBay: the listing's whole list of videos, "
                    "shown after the photos so the cover stays a photo; any public MP4/MOV/WEBM link "
                    "up to 50 MB — eBay takes one MP4/MOV — a generated video's result_url works; [] "
                    "removes them, and a video the seller uploaded in the store's own admin is never "
                    "touched), "
                    "attributes (item specifics, name -> list of values, each name "
                    "spelled as `attributes schema` gives it; the map replaces the listing's whole "
                    "set, so send the ones to keep too — `listings get` shows them. On Etsy and "
                    "TikTok Shop a name or value the category does not list is refused with the ones "
                    "it takes), variation_options (SellerCart only: variation listing id -> its "
                    "options as a buyer picks them, e.g. {\"Color\": \"Pink\"}; each named "
                    "variation's set is replaced whole, so rename an option for every variation in "
                    "one patch; a listing of one variation is named by its listing_id; the catalog "
                    "keeps the supplier's words), weight_grams (what one unit of the goods weighs, in grams, without "
                    "the box — eBay prices calculated postage from it and refuses a listing without "
                    "it; null clears it), box_id (one of the seller's boxes from `shipping-boxes "
                    "list`; null takes the listing out of any box) and sync_package (true: follow the "
                    "catalog product's weight and box again, copied at once; false: keep the "
                    "listing's own; not in the same patch as weight_grams / box_id). A listing "
                    "follows its catalog product's weight and box until either is set on it; Wix, "
                    "WooCommerce and Amazon refuse both."
                ),
                example=[
                    {"listing_id": "<uuid>", "patch": {"title": "New title"}},
                    {
                        "listing_id": "<uuid>",
                        "patch": {"images": ["https://.../front.jpg", "https://.../back.jpg"]},
                    },
                    {
                        "listing_id": "<uuid>",
                        "patch": {"videos": ["https://api.sellerclaw.ai/agent/files/<id>/clip.mp4"]},
                    },
                    {"listing_id": "<uuid>", "patch": {"weight_grams": 28, "box_id": "<box uuid>"}},
                    {"listing_id": "<uuid>", "patch": {"sync_package": True}},
                    {"listing_id": "<uuid>", "patch": {"attributes": {"Material": ["Cotton"]}}},
                ],
            ),
        ),
    ),
    Cmd(
        "delete-drafts",
        "POST",
        "/agent/listings/delete-drafts",
        summary=(
            "Delete draft listings — draft-only, and purely local. Two lists, and they mean "
            "different things: 'listing_ids' (the listings' own ids) delete a whole draft; "
            "'variation_ids' delete one variation of it and leave its siblings staged — pass at "
            "least one of the two. A draft was never pushed to a "
            "marketplace, so this removes only the local row and calls no marketplace. Anything that "
            "is not a draft is left untouched and reported with the reason, so a live listing is never "
            "torn down here by mistake — remove a published listing through its own store's listings "
            "command. Ids that aren't yours come back in 'unknown_ids'."
        ),
        body=(
            body_field(
                "listing_ids",
                repeatable=True,
                help="The listings' own ids: whole drafts to delete.",
            ),
            body_field(
                "variation_ids",
                repeatable=True,
                help=(
                    "Variations' own ids (a search entry's 'variations'): single draft variations to "
                    "delete, leaving their siblings staged."
                ),
            ),
        ),
    ),
    Cmd(
        "create-drafts",
        "POST",
        "/agent/stores/{store_id}/create-drafts",
        job_poll_path="/agent/stores/{store_id}/bulk-listing-jobs/{job_id}",
        summary=(
            "Draft catalog products onto ANY store — one command for every marketplace. Body: "
            "'products' is a list of {product_id, title?, description?, images?, attributes?, "
            "category_external_id?} — everything describing the goods is stated per product, so a "
            "batch of "
            "ten gets ten descriptions, not one repeated. 'product_ids' is the shorthand when the "
            "catalog's own text will do. 'channel' carries what belongs to the account rather than "
            "the goods (eBay policies and api_kind, Etsy who_made, Walmart item spec) and is "
            "validated against this store's platform. Returns the job; poll 'listings bulk-job'."
        ),
        body=(
            body_field(
                "products",
                type=list,
                help=(
                    "List of {product_id, title?, description?, images?, attributes?, "
                    "category_external_id?}. The description is the listing's own copy — the "
                    "catalog product's text is a seed, not a description. images is the whole "
                    "gallery in publish order, first one the cover. category_external_id is where "
                    "to file this one product, in the marketplace's own id (the `external_id` from "
                    "`categories`, not our `category_id`); omit it and the product is placed for "
                    "you."
                ),
                example=[
                    {
                        "product_id": "<uuid>",
                        "description": "<the listing's own copy>",
                        "category_external_id": "<marketplace category id>",
                    },
                    {"product_id": "<uuid>"},
                ],
            ),
            body_field(
                "product_ids",
                repeatable=True,
                help="Shorthand: catalog product UUIDs to draft with the catalog's own copy.",
            ),
            body_field(
                "channel",
                type=dict,
                help=(
                    "This marketplace's own fields, settled once for the batch — eBay: api_kind, "
                    "fulfillment_policy_id, payment_policy_id, return_policy_id, "
                    "merchant_location_key, condition, condition_description, sell_prices; Etsy: "
                    "taxonomy_id, "
                    "shipping_profile_id, return_policy_id, who_made, when_made, is_supply; "
                    "Walmart: the item spec and sell_prices; TikTok: category_id; Amazon: asins, "
                    "asin_titles, condition_type, sell_prices, new_pages (a page Amazon does not have "
                    "yet, see `amazon-listings draft`). A "
                    "field another marketplace uses is refused by name."
                ),
                example={"api_kind": "trading"},
            ),
        ),
    ),
    Cmd(
        "bulk-publish",
        "POST",
        "/agent/stores/{store_id}/bulk-listing-jobs",
        job_poll_path="/agent/stores/{store_id}/bulk-listing-jobs/{job_id}",
        summary=(
            "Publish or withdraw many listings on one store in the background, resumably. Body: "
            "'kind' (publish/withdraw), 'listing_ids' — the listings' own ids, one per listing "
            "however many variations it holds; a variation's id is refused with the listing id to "
            "use instead, and the 25-per-job cap counts listings — and 'only_ready' (default true) "
            "which, on a "
            "publish, skips listings that would be rejected — they are recorded as failed up front "
            "with their readiness issues and never sent, so the ready ones still go out. On a "
            "publish, 'variation_ids' names withdrawn variations to put back on sale (WooCommerce "
            "and SellerCart): each must be withdrawn and belong to one of the named listings — a "
            "plain publish never revives a size taken off on its own. Returns the "
            "job immediately; poll 'listings bulk-job' for per-listing progress. Re-running a job "
            "skips items already done."
        ),
        body=(
            body_field(
                "kind",
                required=True,
                choices=("publish", "withdraw"),
                help="publish drafts, or withdraw live listings.",
            ),
            body_field(
                "listing_ids",
                repeatable=True,
                required=True,
                help=(
                    "The listings' own ids to publish/withdraw. A variation's id is refused with the "
                    "listing id to use instead (use_instead)."
                ),
            ),
            body_field(
                "variation_ids",
                repeatable=True,
                help=(
                    "Withdrawn variations to put back on sale with this publish (WooCommerce and "
                    "SellerCart): the variations' own ids, each withdrawn and belonging to one of "
                    "the listing_ids."
                ),
            ),
            body_field(
                "only_ready",
                type=bool,
                help="On publish: skip (and report) listings that aren't publishable. Default true.",
            ),
        ),
    ),
    Cmd(
        "bulk-jobs",
        "GET",
        "/agent/stores/{store_id}/bulk-listing-jobs",
        summary="List recent bulk publish/withdraw jobs for a store.",
    ),
    Cmd(
        "bulk-job",
        "GET",
        "/agent/stores/{store_id}/bulk-listing-jobs/{job_id}",
        summary=(
            "Get one bulk job's status and per-listing outcomes (succeeded / failed with the "
            "reason, still pending). Each item is one listing, named by its 'listing_id', and on a "
            "publish asked to revive withdrawn variations carries the 'variation_ids' it will bring "
            "back. Poll this after 'bulk-publish' until nothing is pending."
        ),
    ),
)

app = build_group(NAME, "Marketplace listings across all stores (by SellerClaw id).", SPECS)


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name=NAME)
