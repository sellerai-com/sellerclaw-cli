from __future__ import annotations

import typer

from sellerclaw_cli._command_group import Cmd, body_field, build_group, flag

NAME = "facebook-ads"

SPECS = (
    # Campaigns (mirror of google-ads)
    Cmd(
        "list-campaigns",
        "GET",
        "/agent/ads/facebook/campaigns",
        summary="List Meta Ads campaigns.",
        flags=(
            flag("status", help="Filter by status."),
            flag("limit", type=int, help="Max results."),
        ),
    ),
    Cmd("get-campaign", "GET", "/agent/ads/facebook/campaigns/{campaign_id}", summary="Get one campaign."),
    Cmd(
        "create-campaign",
        "POST",
        "/agent/ads/facebook/campaigns",
        summary="Create a campaign.",
        body=(
            body_field("name", required=True, help="Campaign name shown in Ads Manager."),
            body_field(
                "objective",
                required=True,
                help="Campaign objective, e.g. OUTCOME_SALES, OUTCOME_TRAFFIC, OUTCOME_LEADS.",
                example="OUTCOME_SALES",
            ),
            # Where the budget sits is decided here, not later: a campaign budget (CBO) means every
            # ad set under it is created without one, and no budget here means each ad set brings
            # its own. Undeclared, this choice was invisible and every campaign came out budgetless.
            body_field(
                "daily_budget",
                type=float,
                help=(
                    "Daily budget in the account currency (50 = $50). Sets campaign budget "
                    "optimization: ad sets under it then carry no budget of their own."
                ),
            ),
            body_field(
                "lifetime_budget",
                type=float,
                help="Lifetime budget in the account currency, instead of daily_budget. Same CBO effect.",
            ),
            body_field(
                "special_ad_categories",
                type=list,
                help=(
                    'Regulated categories, e.g. ["HOUSING"], ["CREDIT"], ["EMPLOYMENT"]. Defaults '
                    "to none — send it only when the ads really are in one."
                ),
            ),
            body_field("status", help="Ignored — campaigns are always created paused; activate via PATCH."),
        ),
        body_strict=False,
    ),
    Cmd(
        "update-campaign",
        "PATCH",
        "/agent/ads/facebook/campaigns/{campaign_id}",
        summary="Update a campaign (status, budget, …).",
        body_freeform=True,
    ),
    # Ad sets
    Cmd(
        "list-adsets",
        "GET",
        "/agent/ads/facebook/campaigns/{campaign_id}/adsets",
        summary="List ad sets in a campaign.",
        flags=(flag("status", help="Filter by status."),),
    ),
    Cmd(
        "create-adset",
        "POST",
        "/agent/ads/facebook/adsets",
        summary="Create an ad set.",
        body=(
            body_field("campaign_id", required=True, help="Parent campaign id."),
            body_field("name", required=True, help="Ad set name."),
            # Budget lives at exactly one level: on the campaign (budget optimization) or on the
            # ad set. Demanding the pair here made an ad set under a budgeted campaign impossible
            # to create at all — every attempt was one Meta rejects.
            body_field(
                "daily_budget",
                type=float,
                help="Daily budget in the account currency (50 = $50). Omit under campaign budget optimization.",
            ),
            body_field(
                "bid_strategy",
                help="Bid strategy, e.g. LOWEST_COST_WITHOUT_CAP, COST_CAP, LOWEST_COST_WITH_BID_CAP. Goes with daily_budget.",
                example="LOWEST_COST_WITHOUT_CAP",
            ),
            body_field(
                "bid_amount",
                type=float,
                help="Bid cap / cost target in the account currency. Required for COST_CAP and LOWEST_COST_WITH_BID_CAP.",
            ),
            body_field(
                "billing_event",
                help="What Meta charges for: IMPRESSIONS (default), LINK_CLICKS, THRUPLAY.",
                example="IMPRESSIONS",
            ),
            body_field(
                "optimization_goal",
                required=True,
                help="Optimization goal, e.g. OFFSITE_CONVERSIONS, LINK_CLICKS, IMPRESSIONS.",
                example="OFFSITE_CONVERSIONS",
            ),
            body_field(
                "promoted_object",
                type=dict,
                help='What to optimize towards: {"pixel_id": ..., "custom_event_type": "PURCHASE"} or {"page_id": ...}.',
            ),
            body_field(
                "targeting",
                type=dict,
                required=True,
                help="Targeting spec: geo_locations.countries, age_min/age_max, interests, genders ([1] men, [2] women).",
            ),
            body_field("start_time", help="ISO-8601 start, e.g. 2026-09-01T00:00:00-0700."),
            body_field("end_time", help="ISO-8601 end. Meta requires it with a lifetime budget."),
            body_field("status", help="Ignored — ad sets are always created paused."),
        ),
        body_strict=False,
    ),
    Cmd(
        "update-adset",
        "PATCH",
        "/agent/ads/facebook/adsets/{adset_id}",
        summary="Update an ad set.",
        body_freeform=True,
    ),
    Cmd(
        "duplicate-adset",
        "POST",
        "/agent/ads/facebook/adsets/{adset_id}/duplicate",
        summary="Duplicate an ad set.",
        body=(
            body_field("name", help="Override the copy's name (optional)."),
            body_field("campaign_id", help="Target campaign for the copy. Omit to duplicate within the same campaign."),
            body_field(
                "daily_budget",
                type=float,
                help="Override daily budget for the copy, in the account currency (50 = $50).",
            ),
        ),
        body_strict=False,
    ),
    # Ads
    Cmd(
        "create-ad",
        "POST",
        "/agent/ads/facebook/ads",
        summary="Create an ad.",
        body=(
            body_field("ad_set_id", required=True, help="Parent ad set id."),
            body_field("name", required=True, help="Ad name."),
            body_field(
                "creative",
                type=dict,
                required=True,
                help=(
                    "The words and picture: {title, body, description, link_url, image_hash, "
                    'call_to_action} — a plain button name like "SHOP_NOW" is fine. Assembled into '
                    "the object_story_spec Meta requires; pass one yourself to control the whole "
                    "shape. page_id names the Page the ad runs from (list-pages); omit it and the "
                    "ad account's own Page is used. image_hash comes from upload-image."
                ),
            ),
            body_field("status", help="Ignored — ads are always created paused."),
        ),
        body_strict=False,
    ),
    Cmd(
        "update-ad",
        "PATCH",
        "/agent/ads/facebook/ads/{ad_id}",
        summary="Update an ad.",
        body_freeform=True,
    ),
    # Creatives, audiences, images, targeting
    Cmd(
        "list-pages",
        "GET",
        "/agent/ads/facebook/pages",
        summary="List the Meta Pages this ad account can advertise from (an ad runs as a Page).",
    ),
    # Posts on the owner's Facebook Page — organic, not ads. Every change waits for the owner's
    # approval (or their Autopilot): the answer is `pending_approval` or `approved_queued`.
    Cmd(
        "list-page-posts",
        "GET",
        "/agent/ads/facebook/page-posts",
        summary="List the latest posts on the owner's Facebook Page, newest first (ids for edit/delete).",
        flags=(
            flag("page_id", help="The Page, by Meta's id. Omit it when the connection reaches one Page."),
            flag("limit", type=int, minimum=1, maximum=50, help="How many posts (default 10)."),
        ),
    ),
    Cmd(
        "create-page-post",
        "POST",
        "/agent/ads/facebook/page-posts",
        summary=(
            "Ask the owner to publish a post on their Facebook Page: text, a link and/or one photo. "
            "Nothing is posted until they approve."
        ),
        body=(
            body_field("text", help="The post's text, exactly as it should read (up to 63,206 characters)."),
            body_field(
                "link",
                help=(
                    "A web address to share (https://...). Without a photo Facebook shows its preview; "
                    "with a photo it is added at the end of the text."
                ),
            ),
            body_field(
                "file_id",
                help=(
                    "One photo: the file_id from `files upload` or `files from-url`. "
                    "JPEG, PNG, GIF, BMP or TIFF, up to 10 MB."
                ),
            ),
            body_field(
                "page_id",
                help="The Page, by Meta's id. Omit it with one Page; with several the refusal lists them.",
            ),
            body_field("summary", help="One line for the owner on why this post, shown on the approval."),
        ),
    ),
    Cmd(
        "edit-page-post",
        "PATCH",
        "/agent/ads/facebook/page-posts/{post_id}",
        summary="Ask the owner to replace the text of a post on their Facebook Page (photo and link stay).",
        body=(
            body_field("text", required=True, help="The post's new text, in full."),
            body_field("summary", help="One line for the owner on why the change."),
        ),
    ),
    Cmd(
        "delete-page-post",
        "DELETE",
        "/agent/ads/facebook/page-posts/{post_id}",
        summary="Ask the owner to delete a post from their Facebook Page. A deleted post cannot come back.",
    ),
    Cmd("list-creatives", "GET", "/agent/ads/facebook/adcreatives", summary="List ad creatives."),
    Cmd("list-audiences", "GET", "/agent/ads/facebook/audiences", summary="List custom audiences."),
    Cmd(
        "create-lookalike-audience",
        "POST",
        "/agent/ads/facebook/audiences/lookalike",
        summary="Create a lookalike audience.",
        body=(
            body_field("name", required=True, help="Name for the new lookalike audience."),
            body_field("source_audience_id", required=True, help="Seed custom/pixel audience id to model from."),
            body_field("country", required=True, help="ISO-3166 alpha-2 country code where to build it (e.g. 'US')."),
            body_field(
                "ratio",
                type=float,
                required=True,
                help="Similarity ratio in (0.0, 0.2]. Lower = more similar but smaller (e.g. 0.01 = top 1%).",
            ),
        ),
    ),
    Cmd(
        "upload-image",
        "POST",
        "/agent/ads/facebook/images",
        summary="Upload an image file to the ad account; returns the image_hash a creative needs.",
        # The picture itself, not a description of it. Declared as an upload rather than a JSON
        # body: sending the file as JSON is what a `-b` body invited, and every real image died on
        # its first byte before the request was ever made.
        upload_file=True,
        flags=(flag("filename", help="Name to store it under (default: the local file's name)."),),
    ),
    Cmd(
        "search-interests",
        "GET",
        "/agent/ads/facebook/targeting/interests",
        summary="Search targeting interests.",
        flags=(flag("q", required=True, help="Search text."),),
    ),
    Cmd(
        "search-locations",
        "GET",
        "/agent/ads/facebook/targeting/locations",
        summary="Search targeting locations.",
        flags=(flag("q", required=True, help="Search text."),),
    ),
    # Reporting (mirror of google-ads)
    Cmd(
        "metrics",
        "GET",
        "/agent/ads/facebook/metrics",
        summary="Get performance metrics.",
        flags=(
            flag("level", help="campaign | adset | ad."),
            flag("ids", help="Comma-separated resource ids."),
            flag("date_from", help="YYYY-MM-DD."),
            flag("date_to", help="YYYY-MM-DD."),
            flag("breakdown", help="Breakdown dimension."),
        ),
    ),
    Cmd(
        "action-log",
        "GET",
        "/agent/ads/facebook/action-log",
        summary="Get the recent Meta Ads action log (audit trail).",
        flags=(
            flag("entity_id", help="Filter to one entity."),
            flag("days", type=int, help="Lookback window in days."),
        ),
    ),
)

app = build_group(
    NAME, "Meta (Facebook) Ads: campaigns, ad sets, ads, audiences, metrics — and posts on the owner's Page.", SPECS
)


def register(parent: typer.Typer) -> None:
    parent.add_typer(app, name=NAME)
