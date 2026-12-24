"""The interactive screens: how they are wired, where their HTML comes from, what they call.

Three things here are worth a test each and would fail silently otherwise:

* **Visibility.** ``sellerclaw_approval_decide`` exists so the *owner* can answer, on a card they
  are looking at. If it were ever offered to the model, the model could approve on their behalf.
* **The document.** It is fetched from the web app at read time, so every way that can go wrong —
  unreachable, 404, a proxy's own page, a build made for another origin — has to come back as a
  refusal naming the fix, and not as a blank card.
* **What each tool asks the Agent API.** A screen redraws itself from these answers; a dropped
  filter or a missing second call is a board that quietly shows the wrong thing.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from decimal import Decimal
from typing import Any

import httpx
import pytest
import respx
from mcp.server.mcpserver.exceptions import ResourceError, ToolError

from sellerclaw_cli import mcp_apps
from sellerclaw_cli.cli import app  # noqa: F401 — importing registers every group into REGISTRY
from sellerclaw_cli.mcp_server import build_http_server, build_server

pytestmark = pytest.mark.unit

APPS_BASE = "https://app.test.sellerclaw.ai"
REQUEST_ID = "44444444-4444-4444-8444-444444444444"
ORDER_ID = "22222222-2222-4222-8222-222222222222"
STORE_ID = "11111111-1111-4111-8111-111111111111"


def _document(screen: str, *, base: str = APPS_BASE) -> str:
    """What the web app's build actually emits, down to the absolute entry URL."""
    return (
        "<!doctype html><html><head>"
        f'<script type="module" crossorigin src="{base}/mcp-apps/{screen}.js"></script>'
        f'<link rel="stylesheet" href="{base}/mcp-apps/bridge.css">'
        "</head><body><div id='screen'></div></body></html>"
    )


