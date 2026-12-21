from __future__ import annotations

import json

import httpx
import pytest
import respx
from typer.testing import CliRunner

from sellerclaw_cli.cli import app

pytestmark = pytest.mark.unit

runner = CliRunner()


@pytest.fixture
def env_pointing_at_fake_api(
    monkeypatch: pytest.MonkeyPatch,
    fake_api_url: str,
    fake_token: str,
) -> None:
    monkeypatch.setenv("SELLERCLAW_API_URL", fake_api_url)
    monkeypatch.setenv("SELLERCLAW_TOKEN", fake_token)


@pytest.mark.parametrize(
    ("command", "body"),
    [
        pytest.param("instagram-profile", {"handle": "rival"}, id="instagram-profile"),
        pytest.param("instagram-posts", {"handle": "rival", "next_max_id": "c1"}, id="instagram-posts"),
        pytest.param("instagram-reels", {"user_id": "42"}, id="instagram-reels"),
        pytest.param(
            "instagram-post-comments",
            {"url": "https://instagram.com/p/abc"},
            id="instagram-post-comments",
        ),
        pytest.param("tiktok-profile", {"handle": "rival"}, id="tiktok-profile"),
        pytest.param(
            "tiktok-profile-videos",
            {"handle": "rival", "sort_by": "popular"},
            id="tiktok-profile-videos",
        ),
        pytest.param(
            "tiktok-video-comments",
            {"url": "https://tiktok.com/@rival/video/1"},
            id="tiktok-video-comments",
        ),
        pytest.param("tiktok-audience-demographics", {"handle": "rival"}, id="tiktok-demographics"),
        pytest.param("tiktok-followers", {"handle": "rival"}, id="tiktok-followers"),
        pytest.param("tiktok-following", {"handle": "rival"}, id="tiktok-following"),
        pytest.param("youtube-channel", {"handle": "RivalTV"}, id="youtube-channel"),
        pytest.param(
            "youtube-channel-videos",
            {"channel_id": "UC123", "sort": "latest"},
            id="youtube-channel-videos",
        ),
        pytest.param(
            "youtube-video-comments",
            {"url": "https://youtu.be/abc", "order": "top"},
            id="youtube-video-comments",
        ),
        pytest.param("facebook-profile", {"url": "https://facebook.com/rival"}, id="facebook-profile"),
        pytest.param("facebook-profile-posts", {"page_id": "777"}, id="facebook-profile-posts"),
        pytest.param("twitter-profile", {"handle": "rival"}, id="twitter-profile"),
        pytest.param("twitter-user-tweets", {"handle": "rival"}, id="twitter-user-tweets"),
        pytest.param("threads-profile", {"handle": "rival"}, id="threads-profile"),
        pytest.param("threads-posts", {"handle": "rival"}, id="threads-posts"),
        pytest.param("pinterest-user-boards", {"handle": "rival"}, id="pinterest-user-boards"),
        pytest.param("linkedin-profile", {"url": "https://linkedin.com/in/rival"}, id="linkedin-profile"),
        pytest.param("linkedin-company", {"url": "https://linkedin.com/company/rival"}, id="linkedin-company"),
    ],
)
@respx.mock
def test_social_profile_commands_post_body_to_their_endpoint(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
    command: str,
    body: dict[str, object],
) -> None:
    route = respx.post(f"{fake_api_url}/agent/research/social/{command}").mock(
        return_value=httpx.Response(200, json={"provider": "sociavault", "response": {}})
    )

    result = runner.invoke(app, ["research-social", command, "-b", json.dumps(body)])

    assert result.exit_code == 0, result.stderr
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content) == body


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(
            {"platform": "tiktok", "query": "dog toy", "region": "US", "period": 30, "limit": 20},
            id="tiktok",
        ),
        pytest.param(
            {
                "platform": "facebook",
                "query": "dog toy",
                "country": "US",
                "status": "all",
                "order_by": "impression",
                "media_type": "video",
                "start_date": "2026-11-01",
                "end_date": "2026-11-30",
                "cursor": "page-2",
                "full": True,
            },
            id="facebook",
        ),
    ],
)
@respx.mock
def test_ad_library_search_accepts_each_platform_with_its_filters(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
    body: dict[str, object],
) -> None:
    route = respx.post(f"{fake_api_url}/agent/research/social/ad-library-search").mock(
        return_value=httpx.Response(200, json={"provider": "sociavault", "response": {}})
    )

    result = runner.invoke(app, ["research-social", "ad-library-search", "-b", json.dumps(body)])

    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content) == body


