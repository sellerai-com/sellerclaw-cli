"""Market research: other sellers' listings, keywords and trends, social media and the web."""

from __future__ import annotations

from typing import Any

from sellerclaw_cli._errors import UserInputError
from sellerclaw_cli.chatgpt._action import Param, action, execute, fit, runs, split

_LOCATION = Param("location_name", "string", "Country, e.g. Australia. Defaults to the owner's own market.")
_LANGUAGE = Param("language_name", "string", "Language, e.g. English.")
_NETWORK = Param(
    "network", "string", "The social network.", required=True,
    choices=("instagram", "tiktok", "youtube", "x", "threads", "facebook", "linkedin"),
)
_HANDLE = Param("handle", "string", "The account's handle, without @.")
_URL = Param("url", "string", "The profile's or page's URL (Facebook, a LinkedIn company page, YouTube).")


def _search_marketplace(values: dict[str, Any], params: tuple[Param, ...]) -> Any:
    _, _, body = split(values, params)
    if values["marketplace"] == "ebay":
        body.pop("marketplace", None)
        command = "ebay-search"
    else:
        command = "listing-search"
    _, kept = fit("research-catalog", command, {}, body)
    return execute("research-catalog", command, None, None, kept)


def _google_trends(values: dict[str, Any]) -> Any:
    keywords = [str(k) for k in values["keywords"]][:5]
    flags = {k: values[k] for k in ("timeframe", "geo", "category") if values.get(k)}
    over_time = execute("research-trends", "interest-over-time", None, {**flags, "keywords": ",".join(keywords)})
    related = {kw: execute("research-trends", "related-queries", None, {**flags, "keyword": kw}) for kw in keywords}
    return {"interest_over_time": over_time, "related_queries": related}


def _who(values: dict[str, Any], *, by_url: bool) -> dict[str, Any]:
    if by_url:
        if not values.get("url"):
            raise UserInputError(f"{values['network']} is looked up by url: pass url.")
        return {"url": values["url"]}
    if not values.get("handle"):
        raise UserInputError("pass handle.")
    return {"handle": str(values["handle"]).lstrip("@")}


def _social_profile(values: dict[str, Any]) -> Any:
    network = values["network"]
    if network == "youtube":
        body = {"url": values["url"]} if values.get("url") else _who(values, by_url=False)
        return execute("research-social", "youtube-channel", None, None, body)
    if network in ("facebook", "linkedin"):
        body = _who(values, by_url=True)
        if network == "facebook":
            return execute("research-social", "facebook-profile", None, None, body)
        # A LinkedIn profile that is not a company page is a private person's career; research here
        # is about brands, so it is never read.
        if "/company/" not in body["url"]:
            raise UserInputError("LinkedIn here reads company pages only: pass a linkedin.com/company/ URL.")
        return execute("research-social", "linkedin-company", None, None, body)
    commands = {
        "instagram": "instagram-profile",
        "tiktok": "tiktok-profile",
        "x": "twitter-profile",
        "threads": "threads-profile",
    }
    return execute("research-social", commands[network], None, None, _who(values, by_url=False))


#: Network -> (command, the field its next page is asked for by).
_POSTS = {
    "instagram": ("instagram-posts", "next_max_id"),
    "tiktok": ("tiktok-profile-videos", "max_cursor"),
    "youtube": ("youtube-channel-videos", "continuation_token"),
    "x": ("twitter-user-tweets", None),
    "threads": ("threads-posts", None),
    "facebook": ("facebook-profile-posts", "cursor"),
}


def _social_posts(values: dict[str, Any]) -> Any:
    network = values["network"]
    if network not in _POSTS:
        raise UserInputError(f"posts are not available for {network}; try get_social_profile.")
    command, cursor_field = _POSTS[network]
    body = _who(values, by_url=network == "facebook")
    if cursor_field and values.get("cursor"):
        body[cursor_field] = values["cursor"]
    body["trim"] = True
    _, kept = fit("research-social", command, {}, body)
    return execute("research-social", command, None, None, kept)


def _search_social(values: dict[str, Any]) -> Any:
    commands = {"tiktok": "tiktok-search", "reddit": "reddit-search", "tiktok_shop": "tiktok-shop-search"}
    command = commands[values["source"]]
    body = {k: values[k] for k in ("query", "region", "sort") if values.get(k)}
    if values["source"] == "tiktok" and "sort" in body:
        body["sort_by"] = body.pop("sort")
    body["trim"] = True
    _, kept = fit("research-social", command, {}, body)
    return execute("research-social", command, None, None, kept)