@pytest.fixture(autouse=True)
def apps_base(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv(mcp_apps.APPS_BASE_ENV, APPS_BASE)
    # The cache is module state and outlives a test; a stale entry would make the next one pass
    # without ever reaching its mocked origin.
    mcp_apps._forget_documents()
    return APPS_BASE


@pytest.fixture
def env_pointing_at_fake_api(
    monkeypatch: pytest.MonkeyPatch,
    fake_api_url: str,
    fake_token: str,
) -> None:
    monkeypatch.setenv("SELLERCLAW_API_URL", fake_api_url)
    monkeypatch.setenv("SELLERCLAW_TOKEN", fake_token)


def _call(name: str, arguments: dict[str, Any]) -> Any:
    return asyncio.run(build_server().call_tool(name, arguments))


# --------------------------------------------------------------------------- wiring


@pytest.mark.parametrize(
    "builder",
    [
        pytest.param(build_server, id="stdio"),
        pytest.param(
            lambda: build_http_server(
                issuer_url="https://issuer.test", resource_url=None, api_url="https://api.test"
            ),
            id="hosted-http",
        ),
    ],
)
def test_both_ways_of_building_the_server_carry_the_screens(builder: Any) -> None:
    """Two constructors, one surface.

    An extension can only be passed when the server is built, so there is no shared step to add it
    to afterwards — the two call sites have to agree, and nothing but this would notice if the
    hosted one drifted into serving a surface with no cards in it.
    """
    server = builder()

    assert "io.modelcontextprotocol/ui" in server._lowlevel_server.extensions
    listed = {str(resource.uri) for resource in asyncio.run(server.list_resources())}
    assert listed == {
        "ui://sellerclaw/attention.html",
        "ui://sellerclaw/store-summary.html",
        "ui://sellerclaw/orders.html",
        "ui://sellerclaw/listings.html",
        "ui://sellerclaw/products.html",
        "ui://sellerclaw/ads.html",
        "ui://sellerclaw/connections.html",
        "ui://sellerclaw/billing.html",
        "ui://sellerclaw/approval.html",
        "ui://sellerclaw/media.html",
        "ui://sellerclaw/media-studio.html",
    }
    assert {tool.name for tool in asyncio.run(server.list_tools())} >= set(mcp_apps.tool_names())


def test_the_model_cannot_answer_an_approval_for_the_owner() -> None:
    """The safety claim of this whole feature, written down.

    Approving is the owner's act. The card is how they do it, and the tool behind the card is
    declared callable by the app alone — a model that never sees it cannot decide to spend their
    money. The cloud checks the caller's standing too, because visibility is a convention of
    whoever hosts the card rather than a boundary we own; this test guards the half that is ours.
    """
    by_name = {tool.name: tool for tool in asyncio.run(build_server().list_tools())}

    visibility = {
        name: (by_name[name].meta or {})["ui"]["visibility"] for name in mcp_apps.tool_names()
    }
    assert visibility == {
        "sellerclaw_attention": ["model", "app"],
        "sellerclaw_store_summary": ["model", "app"],
        "sellerclaw_orders": ["model", "app"],
        "sellerclaw_listings": ["model", "app"],
        "sellerclaw_products": ["model", "app"],
        "sellerclaw_ads": ["model", "app"],
        "sellerclaw_connections": ["model", "app"],
        "sellerclaw_billing": ["model", "app"],
        "sellerclaw_approval": ["model", "app"],
        "sellerclaw_approval_decide": ["app"],
        "sellerclaw_media": ["model", "app"],
        "sellerclaw_media_studio": ["model", "app"],
        "sellerclaw_media_set_default": ["app"],
        "sellerclaw_media_upload_image": ["app"],
        "sellerclaw_media_generate": ["app"],
    }


@pytest.mark.parametrize(
    ("button", "also_says"),
    [
        pytest.param("sellerclaw_approval_decide", "says yes in the conversation", id="approve-or-decline"),
        pytest.param("sellerclaw_media_set_default", None, id="make-default"),
        pytest.param("sellerclaw_media_upload_image", "`files upload-link`", id="upload"),
        pytest.param("sellerclaw_media_generate", None, id="generate"),
    ],
)
def test_a_button_tells_a_model_that_sees_it_anyway_not_to_press_it(button: str, also_says: str | None) -> None:
    """Visibility is the client's promise. Cursor broke it — its model sent a photo from the computer
    as base64 to the studio's Upload button (25.11.2026) — so each button also says so itself, and the
    upload says where a file from the computer goes instead."""
    description = {tool.name: tool for tool in asyncio.run(build_server().list_tools())}[button].description

    assert "never call it yourself" in description
    if also_says is not None:
        assert also_says in description


def test_the_cards_that_only_show_things_are_read_only() -> None:
    """Three tools a card calls change anything — the approval card's answer, the studio's "Make
    default" and its "Upload" — and each is its card's alone.

    Everything the new cards offer beyond reading is a request to Claude or a link to our website,
    so their tools must say they read — a client asking permission per write would otherwise put a
    confirmation in front of opening a list.
    """
    by_name = {tool.name: tool for tool in asyncio.run(build_server().list_tools())}

    writes = {
        name for name in mcp_apps.tool_names() if not by_name[name].annotations.read_only_hint
    }
    assert writes == {
        "sellerclaw_approval_decide",
        "sellerclaw_media_set_default",
        "sellerclaw_media_upload_image",
        "sellerclaw_media_generate",
    }


def test_only_the_approval_button_is_destructive() -> None:
    """An approval sets the approved change going — new prices, a payment, ad spend; the studio's
    presses only add the owner's own files or change a default they can change back.
    """
    by_name = {tool.name: tool for tool in asyncio.run(build_server().list_tools())}

    destructive = {name for name in mcp_apps.tool_names() if by_name[name].annotations.destructive_hint}

    assert destructive == {"sellerclaw_approval_decide"}


def test_every_screen_tool_points_at_a_resource_that_exists() -> None:
    """A tool advertising a ``ui://`` that 404s renders nothing and explains nothing.

    The SDK refuses to build such a server at all, so reaching this assertion is most of the proof;
    it is spelled out because the failure it prevents is invisible from the outside.
    """
    server = build_server()
    registered = {str(resource.uri) for resource in asyncio.run(server.list_resources())}

    for tool in asyncio.run(server.list_tools()):
        uri = ((tool.meta or {}).get("ui") or {}).get("resourceUri")
        if uri is not None:
            assert uri in registered, tool.name


def test_a_card_button_s_tool_opens_no_card_of_its_own() -> None:
    """A tool hidden from the model answers the card whose button called it.

    Bound to a screen anyway, ChatGPT listed the four of them in the plugin's settings as "private
    tools can't render their widgets" (09.10.2026). Every tool the model may call keeps its screen.
    """
    by_name = {tool.name: tool for tool in asyncio.run(build_server().list_tools())}
    ui = {name: (by_name[name].meta or {})["ui"] for name in mcp_apps.tool_names()}

    buttons = {name: meta for name, meta in ui.items() if "model" not in meta["visibility"]}
    assert buttons == {
        "sellerclaw_approval_decide": {"visibility": ["app"]},
        "sellerclaw_media_set_default": {"visibility": ["app"]},
        "sellerclaw_media_upload_image": {"visibility": ["app"]},
        "sellerclaw_media_generate": {"visibility": ["app"]},
    }
    assert {name for name, meta in ui.items() if "resourceUri" in meta} == set(ui) - set(buttons)


def test_the_resource_declares_our_origin_and_asks_for_no_network() -> None:
    """The CSP is the only thing standing between a sandboxed card and a blank frame.

    ``resourceDomains`` governs scripts and styles as well as images, which is why it names hosts
    one by one instead of allowing the web. ``connectDomains`` is empty because the screens make no
    requests of their own: everything arrives from the host and everything goes back as a tool call.
    """
    resources = {str(r.uri): r for r in asyncio.run(build_server().list_resources())}
    meta = resources["ui://sellerclaw/orders.html"].meta or {}

    csp = meta["ui"]["csp"]
    assert csp["connectDomains"] == []
    assert csp["resourceDomains"][0] == APPS_BASE
    # Generated pictures and clips are served by the API; without it the media card draws nothing.
    assert mcp_apps.DEFAULT_MEDIA_BASE in csp["resourceDomains"]
    assert "https://i.ebayimg.com" in csp["resourceDomains"]
    # A draft built from a CJ product still shows CJ's photos until it is published.
    assert "https://*.cjdropshipping.com" in csp["resourceDomains"]
    assert not any(domain in ("https://*", "*") for domain in csp["resourceDomains"])
    assert meta["ui"]["prefersBorder"] is False
    assert resources["ui://sellerclaw/orders.html"].mime_type == "text/html;profile=mcp-app"


def test_chatgpt_gets_the_same_policy_under_its_own_keys() -> None:
    """A published ChatGPT app may read the policy only from ``openai/widgetCSP``.

    Without it the card gets a default that blocks our scripts — and developer mode, which enforces
    nothing, never shows it. The domain goes only under ChatGPT's key: Claude refuses a ``ui.domain``
    that is not its own hash.
    """
    resources = {str(r.uri): r for r in asyncio.run(build_server().list_resources())}
    meta = resources["ui://sellerclaw/orders.html"].meta or {}

    assert meta["openai/widgetCSP"] == {
        "connect_domains": [],
        "resource_domains": meta["ui"]["csp"]["resourceDomains"],
    }
    assert meta["openai/widgetDomain"] == APPS_BASE
    assert "domain" not in meta["ui"]


# --------------------------------------------------------------------------- the document


@respx.mock
def test_the_screen_is_served_exactly_as_the_web_app_built_it() -> None:
    html = _document("store-summary")
    respx.get(f"{APPS_BASE}/mcp-apps/store-summary.html").mock(
        return_value=httpx.Response(200, text=html)
    )

    contents = asyncio.run(build_server().read_resource("ui://sellerclaw/store-summary.html"))

    assert len(contents) == 1
    assert contents[0].content == html
    assert contents[0].mime_type == "text/html;profile=mcp-app"
    # The CSP has to ride along on the read: hosts take it from here, not from the listing.
    meta = contents[0].meta or {}
    assert meta["ui"]["csp"]["resourceDomains"][0] == APPS_BASE
    assert meta["openai/widgetCSP"]["resource_domains"][0] == APPS_BASE
    assert meta["openai/widgetDomain"] == APPS_BASE


@respx.mock
def test_a_second_reader_inside_the_window_costs_no_second_fetch() -> None:
    """Every conversation that opens a card reads this resource; the document changes on deploys."""
    route = respx.get(f"{APPS_BASE}/mcp-apps/orders.html").mock(
        return_value=httpx.Response(200, text=_document("orders"))
    )
    server = build_server()

    asyncio.run(server.read_resource("ui://sellerclaw/orders.html"))
    asyncio.run(server.read_resource("ui://sellerclaw/orders.html"))

    assert route.call_count == 1


@respx.mock
def test_the_cache_lets_go_once_the_window_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    """A UI deploy has to heal itself; nobody restarts the MCP server for a CSS fix."""
    route = respx.get(f"{APPS_BASE}/mcp-apps/orders.html").mock(
        return_value=httpx.Response(200, text=_document("orders"))
    )
    server = build_server()
    asyncio.run(server.read_resource("ui://sellerclaw/orders.html"))

    # Relative to the real clock the first read stamped, not an absolute number: a fake epoch far
    # below it would look like the past and the entry would never expire.
    later = time.monotonic() + mcp_apps._DOCUMENT_TTL_SECONDS + 1.0
    monkeypatch.setattr(mcp_apps.time, "monotonic", lambda: later)
    asyncio.run(server.read_resource("ui://sellerclaw/orders.html"))

    assert route.call_count == 2


@pytest.mark.parametrize(
    ("mocked", "expected"),
    [
        pytest.param(
            httpx.Response(404),
            "answered 404",
            id="the-path-is-gone",
        ),
        pytest.param(
            httpx.Response(200, text="<html><body>Sign in to continue</body></html>"),
            "did not answer with the built store-summary screen",
            id="something-elses-page",
        ),
        pytest.param(
            httpx.Response(200, text=_document("store-summary", base="")),
            "built for a different origin",
            id="built-without-an-absolute-origin",
        ),
        pytest.param(
            httpx.Response(200, text=_document("store-summary", base="https://elsewhere.test")),
            "built for a different origin",
            id="built-for-another-deployment",
        ),
    ],
)
@respx.mock
def test_a_screen_that_cannot_be_served_refuses_and_names_the_fix(
    mocked: httpx.Response, expected: str
) -> None:
    """Never a stand-in document.

    A card rendering "sorry" occupies the conversation and tells nobody what broke, while a refusal
    leaves the tool's own text answer in place and puts the reason where someone will read it. The
    origin check is the one that earns its keep: a server pointed at one deployment while the
    documents were built for another produces an empty frame and no error anywhere.
    """
    respx.get(f"{APPS_BASE}/mcp-apps/store-summary.html").mock(return_value=mocked)

    with pytest.raises(ResourceError) as excinfo:
        asyncio.run(build_server().read_resource("ui://sellerclaw/store-summary.html"))

    message = str(excinfo.value)
    assert expected in message
    assert mcp_apps.APPS_BASE_ENV in message or "store-summary" in message


@respx.mock
def test_an_origin_that_was_briefly_down_is_not_written_off() -> None:
    """Caching a failure would turn thirty seconds of trouble into fifteen minutes of it."""
    route = respx.get(f"{APPS_BASE}/mcp-apps/approval.html")
    route.mock(side_effect=httpx.ConnectError("boom"))
    server = build_server()
    with pytest.raises(ResourceError):
        asyncio.run(server.read_resource("ui://sellerclaw/approval.html"))

    route.mock(return_value=httpx.Response(200, text=_document("approval")))
    contents = asyncio.run(server.read_resource("ui://sellerclaw/approval.html"))

    assert contents[0].content == _document("approval")


@pytest.mark.parametrize(
    "configured",
    [
        pytest.param("https://app.test.sellerclaw.ai", id="bare"),
        pytest.param("https://app.test.sellerclaw.ai/", id="trailing-slash"),
    ],
)
def test_the_origin_reads_the_same_with_or_without_a_trailing_slash(
    monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    """One character in a deploy config must not become a doubled slash in every screen URL."""
    monkeypatch.setenv(mcp_apps.APPS_BASE_ENV, configured)

    assert mcp_apps.apps_base() == APPS_BASE
    assert mcp_apps.document_url("orders") == f"{APPS_BASE}/mcp-apps/orders.html"


def test_an_unconfigured_server_still_points_at_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``pip install 'sellerclaw-cli[mcp]'`` has no deploy config behind it, and should still draw."""
    monkeypatch.delenv(mcp_apps.APPS_BASE_ENV, raising=False)

    assert mcp_apps.apps_base() == "https://app.sellerclaw.ai"


# --------------------------------------------------------------------------- what the tools call


@respx.mock
def test_the_store_summary_asks_for_the_figures_and_the_chart_behind_them(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """One card, two reads — plus the store's own name, which is what titles it."""
    metrics = respx.get(f"{fake_api_url}/agent/analytics/stores/{STORE_ID}/metrics").mock(
        return_value=httpx.Response(200, json={"currency": "USD", "revenue": "1200.00"})
    )
    respx.get(f"{fake_api_url}/agent/analytics/stores/{STORE_ID}/timeseries").mock(
        return_value=httpx.Response(200, json={"points": []})
    )
    respx.get(f"{fake_api_url}/agent/sales-channels/{STORE_ID}").mock(
        return_value=httpx.Response(200, json={"display_name": "Pawpilot Supply"})
    )

    result = _call("sellerclaw_store_summary", {"store": STORE_ID, "period": "last_90d"})

    payload = result.structured_content
    assert set(payload) == {"metrics", "timeseries", "store_name"}
    assert payload["store_name"] == "Pawpilot Supply"
    asked = dict(metrics.calls[0].request.url.params)
    assert asked["period"] == "last_90d"
    # Without the fees the card would have to show gross profit where it says net, or nothing.
    assert asked["with_fees"] == "true"


@respx.mock
def test_a_summary_over_several_stores_names_them_all_and_titles_none(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """The first store goes in the path and the rest alongside it — the API adds them up itself.

    No display name: the answer is about several shops, and borrowing the first one's name would
    put a figure under a heading it does not belong to.
    """
    other = "55555555-5555-4555-8555-555555555555"
    metrics = respx.get(f"{fake_api_url}/agent/analytics/stores/{STORE_ID}/metrics").mock(
        return_value=httpx.Response(200, json={"revenue": "1.00"})
    )
    respx.get(f"{fake_api_url}/agent/analytics/stores/{STORE_ID}/timeseries").mock(
        return_value=httpx.Response(200, json={"points": []})
    )
    channel = respx.get(f"{fake_api_url}/agent/sales-channels/{STORE_ID}")

    result = _call("sellerclaw_store_summary", {"store": [STORE_ID, other]})

    assert "store_name" not in result.structured_content
    assert channel.call_count == 0
    assert metrics.calls[0].request.url.params.get_list("store") == [other]


@respx.mock
def test_the_whole_account_is_the_default_view(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """Nothing named means every store, which is what the Agent API's ``all`` is for."""
    respx.get(f"{fake_api_url}/agent/analytics/stores/all/metrics").mock(
        return_value=httpx.Response(200, json={"revenue": "1.00"})
    )
    respx.get(f"{fake_api_url}/agent/analytics/stores/all/timeseries").mock(
        return_value=httpx.Response(200, json={"points": []})
    )

    result = _call("sellerclaw_store_summary", {})

    assert "store_name" not in result.structured_content


@pytest.mark.parametrize(
    ("named", "in_path", "alongside"),
    [
        pytest.param("my  shopify", None, None, id="unknown-words-are-refused"),
        pytest.param("Shopify", "SHOP", [], id="its-platform-when-it-is-the-only-one-there"),
        pytest.param(["Pawpilot Shop", "ebay"], "SHOP", ["STORE"], id="several-by-name-and-platform"),
        pytest.param(["pawpilot shop", "Pawpilot Shop"], "SHOP", [], id="the-same-store-twice-counts-once"),
    ],
)
@respx.mock
def test_a_summary_takes_the_stores_as_the_owner_names_them(
    env_pointing_at_fake_api: None,
    fake_api_url: str,
    named: str | list[str],
    in_path: str | None,
    alongside: list[str] | None,
) -> None:
    """"How is my Shopify store doing?" — no trip through the connections card for an id first."""
    ids = {"SHOP": SHOP_ID, "STORE": STORE_ID}
    stores = _two_stores(fake_api_url)
    metrics = respx.get(url__regex=rf"{fake_api_url}/agent/analytics/stores/[^/]+/metrics").mock(
        return_value=httpx.Response(200, json={"revenue": "1.00"})
    )
    respx.get(url__regex=rf"{fake_api_url}/agent/analytics/stores/[^/]+/timeseries").mock(
        return_value=httpx.Response(200, json={"points": []})
    )
    respx.get(url__regex=rf"{fake_api_url}/agent/sales-channels/[^/]+").mock(
        return_value=httpx.Response(200, json={"display_name": "Pawpilot Shop"})
    )

    if in_path is None:
        with pytest.raises(ToolError, match=r'No store answers to "my  shopify"\. The stores are: Pawpilot Supply'):
            _call("sellerclaw_store_summary", {"store": named})
        assert metrics.call_count == 0
        return
    _call("sellerclaw_store_summary", {"store": named})

    asked = metrics.calls[0].request
    assert asked.url.path == f"/agent/analytics/stores/{ids[in_path]}/metrics"
    assert asked.url.params.get_list("store") == [ids[key] for key in alongside or []]
    assert stores.call_count == 1


@pytest.mark.parametrize("named", ["all", ["ALL"], " All "])
@respx.mock
def test_all_is_every_store_and_reads_no_stores(
    env_pointing_at_fake_api: None, fake_api_url: str, named: str | list[str]
) -> None:
    """The Agent API's own word for every store reaches the summary and the board unfiltered."""
    stores = _two_stores(fake_api_url)
    respx.get(f"{fake_api_url}/agent/analytics/stores/all/metrics").mock(
        return_value=httpx.Response(200, json={"revenue": "1.00"})
    )
    respx.get(f"{fake_api_url}/agent/analytics/stores/all/timeseries").mock(
        return_value=httpx.Response(200, json={"points": []})
    )
    orders = respx.get(f"{fake_api_url}/agent/orders").mock(
        return_value=httpx.Response(200, json={"items": [], "total": 0})
    )
    respx.get(f"{fake_api_url}/agent/orders/overview").mock(
        return_value=httpx.Response(200, json={"total": 0, "by_status": {}})
    )

    _call("sellerclaw_store_summary", {"store": named})
    board = _call("sellerclaw_orders", {"store": named[0] if isinstance(named, list) else named})

    assert "sales_channel_id" not in dict(orders.calls[0].request.url.params)
    assert "store" not in board.structured_content["filters"]
    # Read once, for the board's switcher — never to look "all" up.
    assert stores.call_count == 1


@respx.mock
def test_a_summary_the_card_reads_again_by_id_does_not_read_the_stores(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """The card sends ids back on every period switch; looking them up would be a wasted read."""
    stores = _two_stores(fake_api_url)
    respx.get(f"{fake_api_url}/agent/analytics/stores/{STORE_ID}/metrics").mock(
        return_value=httpx.Response(200, json={"revenue": "1.00"})
    )
    respx.get(f"{fake_api_url}/agent/analytics/stores/{STORE_ID}/timeseries").mock(
        return_value=httpx.Response(200, json={"points": []})
    )

    _call("sellerclaw_store_summary", {"store": [STORE_ID, SHOP_ID]})

    assert stores.call_count == 0


@pytest.mark.parametrize(
    "named",
    [
        pytest.param("Pawpilot Shop", id="the-owners-name-for-it"),
        # The listings API took a domain before the cards learned names; it still has to work.
        pytest.param("pawpilot.myshopify.com", id="its-domain"),
    ],
)
@respx.mock
def test_listings_take_the_store_as_the_owner_names_it(
    env_pointing_at_fake_api: None, fake_api_url: str, named: str
) -> None:
    _two_stores(fake_api_url)
    search = respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(200, json={"items": [], "total": 0})
    )

    result = _call("sellerclaw_listings", {"store": named, "status": "draft"})

    assert dict(search.calls[0].request.url.params) == {"store_id": SHOP_ID, "status": "draft"}
    # The card sends the id back for "Back", whatever the owner called the store.
    assert result.structured_content["filters"] == {"store": SHOP_ID, "status": "draft"}


@respx.mock
def test_the_order_board_carries_its_own_totals(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    orders = respx.get(f"{fake_api_url}/agent/orders").mock(
        return_value=httpx.Response(200, json={"items": [{"id": ORDER_ID}], "total": 1})
    )
    respx.get(f"{fake_api_url}/agent/orders/overview").mock(
        return_value=httpx.Response(200, json={"total": 1, "by_status": {"new": 1}})
    )
    _two_stores(fake_api_url)

    result = _call("sellerclaw_orders", {"status": "new"})

    assert set(result.structured_content) == {"orders", "overview", "stores", "filters"}
    assert result.structured_content["filters"] == {"status": "new"}
    assert result.structured_content["stores"] == [
        {"id": STORE_ID, "platform": "ebay", "display_name": "Pawpilot Supply"},
        {"id": SHOP_ID, "platform": "shopify", "display_name": "Pawpilot Shop", "domain": "pawpilot.myshopify.com"},
    ]
    assert dict(orders.calls[0].request.url.params) == {**_QUEUE_PAGE, "status": "new"}


@respx.mock
def test_an_unfiltered_board_does_not_ask_for_the_status_none(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """The screen sends ``null`` when it means "every status", and ``status=None`` is a 422."""
    orders = respx.get(f"{fake_api_url}/agent/orders").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    overview = respx.get(f"{fake_api_url}/agent/orders/overview").mock(
        return_value=httpx.Response(200, json={"total": 0, "by_status": {}})
    )
    _two_stores(fake_api_url)

    _call("sellerclaw_orders", {"status": None, "store": None})

    assert dict(orders.calls[0].request.url.params) == _QUEUE_PAGE
    assert dict(overview.calls[0].request.url.params) == {}


SHOP_ID = "33333333-3333-4333-8333-333333333333"
OTHER_EBAY_ID = "55555555-5555-4555-8555-555555555555"
#: What every board read asks for besides its filters: the queue order, a page at a time.
_QUEUE_PAGE = {"sort": "waiting_first", "limit": "25"}


@respx.mock
def test_show_more_reads_the_next_page_of_the_same_board(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """The card's "Show more": the same store and status from where the first page ended — and
    the words it sends stay a board even when the next page holds one order."""
    orders = respx.get(f"{fake_api_url}/agent/orders").mock(
        return_value=httpx.Response(
            200, json={"items": [{"id": ORDER_ID}], "total": 26, "limit": 25, "offset": 25}
        )
    )
    respx.get(f"{fake_api_url}/agent/orders/overview").mock(
        return_value=httpx.Response(200, json={"total": 26, "by_status": {"new": 26}})
    )
    _two_stores(fake_api_url)

    result = _call(
        "sellerclaw_orders", {"store": SHOP_ID, "status": "new", "query": "jane", "offset": 25}
    )

    assert dict(orders.calls[0].request.url.params) == {
        **_QUEUE_PAGE,
        "sales_channel_id": SHOP_ID,
        "status": "new",
        "q": "jane",
        "offset": "25",
    }
    # The filters stay the board's, so "Back" lands on its first page.
    assert result.structured_content["filters"] == {"store": SHOP_ID, "status": "new", "query": "jane"}
    assert result.structured_content["orders"]["items"] == [{"id": ORDER_ID}]
    assert "sole_match" not in result.structured_content


@respx.mock
@pytest.mark.parametrize(
    ("arguments", "sent", "echoed", "opening"),
    [
        pytest.param({}, "waiting_first", {}, "Showing 1 of 1 orders, longest wait first.", id="the-queue-by-default"),
        pytest.param(
            {"sort": "newest"}, "newest", {"sort": "newest"}, "Showing 1 of 1 orders, newest first.", id="newest-first"
        ),
        pytest.param(
            {"sort": " Newest "},
            "newest",
            {"sort": "newest"},
            "Showing 1 of 1 orders, newest first.",
            id="the-word-however-it-is-cased",
        ),
        pytest.param(
            {"sort": "waiting_first"},
            "waiting_first",
            {},
            "Showing 1 of 1 orders, longest wait first.",
            id="the-queue-named-is-the-plain-board",
        ),
    ],
)
def test_the_board_leads_with_the_orders_asked_for_and_says_which(
    env_pointing_at_fake_api: None,
    fake_api_url: str,
    arguments: dict[str, Any],
    sent: str,
    echoed: dict[str, Any],
    opening: str,
) -> None:
    orders = respx.get(f"{fake_api_url}/agent/orders").mock(
        return_value=httpx.Response(200, json={"items": [{"id": ORDER_ID}], "total": 1})
    )
    respx.get(f"{fake_api_url}/agent/orders/overview").mock(
        return_value=httpx.Response(200, json={"total": 1, "by_status": {"fulfilled": 1}})
    )
    _two_stores(fake_api_url)

    result = _call("sellerclaw_orders", arguments)

    assert dict(orders.calls[0].request.url.params) == {"sort": sent, "limit": "25"}
    # Echoed so "Show more", another store and "Back" keep the order the board was opened in.
    assert result.structured_content["filters"] == echoed
    assert result.content[0].text.startswith(opening)


@respx.mock
def test_an_order_the_board_cannot_lead_with_is_refused_before_anything_is_read(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    orders = respx.get(f"{fake_api_url}/agent/orders")

    with pytest.raises(ToolError, match=r"sort is one of waiting_first, newest; got 'oldest'"):
        _call("sellerclaw_orders", {"sort": "oldest"})
    assert orders.call_count == 0


@respx.mock
def test_an_order_opened_from_a_newest_first_board_goes_back_to_that_board(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/orders/{ORDER_ID}").mock(
        return_value=httpx.Response(200, json={"id": ORDER_ID, "line_items": []})
    )

    result = _call("sellerclaw_orders", {"order": ORDER_ID, "sort": "newest"})

    assert result.structured_content["filters"] == {"sort": "newest"}


def test_a_show_more_page_tells_the_model_which_orders_it_added() -> None:
    text = mcp_apps._summarize_orders(
        {
            "orders": {"items": [{"id": "o"}] * 25, "total": 214, "offset": 25},
            "overview": {"total": 214, "by_status": {"new": 3}},
            "filters": {},
        }
    )

    assert text.startswith("Showing orders 26-50 of 214, longest wait first.")


def _two_stores(fake_api_url: str, *extra: dict[str, Any]) -> respx.Route:
    return respx.get(f"{fake_api_url}/agent/sales-channels").mock(
        return_value=httpx.Response(
            200,
            json=[
                {"id": STORE_ID, "platform": "ebay", "display_name": "Pawpilot Supply", "settings": {}},
                {
                    "id": SHOP_ID,
                    "platform": "shopify",
                    "display_name": "Pawpilot Shop",
                    "domain": "pawpilot.myshopify.com",
                },
                *extra,
            ],
        )
    )


@pytest.mark.parametrize(
    "named",
    [
        pytest.param(SHOP_ID, id="our-id"),
        pytest.param("  pawpilot  SHOP ", id="the-owners-name-for-it"),
        pytest.param("Shopify", id="its-platform-when-it-is-the-only-one-there"),
    ],
)
@respx.mock
def test_a_board_narrowed_to_one_store_reads_that_stores_rows_and_counts(
    env_pointing_at_fake_api: None, fake_api_url: str, named: str
) -> None:
    """"My Shopify orders": the rows and the status counts are both the one store's."""
    orders = respx.get(f"{fake_api_url}/agent/orders").mock(
        return_value=httpx.Response(200, json={"items": [{"id": ORDER_ID}], "total": 1})
    )
    overview = respx.get(f"{fake_api_url}/agent/orders/overview").mock(
        return_value=httpx.Response(200, json={"total": 1, "by_status": {"new": 1}})
    )
    stores = _two_stores(fake_api_url)

    result = _call("sellerclaw_orders", {"store": named, "status": "new"})

    assert dict(orders.calls[0].request.url.params) == {
        **_QUEUE_PAGE,
        "sales_channel_id": SHOP_ID,
        "status": "new",
    }
    assert dict(overview.calls[0].request.url.params) == {"sales_channel_id": SHOP_ID}
    # The card sends the id back, whatever the owner called the store.
    assert result.structured_content["filters"] == {"store": SHOP_ID, "status": "new"}
    assert [row["id"] for row in result.structured_content["stores"]] == [STORE_ID, SHOP_ID]
    # Read once: the identities that resolved the name are the ones the switcher is drawn from.
    assert stores.call_count == 1
    assert result.content[0].text.startswith("Showing 1 of 1 orders from Pawpilot Shop, longest wait first.")


@pytest.mark.parametrize(
    ("named", "channels", "refusal"),
    [
        pytest.param(
            "ebay",
            [{"id": OTHER_EBAY_ID, "platform": "ebay", "display_name": "Pawpilot Outlet"}],
            r'2 stores answer to "ebay": Pawpilot Supply \(ebay, id 1111.*Pawpilot Outlet \(ebay, id 5555',
            id="two-stores-on-the-platform",
        ),
        pytest.param(
            "Etsy shop",
            [],
            r'No store answers to "Etsy shop"\. The stores are: Pawpilot Supply \(ebay, id 1111',
            id="no-such-store",
        ),
    ],
)
@respx.mock
def test_a_store_the_words_do_not_single_out_is_refused_naming_the_stores(
    env_pointing_at_fake_api: None,
    fake_api_url: str,
    named: str,
    channels: list[dict[str, Any]],
    refusal: str,
) -> None:
    """Widening to every store would pass the whole account off as the store that was asked about."""
    _two_stores(fake_api_url, *channels)
    orders = respx.get(f"{fake_api_url}/agent/orders")

    with pytest.raises(ToolError, match=refusal):
        _call("sellerclaw_orders", {"store": named})
    assert orders.call_count == 0


@pytest.mark.parametrize(
    ("named", "reads"),
    [
        pytest.param(SHOP_ID, True, id="an-id-is-filtered-by-all-the-same"),
        pytest.param("Pawpilot Shop", False, id="a-name-cannot-be-resolved"),
    ],
)
@respx.mock
def test_a_store_named_while_the_stores_cannot_be_read(
    env_pointing_at_fake_api: None, fake_api_url: str, named: str, reads: bool
) -> None:
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(
        return_value=httpx.Response(500, json={"detail": "database is down"})
    )
    orders = respx.get(f"{fake_api_url}/agent/orders").mock(
        return_value=httpx.Response(200, json={"items": [], "total": 0})
    )
    respx.get(f"{fake_api_url}/agent/orders/overview").mock(
        return_value=httpx.Response(200, json={"total": 0, "by_status": {}})
    )

    if reads:
        result = _call("sellerclaw_orders", {"store": named})
        assert dict(orders.calls[0].request.url.params) == {**_QUEUE_PAGE, "sales_channel_id": SHOP_ID}
        assert result.structured_content["stores"] == []
        assert result.content[0].text.startswith("Showing 0 of 0 orders from that store, longest wait first.")
    else:
        with pytest.raises(ToolError, match='The stores could not be read to find "Pawpilot Shop"'):
            _call("sellerclaw_orders", {"store": named})
        assert orders.call_count == 0


@respx.mock
def test_an_order_opened_from_one_stores_board_remembers_the_store_for_back(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/orders/{ORDER_ID}").mock(
        return_value=httpx.Response(200, json={"id": ORDER_ID, "line_items": []})
    )
    _two_stores(fake_api_url)

    result = _call("sellerclaw_orders", {"order": ORDER_ID, "store": "Pawpilot Shop", "status": "new"})

    assert result.structured_content["filters"] == {"store": SHOP_ID, "status": "new"}
    # One order names its own store; the switcher belongs to the board.
    assert "stores" not in result.structured_content


@respx.mock
def test_the_approval_card_says_how_much_else_is_waiting(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """Counting the *others*: the card the owner is reading is not "one more waiting for you"."""
    respx.get(f"{fake_api_url}/agent/goals/action-requests/{REQUEST_ID}").mock(
        return_value=httpx.Response(200, json={"id": REQUEST_ID, "title": "Send the email"})
    )
    respx.get(f"{fake_api_url}/agent/goals/action-requests").mock(
        return_value=httpx.Response(
            200, json={"items": [{"id": REQUEST_ID}, {"id": "other-1"}, {"id": "other-2"}]}
        )
    )

    result = _call("sellerclaw_approval", {"request": REQUEST_ID})

    assert result.structured_content["pending_count"] == 2


@respx.mock
def test_a_count_that_hit_the_ceiling_is_left_out_rather_than_guessed(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """At the cap the real number is unknown, and "200 more waiting" would be a figure we invented."""
    respx.get(f"{fake_api_url}/agent/goals/action-requests/{REQUEST_ID}").mock(
        return_value=httpx.Response(200, json={"id": REQUEST_ID, "title": "Send the email"})
    )
    respx.get(f"{fake_api_url}/agent/goals/action-requests").mock(
        return_value=httpx.Response(
            200, json={"items": [{"id": f"r{n}"} for n in range(mcp_apps._PENDING_CAP)]}
        )
    )

    result = _call("sellerclaw_approval", {"request": REQUEST_ID})

    assert "pending_count" not in result.structured_content


@respx.mock
def test_the_owners_press_is_reported_as_a_decision_not_as_words(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """The card posts to the route built for a press; the quote route is for what they *said*."""
    decide = respx.post(f"{fake_api_url}/agent/goals/action-requests/{REQUEST_ID}/decide").mock(
        return_value=httpx.Response(200, json={"id": REQUEST_ID, "status": "resolved"})
    )
    reread = respx.get(f"{fake_api_url}/agent/goals/action-requests/{REQUEST_ID}")
    respx.get(f"{fake_api_url}/agent/goals/action-requests").mock(
        return_value=httpx.Response(200, json={"items": []})
    )

    result = _call(
        "sellerclaw_approval_decide",
        {"request": REQUEST_ID, "decision": "approve", "option": "ups"},
    )

    # The write already answered with the updated row; reading it back would spend a round trip to
    # learn what we were just told, and could hand the owner a card that disagrees with their press.
    assert reread.call_count == 0

    import json

    assert json.loads(decide.calls[0].request.content) == {
        "decision": "approve",
        "option_id": "ups",
    }
    assert result.structured_content["request"]["status"] == "resolved"


@respx.mock
def test_a_plain_yes_carries_no_option(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """``option: null`` on the wire is a field the API has to reject rather than ignore."""
    decide = respx.post(f"{fake_api_url}/agent/goals/action-requests/{REQUEST_ID}/decide").mock(
        return_value=httpx.Response(200, json={"id": REQUEST_ID, "status": "rejected"})
    )
    respx.get(f"{fake_api_url}/agent/goals/action-requests/{REQUEST_ID}").mock(
        return_value=httpx.Response(200, json={"id": REQUEST_ID, "status": "rejected"})
    )
    respx.get(f"{fake_api_url}/agent/goals/action-requests").mock(
        return_value=httpx.Response(200, json={"items": []})
    )

    _call("sellerclaw_approval_decide", {"request": REQUEST_ID, "decision": "reject"})

    import json

    assert json.loads(decide.calls[0].request.content) == {"decision": "reject"}


LISTING_ID = "66666666-6666-4666-8666-666666666666"
PRODUCT_ID = "77777777-7777-4777-8777-777777777777"
OTHER_LISTING = "88888888-8888-4888-8888-888888888888"


@respx.mock
def test_what_needs_the_owner_is_the_home_pages_own_answer(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """One read of the same summary the web home page draws — never a second opinion assembled here."""
    summary = respx.get(f"{fake_api_url}/agent/dashboard/summary").mock(
        return_value=httpx.Response(200, json={"status": "all_clear", "attention": []})
    )

    result = _call("sellerclaw_attention", {})

    assert summary.call_count == 1
    assert result.structured_content == {"summary": {"status": "all_clear", "attention": []}}


@respx.mock
def test_one_order_opens_with_its_items_pictured_by_their_listings(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """An order line names the listing it came from; the picture is the listing's. A listing that no
    longer reads costs that line its thumbnail and nothing else, and a listing sold twice in one
    order is read once."""
    respx.get(f"{fake_api_url}/agent/orders/{ORDER_ID}").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": ORDER_ID,
                "line_items": [
                    {"title": "Harness", "listing_id": LISTING_ID},
                    {"title": "Harness again", "listing_id": LISTING_ID},
                    {"title": "Bowl", "listing_id": OTHER_LISTING},
                    {"title": "Unlinked", "listing_id": None},
                ],
            },
        )
    )
    harness = respx.get(f"{fake_api_url}/agent/listings/{LISTING_ID}").mock(
        return_value=httpx.Response(200, json={"image_url": "https://i.ebayimg.com/h.jpg"})
    )
    respx.get(f"{fake_api_url}/agent/listings/{OTHER_LISTING}").mock(
        return_value=httpx.Response(404, json={"detail": "Listing not found"})
    )
    board = respx.get(f"{fake_api_url}/agent/orders")

    result = _call("sellerclaw_orders", {"order": ORDER_ID})

    assert result.structured_content["item_images"] == {LISTING_ID: "https://i.ebayimg.com/h.jpg"}
    assert harness.call_count == 1
    assert board.call_count == 0


@respx.mock
def test_an_order_without_pictures_carries_no_empty_map(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/orders/{ORDER_ID}").mock(
        return_value=httpx.Response(200, json={"id": ORDER_ID, "line_items": [{"title": "Harness"}]})
    )

    result = _call("sellerclaw_orders", {"order": ORDER_ID})

    assert set(result.structured_content) == {"order", "filters"}


@respx.mock
def test_the_listing_list_asks_only_for_the_filters_it_was_given(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """And hands the card each store's id, platform and name — not its categories and settings."""
    search = respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(200, json={"items": [], "total": 0})
    )
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(
        return_value=httpx.Response(
            200,
            json=[
                {
                    "id": STORE_ID,
                    "platform": "ebay",
                    "display_name": "Pawpilot Supply",
                    "categories": [{"id": 1}] * 40,
                    "specifics": {"a": 1},
                }
            ],
        )
    )

    result = _call("sellerclaw_listings", {"store": STORE_ID, "status": "draft", "query": "harness"})

    assert dict(search.calls[0].request.url.params) == {
        "q": "harness",
        "store_id": STORE_ID,
        "status": "draft",
    }
    assert result.structured_content["stores"] == [
        {"id": STORE_ID, "platform": "ebay", "display_name": "Pawpilot Supply"}
    ]
    assert result.structured_content["filters"] == {
        "store": STORE_ID,
        "status": "draft",
        "query": "harness",
    }


@pytest.mark.parametrize(
    "given",
    [
        pytest.param(["out_of_stock", "not_selling"], id="list"),
        pytest.param("out_of_stock, not_selling", id="one-string-from-a-model"),
    ],
)
@respx.mock
def test_the_listing_list_narrows_to_what_does_not_sell_and_remembers_it_for_back(
    env_pointing_at_fake_api: None, fake_api_url: str, given: list[str] | str
) -> None:
    """"Which listings aren't selling?" — a lifecycle status cannot ask it, a sale state can."""
    search = respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(200, json={"items": [], "total": 0})
    )
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(return_value=httpx.Response(200, json=[]))

    result = _call("sellerclaw_listings", {"store": STORE_ID, "sale_state": given})

    params = search.calls[0].request.url.params
    assert params.get_list("sale_state") == ["out_of_stock", "not_selling"]
    assert params["store_id"] == STORE_ID
    assert result.structured_content["filters"] == {
        "store": STORE_ID,
        "sale_state": ["out_of_stock", "not_selling"],
    }


@respx.mock
def test_one_listing_brings_its_refusals_and_the_same_product_elsewhere(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/listings/{LISTING_ID}").mock(
        return_value=httpx.Response(
            200,
            json={"id": LISTING_ID, "product_id": PRODUCT_ID, "sales_channel_id": STORE_ID, "title": "Bowl"},
        )
    )
    problems = respx.get(f"{fake_api_url}/agent/listing-problems").mock(
        return_value=httpx.Response(200, json={"items": [{"id": "p1"}]})
    )
    elsewhere = respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(200, json={"items": [], "total": 0})
    )
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(return_value=httpx.Response(200, json=[]))

    result = _call("sellerclaw_listings", {"listing": LISTING_ID})

    assert set(result.structured_content) == {"listing", "problems", "elsewhere", "stores", "filters"}
    assert dict(problems.calls[0].request.url.params) == {
        "product_id": PRODUCT_ID,
        "sales_channel_id": STORE_ID,
    }
    assert dict(elsewhere.calls[0].request.url.params) == {"product_id": PRODUCT_ID, "limit": "50"}


@pytest.mark.parametrize(
    "variations_key",
    [
        pytest.param("variations", id="compact-variations"),
        pytest.param("variants", id="server-older-than-this-client"),
    ],
)
@respx.mock
def test_a_variation_group_is_handed_over_as_a_group(
    env_pointing_at_fake_api: None, fake_api_url: str, variations_key: str
) -> None:
    """The same route answers a row or a whole group; the card is told which, rather than guessing.
    A group already carries its own refusals, so they are not read twice."""
    respx.get(f"{fake_api_url}/agent/listings/{LISTING_ID}").mock(
        return_value=httpx.Response(
            200,
            json={"title": "Blanket", "product_id": PRODUCT_ID, variations_key: [], "problems": []},
        )
    )
    problems = respx.get(f"{fake_api_url}/agent/listing-problems")
    respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(200, json={"items": [], "total": 0})
    )
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(return_value=httpx.Response(200, json=[]))

    result = _call("sellerclaw_listings", {"listing": LISTING_ID})

    assert "group" in result.structured_content
    assert "listing" not in result.structured_content
    assert problems.call_count == 0


@respx.mock
def test_a_listing_still_opens_when_what_surrounds_it_cannot_be_read(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """Refusals, other stores and store names are sections around the listing: losing one costs
    that section, not the card."""
    respx.get(f"{fake_api_url}/agent/listings/{LISTING_ID}").mock(
        return_value=httpx.Response(200, json={"title": "Bowl", "product_id": PRODUCT_ID})
    )
    respx.get(f"{fake_api_url}/agent/listing-problems").mock(
        return_value=httpx.Response(404, json={"detail": "not found"})
    )
    respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(404, json={"detail": "not found"})
    )
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(
        return_value=httpx.Response(403, json={"detail": "no"})
    )

    result = _call("sellerclaw_listings", {"listing": LISTING_ID})

    assert result.structured_content["listing"]["title"] == "Bowl"
    assert "problems" not in result.structured_content
    assert "elsewhere" not in result.structured_content
    assert result.structured_content["stores"] == []


# --------------------------------------------------------------------------- the owner's words


def _no_overview(fake_api_url: str) -> respx.Route:
    return respx.get(f"{fake_api_url}/agent/orders/overview").mock(
        return_value=httpx.Response(200, json={"total": 9, "by_status": {"new": 9}})
    )


@pytest.mark.parametrize(
    ("reference", "raw_path"),
    [
        pytest.param("#1001", b"/agent/orders/%231001", id="number-with-hash"),
        pytest.param("14-15000-75039", b"/agent/orders/14-15000-75039", id="marketplace-id"),
        pytest.param(f"  {ORDER_ID} ", f"/agent/orders/{ORDER_ID}".encode(), id="our-id-trimmed"),
    ],
)
@respx.mock
def test_an_order_opens_by_whatever_the_owner_quotes(
    env_pointing_at_fake_api: None, fake_api_url: str, reference: str, raw_path: bytes
) -> None:
    """Nobody names an order by our UUID; ``#1001`` in a raw path would even become a fragment."""
    one = respx.get(url__startswith=f"{fake_api_url}/agent/orders/").mock(
        return_value=httpx.Response(200, json={"id": ORDER_ID, "remote_order_name": "#1001"})
    )

    result = _call("sellerclaw_orders", {"order": reference})

    assert one.calls.last.request.url.raw_path == raw_path
    assert result.structured_content["order"]["id"] == ORDER_ID
    assert "sole_match" not in result.structured_content


@pytest.mark.parametrize(
    ("refusal", "found"),
    [
        pytest.param(409, [{"id": ORDER_ID}, {"id": "other"}], id="two-stores-share-the-number"),
        pytest.param(404, [{"id": ORDER_ID}, {"id": "other"}], id="nothing-answers-to-the-number"),
        # Asked for 1001, the search found #10010 alone: a match to choose, not the order asked for.
        pytest.param(404, [{"id": ORDER_ID, "remote_order_name": "#10010"}], id="one-near-miss-stays-a-row"),
    ],
)
@respx.mock
def test_a_number_that_names_no_single_order_becomes_the_board_of_what_it_could_mean(
    env_pointing_at_fake_api: None, fake_api_url: str, refusal: int, found: list[dict[str, Any]]
) -> None:
    """The owner sees the orders it could mean and picks — not a red box and a retry."""
    respx.get(f"{fake_api_url}/agent/orders/%231001").mock(
        return_value=httpx.Response(refusal, json={"detail": "#1001 names 2 orders"})
    )
    search = respx.get(f"{fake_api_url}/agent/orders").mock(
        return_value=httpx.Response(200, json={"items": found, "total": len(found)})
    )
    _no_overview(fake_api_url)
    _two_stores(fake_api_url)

    result = _call("sellerclaw_orders", {"order": "#1001"})

    assert dict(search.calls[0].request.url.params) == {**_QUEUE_PAGE, "q": "#1001"}
    assert result.structured_content["filters"] == {"query": "#1001"}
    assert result.structured_content["orders"]["items"] == found
    assert "sole_match" not in result.structured_content
    assert result.content[0].text.startswith(f'{len(found)} order')


@respx.mock
def test_a_failure_that_is_not_about_the_number_is_not_hidden_behind_a_search(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/orders/%231001").mock(
        return_value=httpx.Response(500, json={"detail": "database is down"})
    )
    search = respx.get(f"{fake_api_url}/agent/orders")

    with pytest.raises(ToolError, match="database is down"):
        _call("sellerclaw_orders", {"order": "#1001"})
    assert search.call_count == 0


@respx.mock
def test_the_only_order_matching_the_owners_words_opens_by_itself(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """"Jane's order" with one Jane: that order — marked, so Back goes to the whole board."""
    row = {"id": ORDER_ID, "customer_name": "Jane Smith", "line_items": []}
    search = respx.get(f"{fake_api_url}/agent/orders").mock(
        return_value=httpx.Response(200, json={"items": [row], "total": 1})
    )
    overview = _no_overview(fake_api_url)
    single = respx.get(f"{fake_api_url}/agent/orders/{ORDER_ID}")

    result = _call("sellerclaw_orders", {"query": " jane "})

    assert dict(search.calls[0].request.url.params) == {**_QUEUE_PAGE, "q": "jane"}
    assert result.structured_content == {
        "order": row,
        "filters": {"query": "jane"},
        "sole_match": True,
    }
    # The row the search returned is the order; neither it nor the board's totals are read again.
    assert single.call_count == 0
    assert overview.call_count == 0


@respx.mock
def test_an_order_opened_from_a_searched_board_remembers_that_board_for_back(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/orders/{ORDER_ID}").mock(
        return_value=httpx.Response(200, json={"id": ORDER_ID, "line_items": []})
    )

    result = _call("sellerclaw_orders", {"order": ORDER_ID, "query": "jane", "status": "new"})

    assert result.structured_content["filters"] == {"status": "new", "query": "jane"}
    assert "sole_match" not in result.structured_content


@respx.mock
def test_the_only_listing_matching_the_owners_words_opens_in_full(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    search = respx.get(f"{fake_api_url}/agent/listings/search").mock(
        side_effect=[
            httpx.Response(200, json={"items": [{"listing_id": LISTING_ID}], "total": 1}),
            httpx.Response(200, json={"items": [], "total": 0}),
        ]
    )
    respx.get(f"{fake_api_url}/agent/listings/{LISTING_ID}").mock(
        return_value=httpx.Response(200, json={"id": LISTING_ID, "title": "Dot turtleneck"})
    )
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(return_value=httpx.Response(200, json=[]))

    result = _call("sellerclaw_listings", {"query": "turtleneck"})

    assert dict(search.calls[0].request.url.params) == {"q": "turtleneck"}
    assert result.structured_content["listing"]["title"] == "Dot turtleneck"
    assert result.structured_content["sole_match"] is True
    assert result.structured_content["filters"] == {"query": "turtleneck"}
    assert "listings" not in result.structured_content


@respx.mock
def test_a_list_asked_by_status_alone_stays_a_list_even_with_one_row(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """"Which are drafts?" is answered by the list; only a name the owner gave opens a listing."""
    respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(200, json={"items": [{"listing_id": LISTING_ID}], "total": 1})
    )
    single = respx.get(f"{fake_api_url}/agent/listings/{LISTING_ID}")
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(return_value=httpx.Response(200, json=[]))

    result = _call("sellerclaw_listings", {"status": "draft"})

    assert result.structured_content["listings"]["total"] == 1
    assert single.call_count == 0


@pytest.mark.parametrize(
    ("given", "our_id_answers"),
    [
        pytest.param("365011223304", None, id="marketplace-item-number"),
        pytest.param("PAW-BOWL-01", None, id="sku"),
        pytest.param(OTHER_LISTING, 404, id="a-uuid-that-is-not-ours"),
    ],
)
@respx.mock
def test_words_passed_as_the_listing_are_searched_for(
    env_pointing_at_fake_api: None,
    fake_api_url: str,
    given: str,
    our_id_answers: int | None,
) -> None:
    single = respx.get(f"{fake_api_url}/agent/listings/{OTHER_LISTING}").mock(
        return_value=httpx.Response(our_id_answers or 200, json={"detail": "not found"})
    )
    search = respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(
            200, json={"items": [{"listing_id": "a"}, {"listing_id": "b"}], "total": 2}
        )
    )
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(return_value=httpx.Response(200, json=[]))

    result = _call("sellerclaw_listings", {"listing": given})

    assert dict(search.calls[0].request.url.params) == {"q": given}
    assert result.structured_content["filters"] == {"query": given}
    assert result.structured_content["listings"]["total"] == 2
    assert single.call_count == (1 if our_id_answers else 0)


@respx.mock
def test_one_product_opens_with_every_store_it_is_listed_in_and_what_was_refused(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/products/{PRODUCT_ID}").mock(
        return_value=httpx.Response(200, json={"id": PRODUCT_ID, "name": "LED flashlight"})
    )
    listings = respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(200, json={"items": [], "total": 0})
    )
    problems = respx.get(f"{fake_api_url}/agent/listing-problems").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(
        return_value=httpx.Response(200, json=[{"id": STORE_ID, "platform": "ebay", "display_name": "Paw"}])
    )

    result = _call("sellerclaw_products", {"product": PRODUCT_ID})

    assert set(result.structured_content) == {"product", "listings", "problems", "stores", "filters"}
    assert dict(listings.calls[0].request.url.params) == {"product_id": PRODUCT_ID, "limit": "50"}
    assert dict(problems.calls[0].request.url.params) == {"product_id": PRODUCT_ID}
    assert result.structured_content["stores"] == [
        {"id": STORE_ID, "platform": "ebay", "display_name": "Paw"}
    ]


@respx.mock
def test_a_product_still_opens_when_its_stores_cannot_be_read(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/products/{PRODUCT_ID}").mock(
        return_value=httpx.Response(200, json={"id": PRODUCT_ID, "name": "LED flashlight"})
    )
    respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(404, json={"detail": "not found"})
    )
    respx.get(f"{fake_api_url}/agent/listing-problems").mock(
        return_value=httpx.Response(404, json={"detail": "not found"})
    )
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(
        return_value=httpx.Response(403, json={"detail": "no"})
    )

    result = _call("sellerclaw_products", {"product": PRODUCT_ID})

    assert result.structured_content["product"]["name"] == "LED flashlight"
    assert "listings" not in result.structured_content
    assert "problems" not in result.structured_content


@pytest.mark.parametrize(
    ("arguments", "params", "filters"),
    [
        pytest.param({}, {"limit": "25"}, {}, id="the-newest-of-the-catalog"),
        pytest.param(
            {"query": "flashlight", "limit": 10},
            {"q": "flashlight", "limit": "10"},
            {"query": "flashlight", "limit": 10},
            id="the-owners-words",
        ),
        pytest.param(
            {"product": "LED-01"}, {"q": "LED-01", "limit": "25"}, {"query": "LED-01"}, id="a-sku-as-the-product"
        ),
    ],
)
@respx.mock
def test_the_catalog_is_searched_with_the_owners_words(
    env_pointing_at_fake_api: None,
    fake_api_url: str,
    arguments: dict[str, Any],
    params: dict[str, str],
    filters: dict[str, Any],
) -> None:
    """Unasked, the catalog route answers with the whole catalog — a card never asks for that."""
    search = respx.get(f"{fake_api_url}/agent/products").mock(
        return_value=httpx.Response(200, json={"items": [{"id": "a"}, {"id": "b"}], "total": 2})
    )

    result = _call("sellerclaw_products", arguments)

    assert dict(search.calls[0].request.url.params) == params
    assert result.structured_content == {
        "products": {"items": [{"id": "a"}, {"id": "b"}], "total": 2},
        "filters": filters,
    }


@respx.mock
def test_the_only_product_matching_the_owners_words_opens_by_itself(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/products").mock(
        return_value=httpx.Response(200, json={"items": [{"id": PRODUCT_ID}], "total": 1})
    )
    respx.get(f"{fake_api_url}/agent/products/{PRODUCT_ID}").mock(
        return_value=httpx.Response(200, json={"id": PRODUCT_ID, "name": "LED flashlight"})
    )
    respx.get(f"{fake_api_url}/agent/listings/search").mock(
        return_value=httpx.Response(200, json={"items": [], "total": 0})
    )
    respx.get(f"{fake_api_url}/agent/listing-problems").mock(
        return_value=httpx.Response(200, json={"items": []})
    )
    respx.get(f"{fake_api_url}/agent/sales-channels").mock(return_value=httpx.Response(200, json=[]))

    result = _call("sellerclaw_products", {"query": "flashlight"})

    assert result.structured_content["product"]["id"] == PRODUCT_ID
    assert result.structured_content["sole_match"] is True
    assert result.structured_content["filters"] == {"query": "flashlight"}


@respx.mock
def test_the_ads_card_reads_both_halves_for_the_same_window(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """Totals and campaigns from one window — the card must never show a 30-day total over 7-day
    campaign rows."""
    overview = respx.get(f"{fake_api_url}/agent/ads/overview").mock(
        return_value=httpx.Response(200, json={"window_days": 30, "totals": [], "accounts": []})
    )
    campaigns = respx.get(f"{fake_api_url}/agent/ads/campaigns").mock(
        return_value=httpx.Response(200, json={"window_days": 30, "items": []})
    )

    result = _call("sellerclaw_ads", {"days": 30, "account": STORE_ID})

    assert dict(overview.calls[0].request.url.params) == {"window_days": "30"}
    assert dict(campaigns.calls[0].request.url.params) == {"window_days": "30", "account_id": STORE_ID}
    assert set(result.structured_content) == {"overview", "campaigns"}


@respx.mock
def test_the_connections_card_is_the_agents_own_overview(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/integrations").mock(
        return_value=httpx.Response(200, json=[{"kind": "ebay_store", "connections": []}])
    )

    result = _call("sellerclaw_connections", {})

    assert result.structured_content == {
        "integrations": [{"kind": "ebay_store", "connections": []}],
        "filters": {},
    }


@pytest.mark.parametrize("view", ["needs_fixing", "stores", " ads ", "Stores"])
@respx.mock
def test_the_connections_card_opens_on_the_screen_asked_for(
    env_pointing_at_fake_api: None, fake_api_url: str, view: str
) -> None:
    """Every screen is drawn from one read of every connection; only the screen's name travels."""
    integrations = respx.get(f"{fake_api_url}/agent/integrations").mock(
        return_value=httpx.Response(200, json=[])
    )

    result = _call("sellerclaw_connections", {"view": view})

    assert result.structured_content["filters"] == {"view": view.strip().lower()}
    assert dict(integrations.calls[0].request.url.params) == {}


@respx.mock
def test_a_screen_the_connections_card_does_not_have_is_refused_naming_the_ones_it_has(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    integrations = respx.get(f"{fake_api_url}/agent/integrations")

    refusal = r"view is one of all, needs_fixing, stores, ads, suppliers, email, research; got 'billing'"
    with pytest.raises(ToolError, match=refusal):
        _call("sellerclaw_connections", {"view": "billing"})
    assert integrations.call_count == 0


@respx.mock
def test_the_billing_card_reads_the_owners_plan_and_credits(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    overview = {"balance": {"subscription_state": "no_plan"}, "usage": {"categories": []}}
    route = respx.get(f"{fake_api_url}/agent/billing/overview").mock(
        return_value=httpx.Response(200, json=overview)
    )

    result = _call("sellerclaw_billing", {})

    assert route.call_count == 1
    assert result.structured_content == {"billing": overview}


# --------------------------------------------------------------------------- what the model reads


@respx.mock
def test_the_model_gets_a_sentence_while_the_owner_gets_the_card(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """A board of fifty orders is tens of kilobytes; the model only needs enough to talk about it."""
    respx.get(f"{fake_api_url}/agent/orders").mock(
        return_value=httpx.Response(
            200, json={"items": [{"id": f"o{n}", "status": "new"} for n in range(50)], "total": 50}
        )
    )
    respx.get(f"{fake_api_url}/agent/orders/overview").mock(
        return_value=httpx.Response(200, json={"total": 50, "by_status": {"new": 7, "shipped": 43}})
    )
    _two_stores(fake_api_url)

    result = _call("sellerclaw_orders", {})

    text = result.content[0].text
    assert "7 across the account are waiting to ship" in text
    assert len(text) < 500
    # The payload is still whole — it is the card's, not the model's.
    assert len(result.structured_content["orders"]["items"]) == 50


_SHOP = [{"id": SHOP_ID, "platform": "shopify", "display_name": "Pawpilot Shop"}]


@pytest.mark.parametrize(
    ("payload", "opening"),
    [
        pytest.param(
            {
                "orders": {"items": [{"id": "o1"}], "total": 1},
                "overview": {"total": 3, "by_status": {"new": 2, "fulfilled": 1}},
                "stores": _SHOP,
                "filters": {"store": SHOP_ID},
            },
            "Showing 1 of 3 orders from Pawpilot Shop, longest wait first. 2 in Pawpilot Shop are waiting to ship.",
            id="board",
        ),
        pytest.param(
            {
                "orders": {"items": [{"id": "o1"}], "total": 1},
                "stores": _SHOP,
                "filters": {"store": SHOP_ID, "query": "jane"},
            },
            '1 order in Pawpilot Shop matching "jane"',
            id="search",
        ),
        pytest.param(
            {
                "orders": {"items": [], "total": 0},
                "stores": _SHOP,
                "filters": {"store": SHOP_ID, "query": "jane"},
            },
            'No order matches "jane" in Pawpilot Shop.',
            id="search-found-nothing",
        ),
    ],
)
def test_a_board_of_one_store_tells_the_model_whose_orders_these_are(
    payload: dict[str, Any], opening: str
) -> None:
    """"Waiting across the account" under one store's board would be a figure about other stores."""
    text = mcp_apps._summarize_orders(payload)

    assert text.startswith(opening)
    assert "across the account" not in text


def test_a_figure_the_account_does_not_have_is_left_out_of_the_summary() -> None:
    """The same rule the screens follow: no profit line rather than a profit of zero."""
    without_cost = mcp_apps._summarize_store_summary(
        {"metrics": {"currency": "USD", "revenue": "1200.00", "order_count": 14, "period": "last_30d"}}
    )

    assert "Revenue 1200.00 USD across 14 orders." in without_cost
    assert "Profit" not in without_cost

    with_cost = mcp_apps._summarize_store_summary(
        {
            "metrics": {
                "currency": "USD",
                "revenue": "1200.00",
                "order_count": 14,
                "net": {"net_profit": "310.00"},
            }
        }
    )
    assert "Profit 310.00 USD." in with_cost


def test_the_model_is_told_the_owner_answers_the_card_themselves() -> None:
    """Left to itself a model will offer to approve, or ask them to type "yes" — neither works."""
    summary = mcp_apps._summarize_approval(
        {"request": {"title": "Send the email", "status": "pending"}, "pending_count": 3}
    )

    assert "Send the email" in summary
    assert "3 more also waiting" in summary
    assert "you have no tool that closes it" in summary
    # The fallback for a client with no card, so the model is never left stuck.
    assert "action-requests confirm" in summary
    assert "Never decide for them" in summary


@respx.mock
def test_a_refusal_the_owner_can_act_on_is_not_flattened_into_a_generic_failure(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """The SDK repeats a ``ToolError``'s message and replaces anything else with "Error executing
    tool <name>". Everything worth reading is in the message: which command creates the shipment,
    where to grant an app the standing to answer. A screen showing the generic line leaves the
    person with a red box and no way forward."""
    respx.get(f"{fake_api_url}/agent/goals/action-requests/{REQUEST_ID}").mock(
        return_value=httpx.Response(
            403,
            json={
                "detail": {
                    "code": "owner_click_not_trusted",
                    "message": "Ask them to trust this app for approvals in their settings.",
                }
            },
        )
    )

    with pytest.raises(ToolError) as excinfo:
        _call("sellerclaw_approval", {"request": REQUEST_ID})

    assert "trust this app for approvals" in str(excinfo.value)


def test_a_summary_covering_several_shops_does_not_speak_of_one() -> None:
    """"The store" over five shops' combined figures names a shop that does not exist."""
    many = mcp_apps._summarize_store_summary({"metrics": {"period": "last_30d", "revenue": "9.00"}})
    one = mcp_apps._summarize_store_summary(
        {"store_name": "Pawpilot Supply", "metrics": {"period": "last_30d", "revenue": "9.00"}}
    )

    assert many.startswith("Store summary, last_30d.")
    assert one.startswith("Pawpilot Supply, last_30d.")


def test_the_queue_is_told_as_a_verdict_and_its_first_rows() -> None:
    summary = mcp_apps._summarize_attention(
        {
            "summary": {
                "status": "at_risk",
                "attention": [
                    {"title": "eBay stopped accepting our access", "severity": "critical"},
                    {"title": "3 orders are late to ship", "severity": "critical"},
                    {"title": "Credits are running low", "severity": "attention"},
                    {"title": "A fourth thing", "severity": "attention"},
                ],
                "degraded_blocks": ["connections"],
            }
        }
    )

    assert summary.startswith("Something urgent needs the owner. 4 items, 2 urgent.")
    assert '"3 orders are late to ship"' in summary
    assert "A fourth thing" not in summary
    assert "Could not check: connections." in summary


@pytest.mark.parametrize(
    ("items", "degraded", "expected", "absent"),
    [
        pytest.param(
            [
                {"kind": "approval", "title": "Send the restock note", "target_id": "req-1"},
                {"kind": "approval", "title": "Raise the budget", "target_id": "req-2"},
                {"kind": "shipment_overdue", "title": "3 orders are late to ship"},
            ],
            [],
            "2 requests waiting on the owner's approval (ids req-1, req-2); each is approved or "
            "declined on its own card, sellerclaw_approval.",
            "No request",
            id="requests-waiting",
        ),
        pytest.param(
            [{"kind": "shipment_overdue", "title": "3 orders are late to ship"}],
            [],
            "No request is waiting on the owner's approval.",
            "sellerclaw_approval",
            id="none-waiting",
        ),
        pytest.param(
            [{"kind": "shipment_overdue", "title": "3 orders are late to ship"}],
            ["approvals"],
            "Could not check: approvals.",
            "No request",
            id="approvals-not-checked",
        ),
    ],
)
def test_the_queue_says_outright_whether_a_request_awaits_approval(
    items: list[dict[str, Any]], degraded: list[str], expected: str, absent: str
) -> None:
    """Asked "is anything waiting for my approval?", a model given only a count guessed — and told
    the owner the attention card could approve requests, with none there (claude.ai, 25.09.2026)."""
    summary = mcp_apps._summarize_attention(
        {"summary": {"status": "needs_you", "attention": items, "degraded_blocks": degraded}}
    )

    assert expected in summary
    assert absent not in summary


def test_a_quiet_queue_is_not_called_all_clear_when_a_check_did_not_run() -> None:
    summary = mcp_apps._summarize_attention({"summary": {"status": "unknown", "attention": []}})

    assert summary.startswith("Nothing turned up, but not every check ran.")


def test_a_list_of_listings_is_summed_up_by_what_does_not_sell() -> None:
    summary = mcp_apps._summarize_listings(
        {
            "listings": {
                "items": [
                    {"sale_state": "selling"},
                    {"sale_state": "not_selling"},
                    {"sale_state": "out_of_stock"},
                ],
                "total": 42,
            }
        }
    )

    assert summary.startswith("Showing 3 of 42 listings. Among them, 1 not selling and 1 out of stock.")


@pytest.mark.parametrize(
    ("search", "expected"),
    [
        pytest.param(
            {"items": [{"sale_state": "out_of_stock"}, {"sale_state": "not_selling"}], "total": 12},
            "Showing 2 of 12 listings that are out of stock or not selling. "
            "Among them, 1 not selling and 1 out of stock.",
            id="some",
        ),
        pytest.param(
            {"items": [], "total": 0},
            "No listings are out of stock or not selling.",
            id="none-is-an-answer",
        ),
    ],
)
def test_a_narrowed_list_is_told_with_the_filter_it_answers(search: dict[str, Any], expected: str) -> None:
    summary = mcp_apps._summarize_listings(
        {"listings": search, "filters": {"sale_state": ["out_of_stock", "not_selling"]}}
    )

    assert summary.startswith(expected)


def test_one_listing_is_named_with_its_store_and_what_is_wrong_with_it() -> None:
    summary = mcp_apps._summarize_listings(
        {
            "listing": {
                "title": "Slow-feeder puzzle bowl",
                "sales_channel_id": STORE_ID,
                "group_id": "g1",
                "sale_state": "not_selling",
                "price": "24.99",
                "currency": "USD",
                "quantity": 12,
            },
            "problems": {"items": [{"id": "p1"}]},
            "elsewhere": {"items": [{"listing_id": "g1"}, {"listing_id": "g2"}]},
            "stores": [{"id": STORE_ID, "platform": "ebay", "display_name": "Pawpilot Supply"}],
        }
    )

    assert summary.startswith(
        '"Slow-feeder puzzle bowl" on Pawpilot Supply: not selling. Price 24.99 USD, 12 in stock. '
        "1 marketplace problem on it. Also listed in 1 other store."
    )


def test_one_order_is_named_by_its_marketplace_number() -> None:
    summary = mcp_apps._summarize_order(
        {
            "order": {
                "remote_order_name": "#1001",
                "store_name": "Pawpilot Supply",
                "status": "purchased",
                "total_revenue": "94.00",
                "currency": "USD",
                "line_items": [{}, {}],
                "tracking_number": "CJ883012774US",
                "tracking_carrier": "YunExpress",
                "has_unresolved_items": True,
            }
        }
    )

    assert summary.startswith(
        "Order #1001 from Pawpilot Supply: purchased. Total 94.00 USD for 2 items. "
        "Tracking CJ883012774US (YunExpress). Some items are not matched to a supplier yet."
    )


@pytest.mark.parametrize(
    ("order", "expected"),
    [
        pytest.param(
            {
                "shipping_label": {
                    "status": "purchased",
                    "carrier_name": "UPS",
                    "service_name": "Ground",
                    "amount": "12.40",
                    "currency": "USD",
                    "test": False,
                }
            },
            "Shipping label UPS Ground (12.40 USD).",
            id="bought",
        ),
        pytest.param(
            {"shipping_label": {"status": "purchasing", "carrier_name": "USPS", "service_name": "Priority Mail"}},
            "Shipping label USPS Priority Mail, being issued.",
            id="being-issued",
        ),
        pytest.param(
            {"shipping_label_offer": {"available": True}},
            "The seller ships it themselves; a label can be bought (shipping-labels quote).",
            id="can-be-bought",
        ),
    ],
)
def test_one_order_says_what_became_of_its_shipping_label(order: dict, expected: str) -> None:
    summary = mcp_apps._summarize_order({"order": {"remote_order_name": "#1042", **order}})

    assert expected in summary


def test_one_order_names_its_sellerclaw_id_so_a_follow_up_needs_no_search() -> None:
    summary = mcp_apps._summarize_order({"order": {"id": ORDER_ID, "remote_order_name": "#1001"}})

    assert f"SellerClaw order id {ORDER_ID}." in summary


@pytest.mark.parametrize(
    ("orders", "expected"),
    [
        pytest.param(
            {"items": [{}, {}], "total": 2},
            '2 orders matching "jane"; the owner can open the one they meant.',
            id="some",
        ),
        pytest.param(
            {"items": [], "total": 0},
            'No order matches "jane". The board holds the orders SellerClaw has seen',
            id="none-says-why",
        ),
    ],
)
def test_a_searched_board_is_told_by_the_words_it_answers(
    orders: dict[str, Any], expected: str
) -> None:
    summary = mcp_apps._summarize_orders({"orders": orders, "filters": {"query": "jane"}})

    assert summary.startswith(expected)
    assert "waiting to ship" not in summary


def test_listings_of_one_product_point_at_the_product_card() -> None:
    summary = mcp_apps._summarize_listings(
        {
            "listings": {
                "items": [
                    {"product_id": PRODUCT_ID, "sale_state": "selling"},
                    {"product_id": PRODUCT_ID, "sale_state": "out_of_stock"},
                ],
                "total": 2,
            },
            "filters": {"query": "turtleneck"},
        }
    )

    assert summary.startswith('2 listings matching "turtleneck". Among them, 1 out of stock.')
    assert f'sellerclaw_products(product="{PRODUCT_ID}")' in summary


def test_listings_of_different_products_do_not_point_at_one() -> None:
    summary = mcp_apps._summarize_listings(
        {"listings": {"items": [{"product_id": PRODUCT_ID}, {"product_id": None}], "total": 2}}
    )

    assert "sellerclaw_products" not in summary


def test_no_listing_matching_the_owners_words_points_at_the_catalog() -> None:
    summary = mcp_apps._summarize_listings(
        {"listings": {"items": [], "total": 0}, "filters": {"query": "flashlight"}}
    )

    assert summary.startswith('No listing matches "flashlight". A product in the catalog')


def test_one_product_is_told_by_where_it_sells_who_supplies_it_and_what_it_costs() -> None:
    summary = mcp_apps._summarize_products(
        {
            "product": {
                "id": PRODUCT_ID,
                "name": "LED flashlight",
                "supplier_name": "CJ Dropshipping",
                # Every variation agrees on the currency and the freight, so the API states them once.
                "variation_common": {"purchase_currency": "USD"},
                # One variation has no freight quoted, so the range is the bare item price —
                # the figure the card shows, not a mix of delivered and bare.
                "variations": [
                    {"purchase_price": "5.00", "landed_cost": "6.30", "available_quantity": 40},
                    {"purchase_price": "6.30", "landed_cost": "7.10", "available_quantity": 2},
                    {"purchase_price": "5.00", "landed_cost": None, "available_quantity": 0},
                ],
            },
            "listings": {
                "items": [
                    {"sales_channel_id": "a", "sale_state": "selling"},
                    {"sales_channel_id": "b", "sale_state": "not_selling"},
                    {"sales_channel_id": "b", "sale_state": "selling"},
                ]
            },
            "problems": {"items": [{"id": "p1"}]},
        }
    )

    assert summary.startswith(
        f'"LED flashlight" (SellerClaw product id {PRODUCT_ID}). '
        "3 listings in 2 stores: 2 selling, 1 not selling. "
        "Supplier CJ Dropshipping, cost 5.00–6.30 USD, 42 in stock. "
        "1 marketplace problem on its listings."
    )


def test_a_delivered_cost_is_said_to_include_the_shipping() -> None:
    summary = mcp_apps._summarize_products(
        {
            "product": {
                "id": PRODUCT_ID,
                "name": "Bowl",
                "variation_common": {
                    "purchase_price": "6.80",
                    "shipping_cost": "3.40",
                    "landed_cost": "10.20",
                    "purchase_currency": "USD",
                },
                "variations": [{"available_quantity": 3}, {"available_quantity": 4}],
            }
        }
    )

    assert "Cost 10.20 USD with shipping, 7 in stock." in summary


@pytest.mark.parametrize(
    ("product", "listings", "absent"),
    [
        pytest.param(
            {
                "variations": [
                    {"purchase_price": "5.00", "purchase_currency": "USD", "available_quantity": 1},
                    {"purchase_price": "40.00", "purchase_currency": "CNY", "available_quantity": 1},
                ]
            },
            None,
            "cost",
            id="costs-in-two-currencies-have-no-range",
        ),
        pytest.param(
            {"variations": [{"available_quantity": 3}]}, None, "listing", id="stores-not-read"
        ),
        pytest.param({"variations": []}, None, "in stock", id="no-variations-no-stock"),
    ],
)
def test_what_a_product_does_not_know_is_left_out_of_its_summary(
    product: dict[str, Any], listings: dict[str, Any] | None, absent: str
) -> None:
    summary = mcp_apps._summarize_products(
        {"product": {"id": PRODUCT_ID, "name": "Bowl", **product}, **({"listings": listings} if listings else {})}
    )

    assert absent not in summary.split("If this client")[0].lower()


def test_a_product_listed_nowhere_says_so() -> None:
    summary = mcp_apps._summarize_products(
        {"product": {"id": PRODUCT_ID, "name": "Bowl", "variations": []}, "listings": {"items": []}}
    )

    assert "It is not listed in any store." in summary


@pytest.mark.parametrize(
    ("products", "filters", "expected"),
    [
        pytest.param(
            {"items": [{}, {}], "total": 30},
            {"query": "bowl"},
            'Showing 2 of 30 catalog products matching "bowl"; the owner can open one.',
            id="some",
        ),
        pytest.param(
            {"items": [], "total": 0},
            {"query": "flashlight"},
            'Nothing in the catalog matches "flashlight". A listing imported from a store is not '
            'always in the catalog; sellerclaw_listings(query="flashlight") searches the listings.',
            id="none-points-at-the-listings",
        ),
        pytest.param({"items": [], "total": 0}, {}, "The catalog is empty.", id="empty-catalog"),
    ],
)
def test_a_catalog_list_is_told_by_the_words_it_answers(
    products: dict[str, Any], filters: dict[str, Any], expected: str
) -> None:
    summary = mcp_apps._summarize_products({"products": products, "filters": filters})

    assert summary.startswith(expected)


def test_ad_totals_are_told_per_currency_and_never_added_together() -> None:
    summary = mcp_apps._summarize_ads(
        {
            "overview": {
                "window_days": 7,
                "totals": [
                    {"currency": "USD", "metrics": {"spend": 310.0, "conversion_value": 1302.0}},
                    {"currency": "EUR", "metrics": {"spend": 84.0, "conversion_value": 0}},
                ],
                "accounts": [
                    {"account": {"display_name": "Pawpilot — Google Ads", "status": "token_expired"}},
                ],
            },
            "campaigns": {"items": [{"status": "enabled"}, {"status": "paused"}]},
        }
    )

    assert summary.startswith(
        "Ads, last 7 days. Totals cover every campaign that ran in the window, ended ones included. "
        "Spent 310.00 USD, 1302.00 USD in sales from ads. Spent 84.00 EUR. "
        "1 campaign running now. Needs reconnecting: Pawpilot — Google Ads."
    )


@pytest.mark.parametrize(
    ("account", "expected"),
    [
        pytest.param(
            {"figures_gaps": [{"product": "Sponsored Brands", "date_from": "2026-10-26", "reason": "not_kept"}]},
            "Not the whole period: figures start on 2026-10-26 (Acme on Amazon, Sponsored Brands).",
            id="one-kind-of-ads",
        ),
        pytest.param(
            {"figures_gaps": [{"product": None, "date_from": "2026-11-11", "reason": "before_connection"}]},
            "Not the whole period: figures start on 2026-11-11 (Acme on Amazon).",
            id="the-whole-account",
        ),
        pytest.param(
            {"figures_gaps": [{"product": None, "date_from": "2026-11-11", "reason": "missing"}]},
            "Too small: some figures from before 2026-11-11 are missing (Acme on Amazon).",
            id="a-hole",
        ),
        pytest.param({"figures_gaps": []}, None, id="the-whole-period"),
        # An older server does not say.
        pytest.param({}, None, id="not-told"),
        pytest.param(
            {
                "metrics_window_days": 30,
                "figures_gaps": [{"product": None, "date_from": "2026-11-11", "reason": "missing"}],
            },
            None,
            id="not-in-the-total",
        ),
    ],
)
def test_an_ad_total_over_part_of_the_period_does_not_pass_for_the_whole(
    account: dict[str, Any], expected: str | None
) -> None:
    metrics = {"spend": 310.0, "conversion_value": 0}
    summary = mcp_apps._summarize_ads(
        {
            "overview": {
                "window_days": 90,
                "totals": [{"currency": "USD", "metrics": metrics}],
                "accounts": [
                    {"account": {"display_name": "Acme on Amazon", "status": "active"}, "metrics": metrics, **account}
                ],
            },
            "campaigns": {"items": []},
        }
    )

    told = summary.partition("Spent 310.00 USD.")[2].strip()
    if expected is None:
        assert "figures" not in told.split("If this client")[0]
    else:
        assert told.startswith(expected)


def test_an_account_without_ad_accounts_is_told_so() -> None:
    summary = mcp_apps._summarize_ads({"overview": {"accounts": []}, "campaigns": {"items": []}})

    assert summary.startswith("No ad accounts are connected.")


@pytest.mark.parametrize(
    ("integrations", "opening"),
    [
        pytest.param(
            [
                {
                    "display_name": "eBay",
                    "connections": [
                        {"name": "pawpilot", "custom_name": "Pawpilot Supply", "status": "credentials_invalid"},
                    ],
                },
                {
                    "display_name": "Shopify",
                    "connections": [
                        {"name": "shop", "status": "active"},
                        {"name": "shop2", "status": "provider_suspended"},
                    ],
                },
                {
                    "display_name": "eBay Promoted Listings",
                    "connections": [{"name": "Pawpilot", "status": "active", "setup_warning": {"message": "x"}}],
                },
            ],
            "3 connections need the owner: Pawpilot Supply (eBay) needs reconnecting; shop2 (Shopify) "
            "switched off by the platform; Pawpilot (eBay Promoted Listings) has setup unfinished. "
            "1 working. Fixing one happens on the SellerClaw website",
            id="broken",
        ),
        pytest.param(
            [
                {
                    "display_name": "eBay",
                    "connections": [{"name": "a", "status": "active"}, {"name": "b", "status": "active"}],
                }
            ],
            "All 2 connections are working.",
            id="healthy",
        ),
        pytest.param([], "Nothing is connected yet.", id="empty"),
    ],
)
def test_connections_are_told_by_what_needs_the_owner(integrations: list[Any], opening: str) -> None:
    assert mcp_apps._summarize_connections({"integrations": integrations}).startswith(opening)


def test_a_section_of_the_connections_is_told_by_that_section_alone() -> None:
    """The owner is looking at their stores; a broken ad account is not this screen's news."""
    integrations = [
        {"kind": "shopify_store", "display_name": "Shopify", "connections": [{"name": "shop", "status": "active"}]},
        {
            "kind": "facebook_ads",
            "display_name": "Meta Ads",
            "connections": [{"name": "ads", "status": "credentials_invalid"}],
        },
    ]

    text = mcp_apps._summarize_connections({"integrations": integrations, "filters": {"view": "stores"}})

    assert text.startswith("The stores section of the connections. The one connection is working.")
    assert "Meta" not in text


def _billing(
    stage: str,
    period: dict[str, Any] | None,
    *,
    categories: tuple[tuple[str, str], ...] = (),
    preferences: dict[str, Any] | None = None,
    pack: dict[str, Any] | None = None,
    **balance: Any,
) -> dict[str, Any]:
    """A ``GET /agent/billing/overview`` answer, as the card receives it."""
    return {
        "billing": {
            "balance": {"subscription_state": stage, "active_period": period, **balance},
            "usage": {"categories": [{"label": label, "credits": credits} for label, credits in categories]},
            "preferences": preferences or {"exhaustion_strategy": "soft_block"},
            "auto_top_up_pack": pack,
        }
    }


def _period(tier_id: str, tier_name: str, price: str, limit: str, used: str, **fields: Any) -> dict[str, Any]:
    left = str(max(Decimal(0), Decimal(limit) - Decimal(used)))
    return {
        "tier_id": tier_id,
        "tier_name": tier_name,
        "tier_price_usd": price,
        "credit_limit": limit,
        "credits_used": used,
        "balance": left,
        "period_end": "2026-06-15T09:00:00Z",
        "is_exhausted": left == "0",
        "trial_ends_at": None,
        **fields,
    }


_PRO = ("pro", "Pro — 20,000 credits / month", "160", "20000")
_WEBSITE = (
    "Buying credits, changing the plan or settling a payment happens on the SellerClaw website; "
    "the card links there."
)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        pytest.param(
            _billing(
                "active",
                _period(*_PRO, "7640.5"),
                categories=(
                    ("AI responses", "5210"),
                    ("Media generation", "1480"),
                    ("Market research", "620"),
                    ("Web search & scraping", "240"),
                ),
                preferences={"exhaustion_strategy": "auto_top_up", "auto_top_up_max_per_period": 3},
                pack={"credits": "5000", "price_usd": "50"},
            ),
            "On the Pro plan ($160/month). 12,360 credits left of 20,000 (7,640 used); they reset "
            "2026-06-15. Spent this period: AI responses 5,210, Media generation 1,480, Market "
            "research 620. When credits run out, 5,000 more are bought for $50, up to 3 times a period.",
            id="working-with-top-up",
        ),
        pytest.param(
            _billing("active", _period("growth", "Starter — 4,000 credits / month", "36", "4000", "4000")),
            "On the Starter plan ($36/month). 0 credits left of 4,000 (4,000 used); they reset "
            "2026-06-15. Credits are used up. When credits run out, work that spends them waits for more.",
            id="used-up",
        ),
        pytest.param(
            _billing(
                "active",
                _period("max", "Max — 40,000 credits / month", "320", "40000", "12900"),
                preferences={"exhaustion_strategy": "auto_upgrade"},
                scheduled_change={
                    "tier_id": "plus",
                    "tier_name": "Growth — 10,000 credits / month",
                    "effective_at": None,
                },
            ),
            "On the Max plan ($320/month). 27,100 credits left of 40,000 (12,900 used); they reset "
            "2026-06-15. Renews on the Growth plan from 2026-06-15. When credits run out, the plan "
            "moves up to the next one.",
            id="smaller-plan-queued",
        ),
        pytest.param(
            _billing("frozen", _period("plus", "Growth — 10,000 credits / month", "85", "10000", "6200")),
            "On the Growth plan ($85/month), paused because the last payment failed; paying brings it "
            "back. 3,800 credits left of 10,000 (6,200 used).",
            id="paused",
        ),
        pytest.param(
            _billing(
                "pending_cancellation",
                _period("plus", "Growth — 10,000 credits / month", "85", "10000", "2300"),
                subscription_ends_at="2026-06-15T09:00:00Z",
            ),
            "On the Growth plan ($85/month), set to end on 2026-06-15 without renewing. 7,700 credits "
            "left of 10,000 (2,300 used).",
            id="ending",
        ),
        pytest.param(
            _billing(
                "trial",
                _period("free", "Free", "0", "5000", "1240", period_end=None, trial_ends_at="2026-06-04T14:00:00Z"),
            ),
            "On a free trial. 3,760 credits left of 5,000 (1,240 used); the trial ends 2026-06-04.",
            id="trial",
        ),
        pytest.param(
            _billing("no_plan", _period("free", "Free", "0", "0", "0"), intro_offer={"price_usd": "1"}),
            "No plan yet, so no credits. The first month costs $1.",
            id="no-plan",
        ),
        pytest.param(
            _billing("cancelled", None),
            "The subscription has ended: no plan and no credits.",
            id="ended",
        ),
        pytest.param(
            _billing(
                "no_plan",
                _period("free", "Free", "0", "0", "0"),
                intro_offer={"price_usd": "1"},
                assistant_trial={
                    "status": "active",
                    "ends_at": "2026-06-04T14:00:00Z",
                    "plan": {"name": "Your Own AI", "price_usd": "10"},
                },
            ),
            "SellerClaw is on its free trial for AI assistants until 2026-06-04, with no credits; "
            "after it, the Your Own AI plan ($10/month) keeps it working here.",
            id="assistant-trial-running-never-names-the-agent-month",
        ),
        pytest.param(
            _billing(
                "no_plan",
                _period("free", "Free", "0", "0", "0"),
                assistant_trial={
                    "status": "ended",
                    "ends_at": "2026-06-04T14:00:00Z",
                    "plan": {"name": "Your Own AI", "price_usd": "10"},
                },
            ),
            "The free trial for AI assistants is over, so SellerClaw is paused here until the owner "
            "subscribes to the Your Own AI plan ($10/month).",
            id="assistant-trial-over",
        ),
        pytest.param(
            _billing(
                "cancelled",
                None,
                assistant_trial={"status": "not_eligible", "plan": {"name": "Your Own AI", "price_usd": "10"}},
            ),
            "The subscription has ended: no plan and no credits. Using SellerClaw from an assistant "
            "takes the Your Own AI plan ($10/month).",
            id="former-customer",
        ),
        pytest.param(
            _billing(
                "no_plan",
                _period("free", "Free", "0", "0", "0"),
                assistant_trial={
                    "status": "available",
                    "duration_days": 3,
                    "plan": {"name": "Your Own AI", "price_usd": "10"},
                },
            ),
            "No plan yet, so no credits. The free trial for AI assistants (3 days, no card) starts with "
            "the next SellerClaw request; after it, the Your Own AI plan ($10/month) keeps it working here.",
            id="assistant-trial-not-started-yet-is-not-sold-as-a-plan",
        ),
        pytest.param(
            _billing(
                "trial_expired",
                _period("free", "Free", "0", "5000", "5000", period_end=None, trial_ends_at="2026-05-04T14:00:00Z"),
                assistant_trial={
                    "status": "active",
                    "ends_at": "2026-06-04T14:00:00Z",
                    "plan": {"name": "Your Own AI", "price_usd": "10"},
                },
            ),
            "SellerClaw is on its free trial for AI assistants until 2026-06-04, with no credits; "
            "after it, the Your Own AI plan ($10/month) keeps it working here.",
            id="an-old-trial-that-ran-dry-reads-as-its-assistant-trial",
        ),
    ],
)
def test_the_plan_is_told_with_the_figures_it_has_and_nothing_it_does_not(
    payload: dict[str, Any], expected: str
) -> None:
    assert mcp_apps._summarize_billing(payload) == f"{expected} {_WEBSITE} {mcp_apps._SHOWN_TO_THE_OWNER}"


_NOT_SOLD_HERE = (
    "The plan and credits are managed in SellerClaw, not in this app. Don't quote prices or suggest a plan."
)


def _inside_chatgpt(payload: dict[str, Any]) -> dict[str, Any]:
    """The same answer as the server gives it inside ChatGPT, where nothing may be sold."""
    return {"billing": {**payload["billing"], "in_app_offers": False}}


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        pytest.param(
            _billing(
                "active",
                _period(*_PRO, "7640.5"),
                categories=(("Images", "1200"),),
                preferences={"exhaustion_strategy": "auto_top_up", "auto_top_up_max_per_period": 3},
                pack={"credits": "5000", "price_usd": "50"},
            ),
            "12,360 credits left of 20,000 (7,640 used); they reset 2026-06-15. Spent this period: Images 1,200.",
            id="credits-without-the-plan-its-price-or-the-top-up",
        ),
        pytest.param(
            _billing(
                "active",
                _period(*_PRO, "20000"),
                scheduled_change={"tier_id": "starter", "tier_name": "Starter", "effective_at": "2026-06-15"},
            ),
            "0 credits left of 20,000 (20,000 used); they reset 2026-06-15. Credits are used up.",
            id="used-up-without-the-plan-it-switches-to",
        ),
        pytest.param(
            _billing("no_plan", _period("free", "Free", "0", "0", "0"), intro_offer={"price_usd": "1"}),
            "No credits on this account.",
            id="no-plan-without-the-first-month-offer",
        ),
        pytest.param(
            _billing(
                "no_plan",
                _period("free", "Free", "0", "0", "0"),
                assistant_trial={
                    "status": "ended",
                    "ends_at": "2026-06-04T14:00:00Z",
                    "plan": {"name": "Your Own AI", "price_usd": "10"},
                },
            ),
            "The free trial for AI assistants is over, so SellerClaw is paused here. No credits on this account.",
            id="trial-over-without-a-plan-to-subscribe-to",
        ),
        pytest.param(
            _billing("frozen", _period(*_PRO, "100")),
            "SellerClaw is paused for this account because the last payment failed. 19,900 credits left of "
            "20,000 (100 used); they reset 2026-06-15.",
            id="paused-without-a-payment-page",
        ),
    ],
)
def test_inside_chatgpt_only_the_credits_are_told(payload: dict[str, Any], expected: str) -> None:
    summary = mcp_apps._summarize_billing(_inside_chatgpt(payload))

    assert summary == f"{expected} {_NOT_SOLD_HERE} {mcp_apps._SHOWN_TO_THE_OWNER}"
    for sold in ("$", "Pro", "plan moves", "bought", "subscribe", "Starter", "link"):
        assert sold not in summary


@pytest.mark.parametrize(
    "summary",
    [
        pytest.param(
            mcp_apps._summarize_store_summary({"metrics": {"revenue": "1.00"}}), id="store-summary"
        ),
        pytest.param(mcp_apps._summarize_orders({"orders": {"items": []}}), id="orders"),
        pytest.param(mcp_apps._summarize_order({"order": {"status": "new"}}), id="order"),
        pytest.param(
            mcp_apps._summarize_attention({"summary": {"status": "all_clear"}}), id="attention"
        ),
        pytest.param(mcp_apps._summarize_listings({"listings": {"items": []}}), id="listings"),
        pytest.param(mcp_apps._summarize_products({"products": {"items": []}}), id="products"),
        pytest.param(
            mcp_apps._summarize_products({"product": {"id": "p", "name": "Bowl"}}), id="product"
        ),
        pytest.param(
            mcp_apps._summarize_ads({"overview": {"accounts": []}}), id="ads"
        ),
        pytest.param(mcp_apps._summarize_connections({"integrations": []}), id="connections"),
        pytest.param(mcp_apps._summarize_billing({"billing": {"balance": {}}}), id="billing"),
        pytest.param(mcp_apps._summarize_media({"jobs": [], "asked": ["j"]}), id="media-jobs"),
        pytest.param(mcp_apps._summarize_media({"library": {"files": []}}), id="media-library"),
        pytest.param(mcp_apps._summarize_media_studio({"models": {"tasks": []}}), id="media-studio"),
    ],
)
def test_a_client_without_cards_is_not_told_the_owner_is_looking_at_one(summary: str) -> None:
    """These tools answer any MCP client, and only some of them render our screens.

    A model told flatly "the owner is looking at this" in a terminal would talk about something
    nobody can see, and would stop reciting figures that are then shown nowhere.
    """
    assert "If this client shows SellerClaw cards" in summary
    assert "structured result" in summary


# --------------------------------------------------------------------------- media

JOB_A = "55555555-5555-4555-8555-555555555555"
JOB_B = "66666666-6666-4666-8666-666666666666"


def _file(name: str, created_at: str) -> dict[str, Any]:
    return {
        "id": f"id-{name}",
        "file_id": f"f-{name}",
        "filename": name,
        "content_type": "image/png",
        "size_bytes": 10,
        "download_url": f"https://api.test/agent/files/f-{name}/{name}",
        "created_at": created_at,
    }


@respx.mock
def test_the_media_card_reads_the_jobs_it_was_handed_in_one_call(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    jobs = respx.get(f"{fake_api_url}/agent/media/jobs").mock(
        return_value=httpx.Response(200, json={"jobs": [{"id": JOB_A, "kind": "video", "status": "running"}]})
    )

    result = _call("sellerclaw_media", {"job": [JOB_A, JOB_B, JOB_A]})

    # Asked once each: a repeat would be answered once and then counted as not the account's.
    assert jobs.calls[0].request.url.params.get_list("id") == [JOB_A, JOB_B]
    assert result.structured_content == {
        "jobs": [{"id": JOB_A, "kind": "video", "status": "running"}],
        "asked": [JOB_A, JOB_B],
    }


@respx.mock
def test_the_library_is_images_videos_and_sounds_merged_newest_first(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """The file library also holds documents; the card reads the three kinds it draws, and only them."""
    def _page(request: httpx.Request) -> httpx.Response:
        if request.url.params["category"] == "image":
            return httpx.Response(200, json={"files": [_file("mug.png", "2026-09-27T10:00:00Z")], "total": 7})
        if request.url.params["category"] == "audio":
            return httpx.Response(200, json={"files": [_file("mug-jingle.mp3", "2026-09-26T10:00:00Z")], "total": 1})
        return httpx.Response(200, json={"files": [_file("mug.mp4", "2026-09-28T10:00:00Z")], "total": 2})

    files = respx.get(f"{fake_api_url}/agent/files/").mock(side_effect=_page)

    result = _call("sellerclaw_media", {"query": "  mug "})

    asked = [dict(call.request.url.params) for call in files.calls]
    assert asked == [
        {"category": "image", "q": "mug", "limit": "12"},
        {"category": "video", "q": "mug", "limit": "12"},
        {"category": "audio", "q": "mug", "limit": "12"},
    ]
    library = result.structured_content["library"]
    assert [item["filename"] for item in library["files"]] == ["mug.mp4", "mug.png", "mug-jingle.mp3"]
    assert [item["category"] for item in library["files"]] == ["video", "image", "audio"]
    assert library["totals"] == {"image": 7, "video": 2, "audio": 1}
    # Ten match and three are shown: the next page starts after them.
    assert library["next"] == 3
    assert result.structured_content["filters"] == {"query": "mug"}


@respx.mock
def test_a_library_asked_for_one_kind_reads_only_that_kind(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    files = respx.get(f"{fake_api_url}/agent/files/").mock(
        return_value=httpx.Response(200, json={"files": [], "total": 0})
    )

    result = _call("sellerclaw_media", {"category": "video"})

    assert [dict(call.request.url.params) for call in files.calls] == [{"category": "video", "limit": "12"}]
    assert result.structured_content["library"]["totals"] == {"video": 0}
    assert "next" not in result.structured_content["library"]


@pytest.mark.parametrize(
    ("arguments", "asked", "total", "expected"),
    [
        pytest.param(
            {"offset": 24},
            {"category": "media", "limit": "12", "offset": "24"},
            50,
            {"totals": {}, "offset": 24, "next": 26},
            id="both-kinds-as-one-list",
        ),
        pytest.param(
            {"offset": 24, "category": "video", "query": "mug"},
            {"category": "video", "q": "mug", "limit": "12", "offset": "24"},
            26,
            {"totals": {"video": 26}, "offset": 24},
            id="one-kind-last-page",
        ),
    ],
)
@respx.mock
def test_show_more_reads_the_library_from_where_the_card_stopped(
    env_pointing_at_fake_api: None,
    fake_api_url: str,
    arguments: dict[str, Any],
    asked: dict[str, str],
    total: int,
    expected: dict[str, Any],
) -> None:
    """A later page reads one list from the offset; each file keeps the kind the card draws it as."""
    clip = {**_file("mug.mp4", "2026-09-20T10:00:00Z"), "content_type": "video/mp4"}
    photo = _file("mug.png", "2026-09-19T10:00:00Z")
    files = respx.get(f"{fake_api_url}/agent/files/").mock(
        return_value=httpx.Response(200, json={"files": [clip, photo], "total": total})
    )

    result = _call("sellerclaw_media", arguments)

    assert [dict(call.request.url.params) for call in files.calls] == [asked]
    library = result.structured_content["library"]
    kind = arguments.get("category")
    assert [item["category"] for item in library["files"]] == [kind or "video", kind or "image"]
    assert {key: value for key, value in library.items() if key != "files"} == expected


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param({"category": "document"}, "category is image, video or audio", id="unknown-category"),
        pytest.param({"job": [f"job-{n}" for n in range(11)]}, "at most 10 jobs", id="too-many-jobs"),
        pytest.param({"offset": -1}, "0 or more", id="negative-offset"),
    ],
)
def test_the_media_card_refuses_what_it_cannot_show(
    env_pointing_at_fake_api: None, arguments: dict[str, Any], message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        _call("sellerclaw_media", arguments)


@respx.mock
def test_the_studio_opens_on_the_draft_with_the_models_and_the_latest_pictures(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    default = {"id": "gpt-image-2", "name": "GPT Image 2", "is_default": True}
    models = {"tasks": [{"task": "image_edit", "models": [default]}]}
    respx.get(f"{fake_api_url}/agent/media/models").mock(return_value=httpx.Response(200, json=models))
    files = respx.get(f"{fake_api_url}/agent/files/").mock(
        return_value=httpx.Response(200, json={"files": [_file("mug.png", "2026-09-27T10:00:00Z")], "total": 1})
    )

    result = _call(
        "sellerclaw_media_studio",
        {"task": "image_edit", "prompt": " white background ", "reference": "https://api.test/mug.png"},
    )

    assert dict(files.calls[0].request.url.params) == {"category": "image", "limit": "12"}
    assert result.structured_content == {
        "models": models,
        "draft": {"task": "image_edit", "prompt": "white background", "references": ["https://api.test/mug.png"]},
        "can_upload": True,
        "recent_images": [_file("mug.png", "2026-09-27T10:00:00Z")],
    }
    assert "open on an image from photos" in result.content[0].text
    assert "image_edit: GPT Image 2" in result.content[0].text


@respx.mock
def test_the_studio_opens_with_the_settings_it_is_handed(env_pointing_at_fake_api: None, fake_api_url: str) -> None:
    """A result asked for again opens as it was made: same model, same shape and length."""
    respx.get(f"{fake_api_url}/agent/media/models").mock(return_value=httpx.Response(200, json={"tasks": []}))
    respx.get(f"{fake_api_url}/agent/files/").mock(return_value=httpx.Response(200, json={"files": [], "total": 0}))

    result = _call(
        "sellerclaw_media_studio",
        {
            "task": "video_from_image",
            "model": "runway-gen4-turbo",
            "params": {"aspect_ratio": "9:16", "duration_seconds": "5", "seed": None},
            "reference": "https://api.test/start.png",
        },
    )

    assert result.structured_content["draft"] == {
        "task": "video_from_image",
        "model": "runway-gen4-turbo",
        "references": ["https://api.test/start.png"],
        "params": {"aspect_ratio": "9:16", "duration_seconds": "5"},
    }


@respx.mock
def test_the_studio_still_opens_when_the_library_cannot_be_read(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/media/models").mock(return_value=httpx.Response(200, json={"tasks": []}))
    respx.get(f"{fake_api_url}/agent/files/").mock(return_value=httpx.Response(500, json={"detail": "boom"}))

    result = _call("sellerclaw_media_studio", {})

    assert result.structured_content == {"models": {"tasks": []}, "draft": {}, "can_upload": True}


def test_the_studio_refuses_a_task_it_does_not_make(env_pointing_at_fake_api: None) -> None:
    with pytest.raises(ToolError, match="task is one of image, image_edit, video, video_from_image"):
        _call("sellerclaw_media_studio", {"task": "audio"})


@pytest.mark.parametrize(
    ("reference", "expected"),
    [
        pytest.param(
            ["https://api.test/bottle.png", " https://api.test/counter.png ", "https://api.test/bottle.png"],
            ["https://api.test/bottle.png", "https://api.test/counter.png"],
            id="several-in-order-each-once",
        ),
        pytest.param(["  ", ""], None, id="blanks-are-no-photo"),
    ],
)
@respx.mock
def test_the_studio_carries_the_photos_the_conversation_named(
    env_pointing_at_fake_api: None, fake_api_url: str, reference: list[str], expected: list[str] | None
) -> None:
    respx.get(f"{fake_api_url}/agent/media/models").mock(return_value=httpx.Response(200, json={"tasks": []}))
    respx.get(f"{fake_api_url}/agent/files/").mock(return_value=httpx.Response(200, json={"files": [], "total": 0}))

    result = _call("sellerclaw_media_studio", {"task": "image_edit", "reference": reference})

    assert result.structured_content["draft"].get("references") == expected


def test_the_studio_refuses_more_photos_than_one_image_takes(env_pointing_at_fake_api: None) -> None:
    with pytest.raises(ToolError, match="at most 6 photos; got 7"):
        _call("sellerclaw_media_studio", {"reference": [f"https://api.test/{index}.png" for index in range(7)]})


@respx.mock
def test_upload_stores_the_owners_photo_in_their_files(env_pointing_at_fake_api: None, fake_api_url: str) -> None:
    stored = {
        "file_id": "f-1",
        "filename": "bottle.jpg",
        "content_type": "image/jpeg",
        "size_bytes": 5,
        "download_url": "https://api.test/files/f-1/bottle.jpg",
    }
    route = respx.post(f"{fake_api_url}/agent/files/upload-for-user").mock(
        return_value=httpx.Response(201, json=stored)
    )

    result = _call(
        "sellerclaw_media_upload_image",
        {"filename": "bottle.jpg", "content_base64": "data:image/jpeg;base64," + base64.b64encode(b"JPEG!").decode()},
    )

    sent = route.calls[0].request
    assert sent.headers["content-type"].startswith("multipart/form-data")
    assert b'name="file"; filename="bottle.jpg"' in sent.content
    assert b"Content-Type: image/jpeg" in sent.content
    assert b"JPEG!" in sent.content
    assert result.structured_content == {"file": stored}
    assert "https://api.test/files/f-1/bottle.jpg" in result.content[0].text


@pytest.mark.parametrize(
    ("content_base64", "message"),
    [
        pytest.param("not base64 at all!", "did not arrive whole", id="garbled"),
        pytest.param("", "is empty", id="empty"),
        pytest.param(
            base64.b64encode(b"x" * (15 * 1024 * 1024 + 1)).decode(),
            "the studio takes up to 15 MB",
            id="too-large",
        ),
    ],
)
def test_upload_refuses_a_photo_it_cannot_store(
    env_pointing_at_fake_api: None, content_base64: str, message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        _call("sellerclaw_media_upload_image", {"filename": "photo.jpg", "content_base64": content_base64})


@respx.mock
def test_upload_refused_by_the_files_api_reaches_the_card_in_its_words(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.post(f"{fake_api_url}/agent/files/upload-for-user").mock(
        return_value=httpx.Response(
            413, json={"detail": {"code": "storage_quota_exceeded", "message": "Your file storage is full."}}
        )
    )

    photo = {"filename": "photo.jpg", "content_base64": base64.b64encode(b"x").decode()}
    with pytest.raises(ToolError, match="storage is full"):
        _call("sellerclaw_media_upload_image", photo)


@respx.mock
def test_make_default_is_the_owners_press_sent_as_it_was_made(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    default = {"id": "veo-3.1-lite", "name": "Veo 3.1 Lite", "is_default": True}
    models = {"tasks": [{"task": "video", "models": [default]}]}
    route = respx.put(f"{fake_api_url}/agent/media/models/video/default").mock(
        return_value=httpx.Response(200, json=models)
    )

    result = _call("sellerclaw_media_set_default", {"task": "video", "model": "veo-3.1-lite"})

    assert route.calls[0].request.content == b'{"model":"veo-3.1-lite"}'
    assert result.structured_content == {"models": models, "draft": {"task": "video", "model": "veo-3.1-lite"}}


@respx.mock
def test_our_own_agent_being_refused_reaches_the_card_in_the_clouds_words(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.put(f"{fake_api_url}/agent/media/models/image/default").mock(
        return_value=httpx.Response(
            403,
            json={
                "detail": {
                    "code": "owner_present_only",
                    "message": "The default media model is the owner's choice.",
                }
            },
        )
    )

    with pytest.raises(ToolError, match="owner's choice"):
        _call("sellerclaw_media_set_default", {"task": "image", "model": "recraft-v3"})


def test_finished_media_is_told_with_its_links_and_what_is_left_with_how_to_wait() -> None:
    summary = mcp_apps._summarize_media(
        {
            "jobs": [
                {"id": "a", "kind": "image", "status": "succeeded", "result_url": "https://api.test/a.png"},
                {"id": "b", "kind": "video", "status": "failed", "error": "Provider refused the prompt"},
                {"id": "c", "kind": "video", "status": "running"},
            ],
            "asked": ["a", "b", "c"],
        }
    )

    assert "Ready: image https://api.test/a.png." in summary
    assert "The video failed: Provider refused the prompt." in summary
    assert "1 job still working (a video one to three minutes)" in summary
    assert "end your turn" in summary
    assert "wait_seconds 25" in summary


def test_jobs_that_are_not_the_accounts_are_counted_not_invented() -> None:
    summary = mcp_apps._summarize_media(
        {"jobs": [{"id": "a", "kind": "image", "status": "queued"}], "asked": ["a", "b"]}
    )

    assert "1 job asked for is not this account's." in summary
    assert "Ready" not in summary


def test_the_library_is_told_by_its_counts_and_newest_links() -> None:
    files = [_file(f"p{n}.png", f"2026-09-2{n}T10:00:00Z") for n in range(7)]

    summary = mcp_apps._summarize_media(
        {"library": {"files": files, "totals": {"image": 7, "video": 0}}, "filters": {"query": "p"}}
    )

    assert summary.startswith("The library matching “p”: 7 images, newest first.")
    assert "p4.png https://api.test/agent/files/f-p4.png/p4.png" in summary
    assert "p5.png" not in summary
    assert "0 video" not in summary
    assert "Older ones follow" not in summary


def test_a_later_library_page_is_told_as_older_files_and_where_the_next_starts() -> None:
    summary = mcp_apps._summarize_media(
        {"library": {"files": [_file("old.png", "2026-08-01T10:00:00Z")], "totals": {}, "offset": 24, "next": 25}}
    )

    assert summary.startswith(
        "Older files in the library, from number 25, newest first: "
        "old.png https://api.test/agent/files/f-old.png/old.png."
    )
    assert "Older ones follow from offset 25." in summary


@pytest.mark.parametrize(
    ("arguments", "path", "body"),
    [
        pytest.param(
            {
                "task": "image",
                "prompt": " a mug on a desk ",
                "model": "nano-banana-2",
                "params": {"aspect_ratio": "4:5"},
            },
            "/agent/media/image-jobs",
            {"images": [{"prompt": "a mug on a desk", "model": "nano-banana-2", "params": {"aspect_ratio": "4:5"}}]},
            id="image",
        ),
        pytest.param(
            {
                "task": "image_edit",
                "prompt": "the bottle on the counter",
                "model": "gpt-image-2",
                "photos": ["https://api.test/bottle.png", "https://api.test/counter.png", "https://api.test/bottle.png"],
            },
            "/agent/media/image-jobs",
            {
                "images": [
                    {
                        "prompt": "the bottle on the counter",
                        "model": "gpt-image-2",
                        "reference_urls": ["https://api.test/bottle.png", "https://api.test/counter.png"],
                    }
                ]
            },
            id="image-from-photos-in-order",
        ),
        pytest.param(
            {"task": "video", "prompt": "waves", "model": "veo-3.1-lite", "params": {"duration_seconds": "4"}},
            "/agent/media/video-jobs",
            {"prompt": "waves", "model": "veo-3.1-lite", "params": {"duration_seconds": "4"}},
            id="video",
        ),
        pytest.param(
            {
                "task": "video_from_image",
                "prompt": "turn",
                "model": "runway-gen4-turbo",
                "photos": ["https://api.test/a.png"],
            },
            "/agent/media/video-jobs",
            {"prompt": "turn", "model": "runway-gen4-turbo", "reference_image_url": "https://api.test/a.png"},
            id="video-from-a-photo",
        ),
        pytest.param(
            {"task": "image", "prompt": "a mug", "model": "nano-banana-2", "count": 3},
            "/agent/media/image-jobs",
            {"images": [{"prompt": "a mug", "model": "nano-banana-2"}] * 3},
            id="three-versions-of-an-image-in-one-call",
        ),
        pytest.param(
            {"task": "video", "prompt": "waves", "model": "veo-3.1-lite", "count": 2},
            "/agent/media/video-jobs",
            {"prompt": "waves", "model": "veo-3.1-lite", "count": 2},
            id="two-versions-of-a-video",
        ),
        pytest.param(
            {"task": "music", "prompt": " calm guitar ", "model": "elevenlabs-music",
             "params": {"duration_seconds": 45, "instrumental": False}},
            "/agent/media/music-jobs",
            {"prompt": "calm guitar", "model": "elevenlabs-music", "seconds": 45, "instrumental": False},
            id="music-with-its-length-and-vocals",
        ),
        pytest.param(
            {"task": "music", "prompt": "calm guitar", "model": "lyria-2", "params": {"duration_seconds": 30}},
            "/agent/media/music-jobs",
            {"prompt": "calm guitar", "model": "lyria-2", "seconds": 30},
            id="music-from-a-model-that-does-not-sing",
        ),
    ],
)
@respx.mock
def test_the_studio_press_queues_what_the_card_shows_and_hands_back_the_job(
    env_pointing_at_fake_api: None,
    fake_api_url: str,
    arguments: dict[str, Any],
    path: str,
    body: dict[str, Any],
) -> None:
    started = respx.post(f"{fake_api_url}{path}").mock(
        return_value=httpx.Response(
            200, json={"status": "queued", "count": 1, "job_ids": [JOB_A], "delivery": "caller", "note": "n"}
        )
    )
    job = {"id": JOB_A, "kind": "image", "status": "queued", "prompt": "p", "model": arguments["model"]}
    read = respx.get(f"{fake_api_url}/agent/media/jobs").mock(return_value=httpx.Response(200, json={"jobs": [job]}))

    result = _call("sellerclaw_media_generate", arguments)

    assert json.loads(started.calls[0].request.content) == body
    assert read.calls[0].request.url.params.get_list("id") == [JOB_A]
    assert result.structured_content == {"jobs": [job], "asked": [JOB_A]}


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param(
            {"task": "image_edit", "prompt": "x", "model": "m"},
            "image_edit is made from 1 to 6 photos; got 0",
            id="edit-without-photos",
        ),
        pytest.param(
            {"task": "video_from_image", "prompt": "x", "model": "m", "photos": ["https://a/1.png", "https://a/2.png"]},
            "video_from_image is made from one photo; got 2",
            id="video-from-two-photos",
        ),
        pytest.param(
            {"task": "image", "prompt": "x", "model": "m", "photos": ["https://a/1.png"]},
            "made without photos",
            id="photos-for-text",
        ),
        pytest.param(
            {"task": "image", "prompt": "  ", "model": "m"}, "Describe what to make first", id="no-description"
        ),
        pytest.param({"task": "audio", "prompt": "x", "model": "m"}, "task is one of", id="unknown-task"),
        pytest.param(
            {"task": "video", "prompt": "x", "model": "m", "count": 4},
            "Make 1 to 3 videos at once; got 4",
            id="four-videos",
        ),
        pytest.param(
            {"task": "image", "prompt": "x", "model": "m", "count": 5},
            "Make 1 to 4 images at once; got 5",
            id="five-images",
        ),
        pytest.param(
            {"task": "image", "prompt": "x", "model": "m", "count": 0},
            "Make 1 to 4 images at once; got 0",
            id="no-images",
        ),
    ],
)
def test_a_studio_press_that_does_not_add_up_is_refused_before_anything_is_spent(
    env_pointing_at_fake_api: None, arguments: dict[str, Any], message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        _call("sellerclaw_media_generate", arguments)


@respx.mock
def test_a_refused_studio_press_reaches_the_card_in_the_servers_words(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.post(f"{fake_api_url}/agent/media/video-jobs").mock(
        return_value=httpx.Response(
            402, json={"detail": {"code": "insufficient_credits", "message": "Not enough credits for this video."}}
        )
    )

    with pytest.raises(ToolError, match="Not enough credits for this video"):
        _call("sellerclaw_media_generate", {"task": "video", "prompt": "waves", "model": "veo-3.1-lite"})


_RELAY = "The owner's free 3-day trial of SellerClaw in their AI assistant ended. Don't retry."
_FOR_OWNER = "Your free trial ended on June 4, 2026 at 14:00 UTC."
_PAUSED = {
    "detail": {
        "code": "assistant_trial_ended",
        "message": _RELAY,
        "owner_message": _FOR_OWNER,
        "action": "Subscribe — $10/month",
        "url": "https://app.example.test/settings/billing?select-plan=starter",
    }
}


@pytest.mark.parametrize(
    ("detail", "on_the_card"),
    [
        pytest.param(_PAUSED["detail"], _FOR_OWNER, id="the-owner-reads-their-own-words"),
        pytest.param(
            {key: value for key, value in _PAUSED["detail"].items() if key != "owner_message"},
            _RELAY,
            id="a-server-without-owner-words-still-draws-the-pause",
        ),
    ],
)
@respx.mock
def test_a_paused_account_gets_the_paywall_on_the_card_instead_of_a_failure(
    env_pointing_at_fake_api: None, fake_api_url: str, detail: dict[str, str], on_the_card: str
) -> None:
    """The card draws the pause with its button; Claude gets the server's words to pass on."""
    respx.get(f"{fake_api_url}/agent/dashboard/summary").mock(
        return_value=httpx.Response(402, json={"detail": detail})
    )

    result = _call("sellerclaw_attention", {})

    assert result.structured_content == {
        "paywall": {
            "code": "assistant_trial_ended",
            "message": on_the_card,
            "label": "Subscribe — $10/month",
            "url": "https://app.example.test/settings/billing?select-plan=starter",
        }
    }
    # Claude relays the version written for it, whatever the card shows.
    assert result.content[0].text == _RELAY


@respx.mock
def test_a_card_action_on_a_paused_account_answers_with_the_paywall_too(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.post(f"{fake_api_url}/agent/media/video-jobs").mock(
        return_value=httpx.Response(402, json=_PAUSED)
    )

    result = _call("sellerclaw_media_generate", {"task": "video", "prompt": "waves", "model": "veo-3.1-lite"})

    assert result.structured_content["paywall"]["code"] == "assistant_trial_ended"


@respx.mock
def test_a_studio_press_that_started_a_job_is_not_reported_as_failed_when_the_read_back_fails(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    """The job is queued and paid for; an error here would invite a second press and a second bill."""
    respx.post(f"{fake_api_url}/agent/media/video-jobs").mock(
        return_value=httpx.Response(
            200, json={"status": "queued", "count": 1, "job_ids": [JOB_A], "delivery": "caller", "note": "n"}
        )
    )
    respx.get(f"{fake_api_url}/agent/media/jobs").mock(return_value=httpx.Response(503, json={"detail": "down"}))

    result = _call("sellerclaw_media_generate", {"task": "video", "prompt": " waves ", "model": "veo-3.1-lite"})

    assert result.structured_content == {
        "jobs": [{"id": JOB_A, "kind": "video", "status": "queued", "prompt": "waves", "model": "veo-3.1-lite"}],
        "asked": [JOB_A],
    }



@respx.mock
def test_a_voice_from_the_studio_is_made_in_the_call_and_handed_back_as_its_job(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    voiced = respx.post(f"{fake_api_url}/agent/media/speech").mock(
        return_value=httpx.Response(
            200,
            json={
                "audio_url": "https://api.test/voice.mp3", "file_id": "f", "filename": "voice.mp3",
                "content_type": "audio/mpeg", "size_bytes": 9, "model": "elevenlabs-multilingual-v2",
                "voice": "Maya", "characters": 6, "job_id": JOB_A,
            },
        )
    )  # fmt: skip
    job = {"id": JOB_A, "kind": "speech", "status": "succeeded", "prompt": "Hello.", "result_url": "https://api.test/voice.mp3"}
    respx.get(f"{fake_api_url}/agent/media/jobs").mock(return_value=httpx.Response(200, json={"jobs": [job]}))

    result = _call(
        "sellerclaw_media_generate",
        {"task": "speech", "prompt": " Hello. ", "model": "elevenlabs-multilingual-v2", "params": {"voice": "Maya"}},
    )

    assert json.loads(voiced.calls[0].request.content) == {
        "text": "Hello.",
        "model": "elevenlabs-multilingual-v2",
        "voice": "Maya",
    }
    assert result.structured_content == {"jobs": [job], "asked": [JOB_A]}
    assert "Ready: speech https://api.test/voice.mp3." in result.content[0].text


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        pytest.param({"task": "speech", "prompt": "  ", "model": "m"}, "Write what to say first", id="no-words"),
        pytest.param(
            {"task": "speech", "prompt": "Hi", "model": "m", "photos": ["https://api.test/a.png"]},
            "takes no photos",
            id="a-voice-from-a-photo",
        ),
        pytest.param(
            {"task": "music", "prompt": "guitar", "model": "lyria-2", "photos": ["https://api.test/a.png"]},
            "takes no photos",
            id="music-from-a-photo",
        ),
    ],
)
def test_a_sound_the_studio_cannot_make_is_refused_before_anything_is_sent(
    env_pointing_at_fake_api: None, arguments: dict[str, Any], message: str
) -> None:
    with pytest.raises(ToolError, match=message):
        _call("sellerclaw_media_generate", arguments)


@respx.mock
def test_the_studio_opens_on_the_owners_files_with_the_named_ones_picked(
    env_pointing_at_fake_api: None, fake_api_url: str
) -> None:
    respx.get(f"{fake_api_url}/agent/media/models").mock(return_value=httpx.Response(200, json={"tasks": []}))
    respx.get(f"{fake_api_url}/agent/files/").mock(return_value=httpx.Response(200, json={"files": [], "total": 0}))

    result = _call(
        "sellerclaw_media_studio",
        {"task": "files", "reference": ["https://api.test/a.jpg", "https://api.test/b.mp4", "https://api.test/a.jpg"]},
    )

    assert result.structured_content["draft"] == {
        "section": "files",
        "files": ["https://api.test/a.jpg", "https://api.test/b.mp4"],
    }
    assert "open on the owner's own files, 2 files picked" in result.content[0].text
    assert "make the finished picture or video from them yourself" in result.content[0].text


def test_the_studio_summary_says_generate_starts_on_the_card() -> None:
    summary = mcp_apps._summarize_media_studio({"models": {"tasks": []}, "draft": {"task": "music"}})

    assert summary.startswith("The media studio is open on music.")
    assert "Generate starts it from the card" in summary
    assert "From my files" in summary
    assert "naming the model, the settings and the photos" not in summary


def test_ask_in_chat_goes_back_onto_the_card_in_the_claude_app_and_runs_in_chatgpt() -> None:
    """The Claude app refuses an assistant that starts a new image itself, never the owner's press."""
    from sellerclaw_cli import chatgpt

    payload = {"models": {"tasks": []}, "draft": {"task": "image"}}

    runners = mcp_apps._summarize_media_studio(payload)
    in_chatgpt = mcp_apps._summarize_media_studio(payload, chatgpt.card_wording())

    assert (
        "Ask in chat reaches you as a message from them: improve the request and run it — in the Claude "
        "app, by opening the studio again with your prompt and their settings for their Generate press, "
        "since that app refuses an assistant that starts a new image, video or piece of music itself."
    ) in runners
    assert "Ask in chat reaches you as a message from them: improve the request and run it." in in_chatgpt
    assert "Claude" not in in_chatgpt


def test_a_finished_edit_dub_and_draft_are_told_with_what_came_with_them() -> None:
    summary = mcp_apps._summarize_media(
        {
            "jobs": [
                {
                    "id": "e", "kind": "video_edit", "status": "succeeded", "result_url": "https://api.test/e.mp4",
                    "storyboard_url": "https://api.test/e.jpg", "checks": ["Scene 2 stops at 0:08.4."],
                },
                {
                    "id": "d", "kind": "dub", "status": "succeeded", "result_url": "https://api.test/d.mp4",
                    "subtitles_url": "https://api.test/d.srt",
                },
                {
                    "id": "p", "kind": "dub_prepare", "status": "succeeded", "result_url": "https://api.test/p.mp3",
                    "draft": {
                        "draft_id": "dr-1", "target_language": "de",
                        "speakers": [{"id": "A", "voice": "Maya", "voice_name": "Maya"}],
                        "phrases": [{"index": 0, "overflow_seconds": 0}, {"index": 1, "overflow_seconds": 1.2}],
                    },
                },
                {"id": "m", "kind": "music", "status": "running"},
            ],
            "asked": ["e", "d", "p", "m"],
        }
    )  # fmt: skip

    assert (
        "video_edit https://api.test/e.mp4 (frames https://api.test/e.jpg) — adjusted while editing: "
        "Scene 2 stops at 0:08.4." in summary
    )
    assert "dub https://api.test/d.mp4 (subtitles https://api.test/d.srt)" in summary
    assert "dub draft dr-1 into de: 2 phrases, voices A: Maya; phrases 1 run past their place." in summary
    assert "1 job still working (music about a minute)" in summary


def test_the_library_counts_its_sounds() -> None:
    summary = mcp_apps._summarize_media(
        {
            "library": {
                "files": [{"filename": "jingle.mp3", "download_url": "https://api.test/j.mp3"}],
                "totals": {"image": 2, "audio": 1},
            }
        }
    )

    assert "The library: 2 images and 1 sound, newest first." in summary