@respx.mock
def test_ad_library_company_ads_rejects_tiktok_locally(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.post(f"{fake_api_url}/agent/research/social/ad-library-company-ads").mock(
        return_value=httpx.Response(200, json={})
    )
    body = {"platform": "tiktok", "company_name": "Acme"}

    result = runner.invoke(app, ["research-social", "ad-library-company-ads", "-b", json.dumps(body)])

    assert result.exit_code != 0
    assert route.call_count == 0, "TikTok has no ads-by-company view — the call must not leave the CLI"


@pytest.mark.parametrize(
    "body",
    [
        pytest.param({"ad_archive_id": "1468269235395688", "transcript": True}, id="by-id-with-what-it-says"),
        pytest.param(
            {"platform": "facebook", "url": "https://www.facebook.com/ads/library/?id=1468269235395688", "full": True},
            id="by-link-whole-record",
        ),
    ],
)
@respx.mock
def test_ad_library_ad_opens_one_ad(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
    body: dict[str, object],
) -> None:
    route = respx.post(f"{fake_api_url}/agent/research/social/ad-library-ad").mock(
        return_value=httpx.Response(200, json={"provider": "sociavault", "response": {}})
    )

    result = runner.invoke(app, ["research-social", "ad-library-ad", "-b", json.dumps(body)])

    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content) == body


@respx.mock
def test_ad_library_ad_refuses_another_library_locally(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.post(f"{fake_api_url}/agent/research/social/ad-library-ad").mock(
        return_value=httpx.Response(200, json={})
    )

    result = runner.invoke(
        app, ["research-social", "ad-library-ad", "-b", json.dumps({"platform": "tiktok", "ad_archive_id": "1"})]
    )

    assert result.exit_code != 0
    assert route.call_count == 0


@respx.mock
def test_missing_required_field_never_reaches_the_api(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.post(f"{fake_api_url}/agent/research/social/tiktok-profile").mock(
        return_value=httpx.Response(200, json={})
    )

    result = runner.invoke(app, ["research-social", "tiktok-profile", "-b", json.dumps({"user_id": "42"})])

    assert result.exit_code != 0
    assert route.call_count == 0


@respx.mock
def test_ebay_search_sends_sellers_and_sort(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.post(f"{fake_api_url}/agent/research/catalog/ebay/search").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    body = {"sellers": ["rival_store", "other_store"], "sort": "price", "limit": 50}

    result = runner.invoke(app, ["research-catalog", "ebay-search", "-b", json.dumps(body)])

    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content) == body


@respx.mock
def test_ebay_search_rejects_an_unsupported_sort(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.post(f"{fake_api_url}/agent/research/catalog/ebay/search").mock(
        return_value=httpx.Response(200, json={"items": []})
    )

    result = runner.invoke(
        app,
        ["research-catalog", "ebay-search", "-b", json.dumps({"query": "x", "sort": "bestSelling"})],
    )

    assert result.exit_code != 0
    assert route.call_count == 0


@respx.mock
def test_serp_competitors_sends_keywords_and_refuses_a_domain_locally(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    """The API finds the domains ranking for a set of keywords; it has no "competitors of a domain"
    mode. The command kept asking for ``domain`` after the API moved on, so every call failed."""
    route = respx.post(f"{fake_api_url}/agent/research/seo/serp-competitors").mock(
        return_value=httpx.Response(200, json={"competitors": []})
    )
    body = {"keywords": ["cat water fountain", "wireless cat fountain"], "limit": 10}

    sent = runner.invoke(app, ["research-seo", "serp-competitors", "-b", json.dumps(body)])
    refused = runner.invoke(app, ["research-seo", "serp-competitors", "-b", json.dumps({"domain": "rival.com"})])

    assert sent.exit_code == 0, sent.stderr
    assert json.loads(route.calls.last.request.content) == body
    assert refused.exit_code != 0
    assert route.call_count == 1


@respx.mock
@pytest.mark.parametrize(
    ("command", "path", "body"),
    [
        pytest.param(
            "listing-search",
            "search",
            {"marketplace": "shopify", "query": "insulated water bottle", "country": "GB", "cursor": "abc"},
            id="search-every-shopify-store",
        ),
        pytest.param(
            "listing-search",
            "search",
            {"marketplace": "shopify", "store": "www.rival-store.com", "limit": 50},
            id="browse-one-store-without-a-query",
        ),
        pytest.param(
            "listing-get",
            "get",
            {"marketplace": "shopify", "listing_id": "gid://shopify/Product/1", "store": "www.rival-store.com"},
            id="get-inside-a-store",
        ),
        pytest.param(
            "listing-prices",
            "prices",
            {"marketplace": "shopify", "listing_ids": [f"gid://shopify/p/{n}" for n in range(50)], "currency": "CAD"},
            id="fifty-prices",
        ),
    ],
)
def test_listing_commands_send_shopify_requests_as_given(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
    command: str,
    path: str,
    body: dict[str, object],
) -> None:
    route = respx.post(f"{fake_api_url}/agent/research/catalog/listings/{path}").mock(
        return_value=httpx.Response(200, json={})
    )

    result = runner.invoke(app, ["research-catalog", command, "-b", json.dumps(body)])

    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content) == body


@respx.mock
def test_listing_search_refuses_a_storefront_it_cannot_search(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.post(f"{fake_api_url}/agent/research/catalog/listings/search").mock(
        return_value=httpx.Response(200, json={})
    )

    result = runner.invoke(
        app,
        ["research-catalog", "listing-search", "-b", json.dumps({"marketplace": "etsy", "query": "mug"})],
    )

    assert result.exit_code != 0
    assert route.call_count == 0