ACTIONS = (
    action(
        "search_marketplace",
        "Search a marketplace",
        "Search other sellers' listings on a marketplace by keywords, with prices and sellers: "
        "eBay (also by barcode or seller), Amazon, Shopify stores, Etsy and other storefronts. Uses "
        "credits.",
        (
            Param(
                "marketplace",
                "string",
                "ebay, amazon, shopify, etsy, walmart, bestbuy, newegg, target…",
                required=True,
            ),
            Param("query", "string", "What to search for."),
            Param("limit", "integer", "Most results."),
            Param("gtin", "string", "eBay: barcode."),
            Param("sellers", "array", "eBay: seller usernames.", items="string"),
            Param("condition_new_only", "boolean", "eBay: only new items."),
            Param("marketplace_id", "string", "eBay site, e.g. EBAY_AU. Defaults to the owner's own market's site."),
            Param("sort", "string", "eBay: result order."),
            Param("page", "integer", "Result page, where the storefront pages."),
            Param("store", "string", "Shopify: one store's domain."),
            Param("country", "string", "Shopify: the buyer's country."),
            Param("currency", "string", "Shopify: the price currency."),
            Param("cursor", "string", "Shopify: next_cursor of the previous page."),
        ),
        _search_marketplace,
        read_only=True,
        open_world=True,
    ),
    action(
        "get_marketplace_listing",
        "Get a marketplace listing",
        "One marketplace listing by URL, or by marketplace and id: price, stock, seller, specs and "
        "variants. Uses credits.",
        (
            Param("url", "string", "The listing's page URL."),
            Param("marketplace", "string", "With listing_id: the marketplace."),
            Param("listing_id", "string", "The marketplace's own id (ASIN, eBay item number…)."),
            Param("include_variants", "boolean", "Also read sizes, colours and their prices."),
            Param("currency", "string", "Display currency where supported."),
        ),
        runs("research-catalog", "listing-get"),
        read_only=True,
        open_world=True,
    ),
    action(
        "get_marketplace_prices",
        "Get marketplace prices",
        "Current prices of up to 5 listings on one marketplace (50 on Shopify). Uses credits.",
        (
            Param("marketplace", "string", "The marketplace the listings are on.", required=True),
            Param("listing_ids", "array", "The listings' ids or URLs.", required=True, items="string"),
            Param("currency", "string", "Shopify: the price currency."),
        ),
        runs("research-catalog", "listing-prices"),
        read_only=True,
        open_world=True,
    ),
    action(
        "keyword_ideas",
        "Get keyword ideas",
        "Keyword ideas for a seed keyword, with monthly search volume and competition. Uses credits.",
        (Param("keyword", "string", "The seed keyword.", required=True), _LOCATION, _LANGUAGE,
         Param("limit", "integer", "Most ideas (1-200).")),
        runs("research-seo", "keyword-ideas"),
        read_only=True,
        open_world=True,
    ),
    action(
        "keyword_volume",
        "Get keyword volume",
        "Monthly search volume of given keywords. Uses credits.",
        (Param("keywords", "array", "The keywords.", required=True, items="string"), _LOCATION, _LANGUAGE),
        runs("research-seo", "keyword-volume"),
        read_only=True,
        open_world=True,
    ),
    action(
        "serp_competitors",
        "Get search competitors",
        "The sites that rank in Google for given keywords, and how often each appears. Uses credits.",
        (Param("keywords", "array", "The keywords.", required=True, items="string"), _LOCATION, _LANGUAGE,
         Param("limit", "integer", "Most sites (1-100).")),
        runs("research-seo", "serp-competitors"),
        read_only=True,
        open_world=True,
    ),
    action(
        "google_trends",
        "Get Google Trends",
        "Google Trends for up to 5 keywords: interest over time compared, and each one's related "
        "rising searches.",
        (
            Param("keywords", "array", "The keywords (1-5).", required=True, items="string"),
            Param("timeframe", "string", "e.g. today 12-m (default), today 3-m."),
            Param("geo", "string", "Country code, e.g. US; omit for worldwide."),
            Param("category", "string", "Trends category id."),
        ),
        _google_trends,
        read_only=True,
        open_world=True,
    ),
    action(
        "get_social_profile",
        "Get a social profile",
        "A public profile on Instagram, TikTok, YouTube, X, Threads, Facebook or a LinkedIn company "
        "page: followers, bio, links and activity. Uses credits.",
        (_NETWORK, _HANDLE, _URL),
        _social_profile,
        read_only=True,
        open_world=True,
    ),
    action(
        "get_social_posts",
        "Get social posts",
        "Recent public posts or videos of an Instagram, TikTok, YouTube, X, Threads or Facebook "
        "account, with engagement. Uses credits.",
        (_NETWORK, _HANDLE, _URL, Param("cursor", "string", "The next page's cursor from the previous answer.")),
        _social_posts,
        read_only=True,
        open_world=True,
    ),
    action(
        "search_social",
        "Search social media",
        "Search TikTok videos, Reddit posts or TikTok Shop products by keywords. Uses credits.",
        (
            Param("source", "string", "Where to search.", required=True, choices=("tiktok", "reddit", "tiktok_shop")),
            Param("query", "string", "What to search for.", required=True),
            Param("region", "string", "TikTok: country code."),
            Param("sort", "string", "Result order, e.g. Reddit relevance, hot, top, new."),
        ),
        _search_social,
        read_only=True,
        open_world=True,
    ),
    action(
        "search_ad_library",
        "Search an ad library",
        "Ads in the Meta, TikTok or LinkedIn ad library for a brand, product or keyword, or the "
        "advertisers Google knows by that name. A Meta ad comes as a short entry — who runs it, for how "
        "many days, its opening line, one picture; open_ad_library_ad shows one in full. Uses credits.",
        (
            Param(
                "platform",
                "string",
                "Which ad library.",
                required=True,
                choices=("facebook", "google", "tiktok", "linkedin"),
            ),
            Param("query", "string", "Brand, product or keyword.", required=True),
            Param("country", "string", "Facebook: two-letter country code; all countries if omitted."),
            Param(
                "status",
                "string",
                "Facebook: active (default), inactive or all.",
                choices=("active", "inactive", "all"),
            ),
            Param(
                "media_type",
                "string",
                "Facebook: meme is an image with text, image_and_meme is any image.",
                choices=("all", "image", "video", "meme", "image_and_meme", "none"),
            ),
            Param("order_by", "string", "Facebook: impression (default) or most_recent. TikTok: ctr, like and others."),
            Param("start_date", "string", "Facebook, LinkedIn: shown from this day, YYYY-MM-DD."),
            Param("end_date", "string", "Facebook, LinkedIn: shown up to this day, YYYY-MM-DD."),
            Param("region", "string", "TikTok: country code."),
            Param("limit", "integer", "TikTok: results per page."),
            Param("cursor", "string", "The next page's cursor from the previous answer."),
        ),
        runs("research-social", "ad-library-search"),
        read_only=True,
        open_world=True,
    ),
    action(
        "open_ad_library_ad",
        "Open one ad from Meta's ad library",
        "One Facebook / Instagram ad in full: its whole text and the other texts it tests, every picture, "
        "video and variant, and its landing pages — what an ad modelled on it is built from. Free for an "
        "ad from a recent search_ad_library answer; otherwise uses credits.",
        (
            Param("ad_archive_id", "string", "The ad's ad_archive_id from search_ad_library."),
            Param("url", "string", "Or its Ad Library link, e.g. https://www.facebook.com/ads/library/?id=123."),
            Param("transcript", "boolean", "true adds what is said in a video ad."),
        ),
        runs("research-social", "ad-library-ad"),
        read_only=True,
        open_world=True,
    ),
    action(
        "scrape_web_page",
        "Read a web page",
        "The content of one public web page, as text or HTML. Uses credits.",
        # No screenshot here: the command files the picture in the owner's library, and a tool that
        # leaves something behind is not read-only — yet a read-only one runs without asking.
        (
            Param("url", "string", "The page's URL.", required=True, to="flag"),
            Param("format", "string", "markdown (text, default) or html.", to="flag", choices=("markdown", "html")),
            Param("max_chars", "integer", "Cut the content to this length.", to="flag"),
        ),
        runs("web", "scrape"),
        read_only=True,
        open_world=True,
    ),
)
