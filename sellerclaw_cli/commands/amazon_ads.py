from __future__ import annotations

import typer

from sellerclaw_cli._command_group import Cmd, body_field, build_group, flag

NAME = "amazon-ads"

_ENTITIES = (
    "sp-campaigns, sp-ad-groups, sp-product-ads, sp-keywords, sp-negative-keywords, "
    "sp-campaign-negative-keywords, sp-targets, sp-negative-targets, sp-campaign-negative-targets, "
    "sb-campaigns, sb-ad-groups, sb-ads, sb-keywords, sb-negative-keywords, sb-targets, "
    "sb-negative-targets, sb-themes, sd-campaigns, sd-ad-groups, sd-product-ads, sd-targets, "
    "sd-negative-targets, sd-creatives, portfolios"
)
_ACCOUNT = (
    "`account_id` is the SellerClaw ad-account id from `ad-accounts list` — one per marketplace "
    "(country), so pick the one for the country you work on."
)
_REPORT_TYPES = (
    "spCampaigns",
    "spTargeting",
    "spSearchTerm",
    "spAdvertisedProduct",
    "spPurchasedProduct",
    "sbCampaigns",
    "sbTargeting",
    "sbSearchTerm",
    "sdCampaigns",
    "sdTargeting",
    "sdAdvertisedProduct",
)
_RECOMMENDATIONS = (
    "sp-keywords, sp-bids, sp-budget, sp-initial-budget, sp-product-targets, sp-categories, "
    "sb-keywords, sb-bids, sb-product-targets, sb-categories, sd-bids, sd-targets"
)

SPECS = (
    Cmd(
        "entities",
        "GET",
        "/agent/ads/amazon/entities",
        summary=(
            "Every Amazon Ads entity you can list, create, update and archive, with its id field, "
            "whether its state values are UPPER or lower case, its bid field and its create variants."
        ),
    ),
    Cmd(
        "list",
        "POST",
        "/agent/ads/amazon/accounts/{account_id}/entities/{entity}/list",
        summary=(
            f"List one kind of Amazon Ads entity with Amazon's own filters. {_ACCOUNT} `entity` is "
            f"one of: {_ENTITIES}."
        ),
        body=(
            body_field(
                "filters",
                type=dict,
                help='Amazon\'s list filters, e.g. {"stateFilter": {"include": ["ENABLED", "PAUSED"]}, '
                '"campaignIdFilter": {"include": ["123"]}}. Sponsored Display and Brands keywords take '
                'flat values instead: {"stateFilter": "enabled", "campaignIdFilter": "123"}.',
                example={"stateFilter": {"include": ["ENABLED", "PAUSED"]}},
            ),
            body_field("max_results", type=int, help="Rows per page, 1-100 (default 100)."),
            body_field("next_token", type=str, help="Token from the previous page's `next_token`."),
            body_field(
                "all_pages",
                type=bool,
                option="--all-pages",
                help="Follow the pages up to 1000 rows.",
            ),
        ),
        read_only=True,
    ),
    Cmd(
        "create",
        "POST",
        "/agent/ads/amazon/accounts/{account_id}/entities/{entity}",
        summary=(
            f"Create Amazon Ads entities (up to 1000 per call) in Amazon's own field names. {_ACCOUNT} "
            "New campaigns of every ad product are created paused, and a new ad group inside a running "
            "campaign too; turning them on is an `update` that goes to the owner for approval. The "
            "answer lists `succeeded` (with the new ids) and `failed` items separately."
        ),
        body=(
            body_field(
                "items",
                type=dict,
                required=True,
                repeatable=True,
                help="The entities, as Amazon expects them (see the amazon_ads_api skill).",
                example=[{"campaignId": "123", "name": "Mugs - exact", "state": "ENABLED", "defaultBid": 0.75}],
            ),
            body_field(
                "variant",
                type=str,
                choices=(
                    "product-collection",
                    "manual-collection",
                    "auto-collection",
                    "store-spotlight",
                    "video",
                    "brand-video",
                ),
                help="Sponsored Brands ads only: the ad format.",
            ),
        ),
    ),
    Cmd(
        "update",
        "PUT",
        "/agent/ads/amazon/accounts/{account_id}/entities/{entity}",
        summary=(
            f"Update Amazon Ads entities; each item carries its id field plus the fields to change. "
            f"{_ACCOUNT} Turning a campaign or ad group on, raising a budget, bid or portfolio cap on "
            "something live goes to the owner for approval (`pending_approval`, not an error); the "
            "rest of the call applies at once. A budget may rise at most 20% per call and never past "
            "the owner's max_daily_budget."
        ),
        body=(
            body_field(
                "items",
                type=dict,
                required=True,
                repeatable=True,
                help="Each item: the entity's id field and the fields to change.",
                example=[{"campaignId": "123", "state": "ENABLED"}],
            ),
        ),
    ),
    Cmd(
        "archive",
        "POST",
        "/agent/ads/amazon/accounts/{account_id}/entities/{entity}/archive",
        summary=(
            f"Archive Amazon Ads entities — permanent on Amazon (an archived entity cannot be turned "
            f"back on; pause instead when in doubt). {_ACCOUNT}"
        ),
        body=(
            body_field(
                "ids",
                type=str,
                required=True,
                repeatable=True,
                help="Ids of the entities to archive.",
                example=["123456789"],
            ),
        ),
    ),
    Cmd(
        "launch-sp",
        "POST",
        "/agent/ads/amazon/accounts/{account_id}/launch-sp",
        summary=(
            f"Build a whole Sponsored Products campaign in one call — campaign, ad group, product ads "
            f"and keywords — paused. {_ACCOUNT} Going live afterwards is one `update` of the campaign "
            "to ENABLED, which goes to the owner for approval."
        ),
        body=(
            body_field("daily_budget", type=float, required=True, help="Daily budget in the account's currency.", example=20.0),
            body_field("skus", type=str, repeatable=True, help="Seller SKUs to advertise (sellers).", example=["MUG-RED-12"]),
            body_field("asins", type=str, repeatable=True, help="ASINs to advertise (vendors)."),
            body_field("name", type=str, help="Campaign name (default: 'SP auto: <first SKU>')."),
            body_field(
                "targeting",
                type=str,
                choices=("auto", "manual"),
                help="auto: Amazon finds the searches; manual: the keywords you pass (default auto).",
            ),
            body_field("default_bid", type=float, help="Ad group default bid (default 0.5). Ask sp-bids recommendations first."),
            body_field(
                "keywords",
                type=dict,
                repeatable=True,
                help='Manual campaigns: [{"text": "red mug", "match_type": "EXACT", "bid": 0.9}] — '
                "match_type BROAD, PHRASE or EXACT; bid optional.",
            ),
            body_field(
                "negative_keywords",
                type=dict,
                repeatable=True,
                help='[{"text": "free", "match_type": "NEGATIVE_PHRASE"}] — NEGATIVE_EXACT or NEGATIVE_PHRASE.',
            ),
            body_field(
                "bidding_strategy",
                type=str,
                choices=("LEGACY_FOR_SALES", "AUTO_FOR_SALES", "MANUAL"),
                help="Dynamic bids: down only (default), up and down, or fixed.",
            ),
            body_field("start_date", type=str, help="YYYY-MM-DD (default today)."),
            body_field("end_date", type=str, help="YYYY-MM-DD, optional."),
            body_field("portfolio_id", type=str, help="Put the campaign in this portfolio."),
        ),
    ),
    Cmd(
        "launch-sd",
        "POST",
        "/agent/ads/amazon/accounts/{account_id}/launch-sd",
        summary=(
            f"Build a whole Sponsored Display campaign in one call — campaign, ad group, product ads and "
            f"targets — paused. {_ACCOUNT}"
        ),
        body=(
            body_field("daily_budget", type=float, required=True, help="Daily budget in the account's currency.", example=10.0),
            body_field("skus", type=str, repeatable=True, help="Seller SKUs to advertise (sellers).", example=["MUG-RED-12"]),
            body_field("asins", type=str, repeatable=True, help="ASINs to advertise (vendors)."),
            body_field("name", type=str, help="Campaign name."),
            body_field(
                "tactic",
                type=str,
                choices=("T00020", "T00030"),
                help="T00020: product / contextual targeting (default); T00030: audiences.",
            ),
            body_field("cost_type", type=str, choices=("cpc", "vcpm"), help="Pay per click (default) or per 1000 viewable impressions."),
            body_field("default_bid", type=float, help="Default bid (default 0.5)."),
            body_field(
                "targets",
                type=dict,
                repeatable=True,
                help="Amazon SD target items {expressionType, expression, bid}; omitted → similar "
                "products (T00020) or 30-day viewers of your products (T00030).",
            ),
            body_field("start_date", type=str, help="YYYY-MM-DD (default today)."),
            body_field("end_date", type=str, help="YYYY-MM-DD, optional."),
            body_field("portfolio_id", type=str, help="Put the campaign in this portfolio."),
        ),
    ),
    Cmd(
        "recommendations",
        "POST",
        "/agent/ads/amazon/accounts/{account_id}/recommendations/{kind}",
        summary=(
            f"Amazon's own suggestions: keywords, bids, budgets, product and category targets. {_ACCOUNT} "
            f"`kind` is one of: {_RECOMMENDATIONS}. The body is Amazon's request for that endpoint "
            "(see the amazon_ads_api skill)."
        ),
        body_freeform=True,
        read_only=True,
    ),
    Cmd(
        "brands",
        "GET",
        "/agent/ads/amazon/accounts/{account_id}/brands",
        summary=(
            f"The registered brands this account may advertise with Sponsored Brands (brandEntityId). "
            f"Empty means no Brand Registry — Sponsored Brands is not open to this seller. {_ACCOUNT}"
        ),
    ),
    Cmd(
        "upload-asset",
        "POST",
        "/agent/ads/amazon/accounts/{account_id}/assets",
        summary=(
            f"Put an image or video from a public URL into the account's Amazon asset library and get "
            f"its assetId (logos and custom images for Sponsored Brands and Display). {_ACCOUNT}"
        ),
        body=(
            body_field("url", type=str, required=True, help="Public URL of the file (e.g. from file storage)."),
            body_field("name", type=str, required=True, help="Asset name shown in Amazon's library."),
            body_field("asset_type", type=str, choices=("IMAGE", "VIDEO"), help="Default IMAGE."),
            body_field(
                "asset_sub_types",
                type=str,
                repeatable=True,
                help="LOGO, PRODUCT_IMAGE, LIFESTYLE_IMAGE, OTHER_IMAGE or BACKGROUND_VIDEO (default LOGO).",
            ),
            body_field("brand_entity_id", type=str, help="Required for sellers: brandEntityId from `brands`."),
            body_field("asins", type=str, repeatable=True, help="ASINs the asset shows, for search in the library."),
        ),
    ),
    Cmd(
        "create-report",
        "POST",
        "/agent/ads/amazon/accounts/{account_id}/reports",
        summary=(
            f"Ask Amazon for a performance report (search terms, keywords, products, placements). "
            f"Amazon builds it in minutes to a few hours: read it later with `get-report`, never ask "
            f"again meanwhile. At most 31 days per report, 95 days back (65 for search terms). {_ACCOUNT}"
        ),
        body=(
            body_field("report_type", type=str, required=True, choices=_REPORT_TYPES, help="Amazon's reportTypeId."),
            body_field("start_date", type=str, required=True, help="YYYY-MM-DD.", example="2026-11-01"),
            body_field("end_date", type=str, required=True, help="YYYY-MM-DD.", example="2026-11-30"),
            body_field("time_unit", type=str, choices=("SUMMARY", "DAILY"), help="One row per entity (default) or per day."),
            body_field("group_by", type=str, repeatable=True, help="Amazon groupBy values (default per report type)."),
            body_field("columns", type=str, repeatable=True, help="Amazon column names (default: the useful ones)."),
            body_field("filters", type=dict, repeatable=True, help='Amazon filters, e.g. [{"field": "campaignStatus", "values": ["ENABLED"]}].'),
        ),
        read_only=True,
    ),
    Cmd(
        "get-report",
        "GET",
        "/agent/ads/amazon/accounts/{account_id}/reports/{report_id}",
        summary=(
            "A report's status, and its rows (highest cost first) once COMPLETED. PENDING / PROCESSING "
            "means come back later."
        ),
        flags=(flag("limit", type=int, minimum=1, maximum=5000, default=500, help="Rows to return."),),
    ),
    Cmd(
        "metrics",
        "GET",
        "/agent/ads/amazon/accounts/{account_id}/metrics",
        summary=(
            f"Campaign spend, clicks, orders and sales from SellerClaw's copy of Amazon's reports (all "
            f"three ad products). Amazon reports with up to ~12 h delay and revises conversions for 28 "
            f"days. {_ACCOUNT}"
        ),
        flags=(flag("days", type=int, minimum=1, maximum=90, default=30, help="Trailing window in days."),),
    ),
    Cmd(
        "request",
        "POST",
        "/agent/ads/amazon/accounts/{account_id}/request",
        summary=(
            f"Read-only call to any Amazon Ads API path that has no command of its own (portfolio "
            f"budget usage, billing status, invoices…): GET, or POST to Amazon's read endpoints "
            f"(…/list, …/recommendations, …/usage, …/search). Writes are refused — use create / update "
            f"/ archive, which carry the spend guards. {_ACCOUNT}"
        ),
        body=(
            body_field(
                "method",
                type=str,
                choices=("GET", "POST"),
                help="GET (default), or POST for paths ending in /list, /recommendations, /usage or /search.",
            ),
            body_field("path", type=str, required=True, help="Amazon Ads API path."),
            body_field("params", type=dict, help="Query parameters."),
            body_field("body", type=dict, help="JSON body of a read-only POST."),
            body_field("media_type", type=str, help="Amazon's vendor media type when the path needs one."),
        ),
        body_example={
            "method": "POST",
            "path": "/sp/campaigns/budget/usage",
            "body": {"campaignIds": ["<campaign_id>"]},
        },
        read_only=True,
    ),
    Cmd(
        "action-log",
        "GET",
        "/agent/ads/amazon/action-log",
        summary="Recent Amazon Ads changes made through SellerClaw (create / update / archive / launch).",
        flags=(
            flag("entity_id", help="Only changes to this entity id."),
            flag("days", type=int, minimum=1, maximum=90, default=14, help="Look-back window in days."),
        ),
    ),
)

app = build_group(NAME, "Amazon Ads: Sponsored Products, Brands and Display, one ad account per marketplace.", SPECS)


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name=NAME)
