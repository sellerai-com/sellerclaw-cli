"""The ChatGPT surface: one tool per action, generalised across platforms, served at /chatgpt/mcp."""

from __future__ import annotations

import asyncio
import base64
import json
import re
from typing import Any

import httpx
import jsonschema
import pytest
import respx
from pydantic import BaseModel

import sellerclaw_cli.cli  # noqa: F401 — registers every command group
from sellerclaw_cli import chatgpt, mcp_apps, mcp_usage
from sellerclaw_cli._command_group import positionals_of
from sellerclaw_cli._errors import UserInputError
from sellerclaw_cli.chatgpt import ACTIONS, _action, _answers, research
from sellerclaw_cli.chatgpt._action import Action
from sellerclaw_cli.mcp_server import (
    _client_for_tool,
    _import_mcp_server,
    _reads,
    _resolve,
    build_chatgpt_http_server,
    create_http_app,
)

pytestmark = pytest.mark.unit

ISSUER = "https://api.sellerclaw.test"
RESOURCE = "https://mcp.sellerclaw.test"
STORE_ID = "11111111-1111-4111-8111-111111111111"
ORDER_ID = "22222222-2222-4222-8222-222222222222"
BY_NAME = {a.name: a for a in ACTIONS}
#: What the platforms behind the shared order address take to ship an order.
_SHARED_SHAPE = {
    "tracking": {"number": "1Z9", "company": "UPS"},
    "line_items": [{"remote_line_item_id": "L1", "quantity": 1}],
}
CARD_TOOLS = frozenset(
    {
        "sellerclaw_attention", "sellerclaw_store_summary", "sellerclaw_orders", "sellerclaw_listings",
        "sellerclaw_products", "sellerclaw_ads", "sellerclaw_connections", "sellerclaw_billing",
        "sellerclaw_approval", "sellerclaw_media", "sellerclaw_media_studio",
    }
)
#: Words that only mean something to someone holding the CLI or the read/write runners.
_RUNNER_WORDS = re.compile(
    r"sellerclaw_(read|write|describe|groups|guide|run)|\bCLI\b|--[a-z]|Changes nothing|sellerclaw auth"
)
#: Platforms SellerClaw no longer lets an owner connect; research may still look at them.
_RETIRED = re.compile(r"Etsy|TikTok Shop|tiktok_shop|etsy", re.IGNORECASE)


def _texts(action: Action) -> list[str]:
    return [action.description, action.title, *(p.description for p in action.params)]


@pytest.fixture
def env_pointing_at_fake_api(monkeypatch: pytest.MonkeyPatch, fake_api_url: str, fake_token: str) -> None:
    monkeypatch.setenv("SELLERCLAW_API_URL", fake_api_url)
    monkeypatch.setenv("SELLERCLAW_TOKEN", fake_token)


def _store_is(fake_api_url: str, platform: str) -> None:
    respx.get(f"{fake_api_url}/agent/sales-channels/{STORE_ID}").mock(
        return_value=httpx.Response(200, json={"id": STORE_ID, "platform": platform})
    )


def _sent(route: respx.Route) -> Any:
    return json.loads(route.calls.last.request.content)


# --------------------------------------------------------------------------- the set of tools


def test_the_surface_has_one_tool_per_action_and_the_cards() -> None:
    server = build_chatgpt_http_server(issuer_url=ISSUER, resource_url=RESOURCE, api_url=ISSUER)
    tools = asyncio.run(server.list_tools())
    visible = {
        t.name for t in tools if "model" in ((t.meta or {}).get("ui") or {}).get("visibility", ["model"])
    }

    assert len(ACTIONS) == 128
    assert visible == {a.name for a in ACTIONS} | CARD_TOOLS
    assert asyncio.run(server.list_prompts()) == []


def test_action_names_are_unique_short_and_never_a_card_s() -> None:
    names = [a.name for a in ACTIONS]

    assert len(names) == len(set(names))
    assert all(re.fullmatch(r"[a-z][a-z_]{2,63}", n) and not n.startswith("sellerclaw_") for n in names)
    assert not set(names) & set(mcp_apps.tool_names())


@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: a.name)
def test_every_text_the_model_reads_is_free_of_runner_and_cli_words(action: Action) -> None:
    for text in _texts(action):
        assert text.strip()
        assert not _RUNNER_WORDS.search(text), text


@pytest.mark.parametrize(
    "action", [a for a in ACTIONS if a not in research.ACTIONS], ids=lambda a: a.name
)
def test_platforms_no_longer_connectable_are_only_named_by_research(action: Action) -> None:
    for text in _texts(action):
        assert not _RETIRED.search(text), text


@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: a.name)
def test_every_schema_is_valid_and_flat(action: Action) -> None:
    schema = action.input_schema()

    jsonschema.Draft202012Validator.check_schema(schema)
    assert set(schema["properties"]) == {p.name for p in action.params}
    assert set(schema["required"]) <= set(schema["properties"])
    for param in action.params:
        assert not param.name.startswith("_")
        assert not callable(getattr(BaseModel, param.name, None)), param.name


def test_every_tool_says_all_three_hints_explicitly() -> None:
    server = build_chatgpt_http_server(issuer_url=ISSUER, resource_url=RESOURCE, api_url=ISSUER)
    for tool in asyncio.run(server.list_tools()):
        if tool.name in BY_NAME:
            hints = tool.annotations
            assert hints is not None
            assert isinstance(hints.read_only_hint, bool)
            assert isinstance(hints.destructive_hint, bool)
            assert isinstance(hints.open_world_hint, bool)
            assert tool.input_schema == BY_NAME[tool.name].input_schema()


@pytest.mark.parametrize("action", [a for a in ACTIONS if a.target], ids=lambda a: a.name)
def test_a_single_command_action_fits_its_command(action: Action) -> None:
    """Every parameter lands on a real path argument, flag or body field, and the hints match."""
    assert action.target is not None
    _, cmd = _resolve(*action.target)
    path = [p.command_key for p in action.params if p.to == "path"]
    flags = {p.command_key for p in action.params if p.to == "flag"}
    body = {p.command_key for p in action.params if p.to == "body"}

    assert sorted(path) == sorted(positionals_of(cmd.path))
    assert flags <= {f.name for f in cmd.flags}
    if cmd.body and not cmd.body_freeform:
        assert body <= {b.name for b in cmd.body}
    assert action.read_only == _reads(cmd)


#: The only writes that merely add something — a draft, a product, a file, a remembered choice — or
#: hide what the owner can bring back. Every other write overwrites, deletes, cancels, spends the
#: owner's money, changes what buyers see or sets an approved change going, and says so: OpenAI's
#: review reads a write that does any of that without the destructive hint as a false label.
_ADDS_ONLY = frozenset(
    {
        "create_draft_listings", "create_products", "add_supplier_product", "confirm_category",
        "set_listing_problems_hidden", "refresh_store_listings", "generate_image", "generate_images",
        "edit_image", "generate_video", "save_file_from_url", "save_attached_files", "edit_video",
        "render_video_from_page", "render_picture_from_page", "generate_speech", "generate_music",
        "voice_over_video", "dub_video",
    }
)


def test_every_write_but_the_purely_additive_ones_is_destructive() -> None:
    gentle = {a.name for a in ACTIONS if not a.read_only and not a.destructive}

    assert gentle == _ADDS_ONLY


def test_cards_name_this_surface_s_tools_instead_of_commands() -> None:
    wording = chatgpt.card_wording()

    assert set(wording.descriptions) >= {"sellerclaw_listings", "sellerclaw_orders", "sellerclaw_ads"}
    for text in [*wording.descriptions.values(), wording.close_in_words, wording.read_media_job]:
        assert "command" not in text
    assert "answer_action_request" in mcp_apps._summarize_approval({"request": {"title": "x"}}, wording)


def test_the_upload_button_names_only_what_this_surface_has() -> None:
    """The runners' wording sends a file from the computer to a one-time link; ChatGPT has neither
    that command nor a terminal to send it from."""
    upload = chatgpt.card_wording().descriptions["sellerclaw_media_upload_image"]

    assert "never call it yourself" in upload
    assert "save_file_from_url" in upload
    assert "`files" not in upload


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
@pytest.mark.parametrize(
    ("wording", "ending", "never", "handed_over"),
    [
        pytest.param(
            chatgpt.card_wording(),
            chatgpt._CARD_SHOWN,
            mcp_apps._SHOWN_TO_THE_OWNER,
            {
                "billing": {
                    "in_app_offers": False,
                    "balance": {"subscription_state": "no_plan"},
                    "usage": {"categories": []},
                }
            },
            id="chatgpt-is-told-the-owner-sees-it-and-asked-for-a-takeaway",
        ),
        pytest.param(
            mcp_apps.RUNNER_WORDING,
            mcp_apps._SHOWN_TO_THE_OWNER,
            chatgpt._CARD_SHOWN,
            {"billing": {"balance": {"subscription_state": "no_plan"}, "usage": {"categories": []}}},
            id="clients-that-may-draw-no-card-keep-the-conditional",
        ),
    ],
)
def test_a_card_s_summary_ends_with_what_this_surface_says_about_the_card(
    fake_api_url: str, wording: mcp_apps.CardWording, ending: str, never: str, handed_over: dict[str, Any]
) -> None:
    overview = {"balance": {"subscription_state": "no_plan"}, "usage": {"categories": []}}
    respx.get(f"{fake_api_url}/agent/billing/overview").mock(return_value=httpx.Response(200, json=overview))
    server = _import_mcp_server()("t", extensions=[mcp_apps.build_extension(_client_for_tool, wording)])

    result = asyncio.run(server.call_tool("sellerclaw_billing", {}))

    text = result.content[0].text
    assert text.endswith(ending)
    assert never not in text
    assert result.structured_content == handed_over


def test_the_rule_about_cards_is_in_the_part_of_the_instructions_chatgpt_weighs_most() -> None:
    assert chatgpt.INSTRUCTIONS.index("do not repeat its rows or figures") < 512


# --------------------------------------------------------------------------- running them


@respx.mock
@pytest.mark.parametrize(
    ("platform", "path", "body"),
    [
        pytest.param(
            "shopify",
            f"/agent/stores/{STORE_ID}/orders/1001/fulfillments",
            _SHARED_SHAPE,
            id="shopify-shared-address-and-tracking-object",
        ),
        pytest.param(
            "woocommerce",
            f"/agent/stores/{STORE_ID}/orders/1001/fulfillments",
            _SHARED_SHAPE,
            id="woocommerce-shared-address",
        ),
        pytest.param(
            "ebay",
            f"/agent/ebay/stores/{STORE_ID}/orders/1001/fulfillments",
            {"carrier": "UPS", "tracking_number": "1Z9", "line_items": [{"lineItemId": "L1", "quantity": 1}]},
            id="ebay-own-address-and-fields",
        ),
        pytest.param(
            "amazon",
            f"/agent/amazon/stores/{STORE_ID}/orders/1001/fulfillments",
            {"carrier": "UPS", "tracking_number": "1Z9", "line_items": [{"orderItemId": "L1", "quantity": 1}]},
            id="amazon-own-address-and-fields",
        ),
    ],
)
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_ship_order_speaks_each_platform_s_own_shape(
    fake_api_url: str, platform: str, path: str, body: dict[str, Any]
) -> None:
    _store_is(fake_api_url, platform)
    route = respx.post(f"{fake_api_url}{path}").mock(return_value=httpx.Response(200, json={"ok": True}))

    BY_NAME["ship_order"].run(
        {
            "store_id": STORE_ID, "order_id": "1001", "tracking_number": "1Z9", "carrier": "UPS",
            "line_items": [{"line_item_id": "L1", "quantity": 1}],
        }
    )

    assert _sent(route) == body


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_ship_order_on_ebay_turns_our_order_id_into_ebay_s(fake_api_url: str) -> None:
    _store_is(fake_api_url, "ebay")
    respx.get(f"{fake_api_url}/agent/orders/{ORDER_ID}").mock(
        return_value=httpx.Response(200, json={"id": ORDER_ID, "remote_order_id": "14-15000-75039"})
    )
    route = respx.post(f"{fake_api_url}/agent/ebay/stores/{STORE_ID}/orders/14-15000-75039/fulfillments").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )

    BY_NAME["ship_order"].run(
        {"store_id": STORE_ID, "order_id": ORDER_ID, "tracking_number": "1Z9", "carrier": "UPS"}
    )

    assert route.called


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_ship_order_on_ebay_without_a_carrier_is_refused_before_anything_is_sent(fake_api_url: str) -> None:
    _store_is(fake_api_url, "ebay")
    route = respx.post(url__regex=r".*/fulfillments$")

    with pytest.raises(UserInputError, match="carrier"):
        BY_NAME["ship_order"].run({"store_id": STORE_ID, "order_id": "1001", "tracking_number": "1Z9"})
    assert not route.called


@respx.mock
@pytest.mark.parametrize(
    ("action", "platform", "values"),
    [
        pytest.param("cancel_order", "ebay", {"order_id": "1001"}, id="cancel-on-ebay"),
        pytest.param("list_store_policies", "shopify", {}, id="policies-on-shopify"),
        pytest.param("list_store_locations", "sellercart", {}, id="locations-on-sellercart"),
        pytest.param("ship_order", "sellercart", {"order_id": "1", "tracking_number": "1"}, id="ship-on-sellercart"),
    ],
)
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_a_platform_without_the_action_is_refused_naming_the_ones_with_it(
    fake_api_url: str, action: str, platform: str, values: dict[str, Any]
) -> None:
    _store_is(fake_api_url, platform)

    with pytest.raises(UserInputError, match="is not available for") as refused:
        BY_NAME[action].run({"store_id": STORE_ID, **values})
    assert not _RETIRED.search(refused.value.message)
    assert len(respx.calls) == 1  # only the platform lookup


@respx.mock
@pytest.mark.parametrize(("action", "kind"), [("publish_listings", "publish"), ("withdraw_listings", "withdraw")])
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_publish_and_withdraw_are_one_bulk_job_of_their_kind(fake_api_url: str, action: str, kind: str) -> None:
    route = respx.post(f"{fake_api_url}/agent/stores/{STORE_ID}/bulk-listing-jobs").mock(
        return_value=httpx.Response(202, json={"id": "job-1", "status": "queued"})
    )

    answer = BY_NAME[action].run({"store_id": STORE_ID, "listing_ids": ["L1"]})

    assert _sent(route) == {"listing_ids": ["L1"], "kind": kind}
    assert f'get_listing_job(store_id="{STORE_ID}", job_id="job-1")' in answer["note"]
    assert "sellerclaw_" not in answer["note"]


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_a_change_waiting_on_the_owner_points_at_the_card_and_this_surface_s_answer_tool(
    fake_api_url: str,
) -> None:
    respx.patch(f"{fake_api_url}/agent/sales-channels/{STORE_ID}").mock(
        return_value=httpx.Response(202, json={"status": "pending_approval", "action_request_id": "R1"})
    )

    answer = BY_NAME["propose_store_markup"].run({"store_id": STORE_ID, "markup_percent": 30})

    assert 'sellerclaw_approval(request="R1")' in answer["note"]
    assert 'answer_action_request(request_id="R1"' in answer["note"]
    assert "sellerclaw_write" not in answer["note"]


@respx.mock
@pytest.mark.parametrize(
    ("values", "body"),
    [
        pytest.param(
            {"reorder_lead_time_days": 9, "target_market": "US"},
            {"reorder_lead_time_days": 9, "target_market": "US"},
            id="several-settings-one-change",
        ),
        pytest.param(
            {"remove_listing_quantity_cap": True}, {"listing_quantity_cap": None}, id="removing-the-cap-sends-null"
        ),
        pytest.param({"shipping_included_in_price": False}, {"shipping_included_in_price": False}, id="false-is-sent"),
    ],
)
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_update_store_settings_sends_only_what_was_asked(
    fake_api_url: str, values: dict[str, Any], body: dict[str, Any]
) -> None:
    route = respx.patch(f"{fake_api_url}/agent/sales-channels/{STORE_ID}").mock(
        return_value=httpx.Response(200, json={"id": STORE_ID})
    )

    BY_NAME["update_store_settings"].run({"store_id": STORE_ID, **values})

    assert _sent(route) == body


def test_update_store_settings_with_nothing_to_change_is_refused() -> None:
    with pytest.raises(UserInputError, match="at least one setting"):
        BY_NAME["update_store_settings"].run({"store_id": STORE_ID})


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_a_platform_s_command_gets_only_the_fields_it_takes(fake_api_url: str) -> None:
    _store_is(fake_api_url, "woocommerce")
    route = respx.get(f"{fake_api_url}/agent/stores/{STORE_ID}/reviews").mock(
        return_value=httpx.Response(200, json={"items": []})
    )

    BY_NAME["list_reviews"].run({"store_id": STORE_ID, "days": 7, "limit": 5})

    assert dict(route.calls.last.request.url.params) == {"limit": "5"}


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_queued_media_points_at_the_card_not_at_a_command(fake_api_url: str) -> None:
    respx.post(f"{fake_api_url}/agent/media/image-jobs").mock(
        return_value=httpx.Response(
            202, json={"jobs": [{"id": "j1"}], "note": "read it with `job-status <job_id> --wait-seconds 25`"}
        )
    )

    answer = BY_NAME["generate_images"].run({"images": [{"prompt": "a mug"}]})

    assert "sellerclaw_media" in answer["note"]
    assert "job-status" not in answer["note"]


# --------------------------------------------------------------------------- media production

_QUEUED_EDIT = {"status": "queued", "count": 1, "job_ids": ["j1"], "delivery": "caller",
                "note": "Read the job with `media job-status`, passing wait_seconds (up to 25)."}
_EDIT_PROBLEMS = {"dry_run": True, "ok": False, "total_seconds": 0, "scenes": [],
                  "problems": [{"path": "scenes[0].shots[0].end", "message": "past the clip's end"}],
                  "warnings": [], "note": "Fix every problem listed (each names its place in the body)."}


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
@pytest.mark.parametrize(
    ("answered", "note_has", "note_lacks"),
    [
        pytest.param(_QUEUED_EDIT, "sellerclaw_media", "job-status", id="a-queued-edit-points-at-the-card"),
        pytest.param(_EDIT_PROBLEMS, "Fix every problem", "sellerclaw_media", id="a-dry-run-keeps-what-to-fix"),
    ],
)
def test_edit_video_answers_point_at_the_card_but_a_dry_run_keeps_its_own_note(
    fake_api_url: str, answered: dict[str, Any], note_has: str, note_lacks: str
) -> None:
    route = respx.post(f"{fake_api_url}/agent/media/edit-video-jobs").mock(
        return_value=httpx.Response(202, json=answered)
    )
    scenes = [{"shots": [{"video_url": "https://files.test/c.mp4", "end": 3}], "say": "Warm light."}]

    answer = BY_NAME["edit_video"].run({"scenes": scenes, "frame": "9:16", "voice": "Maya", "dry_run": True})

    assert _sent(route) == {"scenes": scenes, "frame": "9:16", "voice": "Maya", "dry_run": True}
    assert note_has in answer["note"]
    assert note_lacks not in answer["note"]


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
@pytest.mark.parametrize(
    ("values", "method", "path", "body", "note_has"),
    [
        pytest.param(
            {"step": "prepare", "video_url": "https://files.test/v.mp4", "target_language": "de",
             "voice_model": "elevenlabs-multilingual-v2"},
            "POST", "/agent/media/dub-drafts",
            {"video_url": "https://files.test/v.mp4", "target_language": "de", "model": "elevenlabs-multilingual-v2"},
            "dub only after that yes",
            id="prepare-makes-a-draft-and-waits-for-the-owner",
        ),
        pytest.param(
            {"step": "revise", "draft_id": "D1", "phrases": [{"index": 1, "text": "Und ich bin Anna."}],
             "voices": {"A": "Vincent"}},
            "POST", "/agent/media/dub-drafts/D1/revisions",
            {"phrases": [{"index": 1, "text": "Und ich bin Anna."}], "voices": {"A": "Vincent"}},
            "dub only after that yes",
            id="revise-makes-a-new-draft-of-that-one",
        ),
        pytest.param(
            {"step": "dub", "draft_id": "D1", "lipsync_model": "sync-lipsync-2-pro"},
            "POST", "/agent/media/dub-jobs",
            {"draft_id": "D1", "model": "sync-lipsync-2-pro"},
            "sellerclaw_media",
            id="dub-runs-the-draft-with-its-lip-sync-model",
        ),
    ],
)
def test_dub_video_runs_the_step_it_names(
    fake_api_url: str, values: dict[str, Any], method: str, path: str, body: dict[str, Any], note_has: str
) -> None:
    route = respx.route(method=method, url=f"{fake_api_url}{path}").mock(
        return_value=httpx.Response(202, json={**_QUEUED_EDIT, "job_ids": ["d1"]})
    )

    answer = BY_NAME["dub_video"].run(values)

    assert _sent(route) == body
    assert note_has in answer["note"]
    assert "job-status" not in answer["note"]


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
@pytest.mark.parametrize(
    ("values", "refusal"),
    [
        pytest.param(
            {"step": "prepare", "video_url": "https://files.test/v.mp4"},
            "step prepare needs target_language", id="prepare-without-a-language",
        ),
        pytest.param({"step": "dub"}, "step dub needs draft_id", id="dub-without-a-draft"),
        pytest.param(
            {"step": "revise", "draft_id": "D1"}, "step revise needs phrases or voices", id="revise-with-no-change",
        ),
        pytest.param(
            {"step": "dub", "draft_id": "D1", "phrases": [{"index": 0, "text": "Hallo"}]},
            "step dub does not take phrases", id="a-change-sent-with-the-dub",
        ),
        pytest.param(
            {"step": "prepare", "video_url": "https://files.test/v.mp4", "target_language": "de",
             "lipsync_model": "sync-lipsync-2-pro"},
            "step prepare does not take lipsync_model", id="the-lip-sync-model-before-there-is-a-draft",
        ),
    ],
)
def test_dub_video_refuses_a_step_it_cannot_run_before_anything_is_sent(
    fake_api_url: str, values: dict[str, Any], refusal: str
) -> None:
    route = respx.route(host="api.test.sellerclaw.ai").mock(return_value=httpx.Response(202, json=_QUEUED_EDIT))

    with pytest.raises(UserInputError, match=re.escape(refusal)):
        BY_NAME["dub_video"].run(values)

    assert not route.called


def test_attached_files_are_declared_the_way_chatgpt_hands_them_over() -> None:
    """ChatGPT's scan refuses a file input that is not listed in openai/fileParams or that leaves out the
    object's fields: download_url and file_id required, mime_type and file_name declared."""
    server = build_chatgpt_http_server(issuer_url=ISSUER, resource_url=RESOURCE, api_url=ISSUER)
    tool = next(t for t in asyncio.run(server.list_tools()) if t.name == "save_attached_files")
    item = tool.input_schema["properties"]["files"]["items"]

    assert (tool.meta or {}).get("openai/fileParams") == ["files"]
    assert tool.input_schema["required"] == ["files"]
    assert item["type"] == "object"
    assert set(item["properties"]) == {"download_url", "file_id", "mime_type", "file_name"}
    assert item["required"] == ["download_url", "file_id"]


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_attached_files_land_in_the_owner_s_files_under_their_own_names(fake_api_url: str) -> None:
    stored = [
        {"file_id": "f1", "filename": "lamp.mp4", "content_type": "video/mp4", "size_bytes": 9,
         "download_url": "https://files.test/f1/lamp.mp4"},
        {"file_id": "f2", "filename": "file", "content_type": "image/png", "size_bytes": 9,
         "download_url": "https://files.test/f2/file"},
    ]
    route = respx.post(f"{fake_api_url}/agent/files/from-url").mock(
        side_effect=[httpx.Response(201, json=row) for row in stored]
    )
    files = [
        {"download_url": "https://files.oai.test/1", "file_id": "file_1", "mime_type": "video/mp4",
         "file_name": "lamp.mp4"},
        {"download_url": "https://files.oai.test/2", "file_id": "file_2"},
    ]

    answer = BY_NAME["save_attached_files"].run({"files": files})

    assert [json.loads(call.request.content) for call in route.calls] == [
        {"url": "https://files.oai.test/1", "filename": "lamp.mp4"},
        {"url": "https://files.oai.test/2"},
    ]
    assert answer == {"files": stored}


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_the_file_object_chatgpt_fills_in_passes_the_server_s_argument_check(fake_api_url: str) -> None:
    route = respx.post(f"{fake_api_url}/agent/files/from-url").mock(
        return_value=httpx.Response(201, json={"file_id": "f1", "download_url": "https://files.test/f1/a.png"})
    )
    server = build_chatgpt_http_server(issuer_url=ISSUER, resource_url=RESOURCE, api_url=ISSUER)
    files = [{"download_url": "https://files.oai.test/1", "file_id": "file_1", "file_name": "a.png"}]

    result = asyncio.run(server.call_tool("save_attached_files", {"files": files}))

    assert json.loads(route.calls.last.request.content) == {"url": "https://files.oai.test/1", "filename": "a.png"}
    assert "files.test/f1/a.png" in " ".join(block.text for block in result.content if block.type == "text")


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_a_bare_file_id_gets_our_sentence_rather_than_the_sdk_s_type_error() -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    route = respx.route(host="api.test.sellerclaw.ai").mock(return_value=httpx.Response(201, json={}))
    server = build_chatgpt_http_server(issuer_url=ISSUER, resource_url=RESOURCE, api_url=ISSUER)

    with pytest.raises(ToolError, match="came without a download link"):
        asyncio.run(server.call_tool("save_attached_files", {"files": ["file_1"]}))

    assert not route.called


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_an_attached_file_the_library_refuses_is_named_beside_the_ones_saved(fake_api_url: str) -> None:
    saved = {"file_id": "f1", "filename": "a.png", "content_type": "image/png", "size_bytes": 9,
             "download_url": "https://files.test/f1/a.png"}
    respx.post(f"{fake_api_url}/agent/files/from-url").mock(
        side_effect=[
            httpx.Response(201, json=saved),
            httpx.Response(413, json={"detail": {"code": "file_too_large", "message": "The file is over 100 MB."}}),
        ]
    )
    files = [
        {"download_url": "https://files.oai.test/1", "file_id": "file_1", "file_name": "a.png"},
        {"download_url": "https://files.oai.test/2", "file_id": "file_2", "file_name": "long.mov"},
    ]

    answer = BY_NAME["save_attached_files"].run({"files": files})

    assert answer["files"] == [saved]
    assert [row["file_name"] for row in answer["refused"]] == ["long.mov"]
    assert "100 MB" in answer["refused"][0]["error"]


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
@pytest.mark.parametrize(
    ("files", "refusal"),
    [
        pytest.param([], "Attach the files in this chat first", id="nothing-attached"),
        pytest.param(
            [{"download_url": "https://files.oai.test/1", "file_id": "file_1"},
             {"file_id": "file_2", "file_name": "clip.mov"}],
            "The file clip.mov came without a download link",
            id="a-mobile-attachment-without-its-link-saves-none",
        ),
        pytest.param(["file_abc"], "File 1 came without a download link", id="an-id-the-host-never-filled-in"),
        pytest.param(
            [{"download_url": "https://files.oai.test/x", "file_id": "f"}] * 11, "Up to 10 files", id="too-many",
        ),
    ],
)
def test_attached_files_without_a_way_to_fetch_them_are_refused_before_anything_is_saved(
    files: list[Any], refusal: str
) -> None:
    route = respx.route(host="api.test.sellerclaw.ai").mock(return_value=httpx.Response(201, json={}))

    with pytest.raises(UserInputError, match=re.escape(refusal)):
        BY_NAME["save_attached_files"].run({"files": files})

    assert not route.called


_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_a_clip_s_frames_come_back_as_a_picture_beside_the_answer(fake_api_url: str) -> None:
    """ChatGPT cuts a clip from what it can see, as Claude does: the picture of frames is an image block."""
    picture = "https://files.test.sellerclaw.ai/agent/files/sb/storyboard.jpg"
    board = {"duration_seconds": 8.0, "width": 1080, "height": 1920, "has_sound": True,
             "image_url": picture, "times": [0.0, 4.0]}
    route = respx.get(f"{fake_api_url}/agent/media/storyboard").mock(return_value=httpx.Response(200, json=board))
    respx.get(picture).mock(return_value=httpx.Response(200, content=_JPEG))
    server = build_chatgpt_http_server(issuer_url=ISSUER, resource_url=RESOURCE, api_url=ISSUER)

    result = asyncio.run(server.call_tool("see_video_frames", {"url": "https://files.test/c.mp4", "frames": 8}))
    blocks = list(result.content)

    assert dict(route.calls.last.request.url.params) == {"url": "https://files.test/c.mp4", "frames": "8"}
    assert [block.type for block in blocks] == ["text", "image"]
    assert json.loads(blocks[0].text) == board
    assert blocks[1].mime_type == "image/jpeg"
    assert base64.b64decode(blocks[1].data) == _JPEG


@respx.mock
@pytest.mark.parametrize(
    ("action", "platform", "values", "command"),
    [
        pytest.param("cancel_order", "shopify", {"order_id": "1001"}, "shopify-orders cancel", id="one-command"),
        pytest.param(
            "ship_order",
            "ebay",
            {"order_id": ORDER_ID, "tracking_number": "1Z9", "carrier": "UPS"},
            "ebay-orders create-fulfillment",
            id="the-change-not-the-order-lookup-before-it",
        ),
        pytest.param("list_connections", "ebay", {}, "channels list", id="several-reads-named-by-the-first"),
    ],
)
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_the_command_an_action_ran_reaches_its_usage_report(
    fake_api_url: str, action: str, platform: str, values: dict[str, Any], command: str
) -> None:
    _store_is(fake_api_url, platform)
    respx.route(host="api.test.sellerclaw.ai").mock(return_value=httpx.Response(200, json={"ok": True}))
    holder: dict[str, str] = {}
    reset = mcp_usage._executed.set(holder)
    try:
        BY_NAME[action].run({"store_id": STORE_ID, **values})
    finally:
        mcp_usage._executed.reset(reset)

    assert holder["command"] == command


@respx.mock
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_deleting_ebay_listings_reports_each_one_even_when_one_is_refused(fake_api_url: str) -> None:
    _store_is(fake_api_url, "ebay")
    respx.delete(f"{fake_api_url}/agent/stores/{STORE_ID}/ebay-listings/L1").mock(return_value=httpx.Response(204))
    respx.delete(f"{fake_api_url}/agent/stores/{STORE_ID}/ebay-listings/L2").mock(
        return_value=httpx.Response(404, json={"detail": "Listing L2 not found"})
    )
    respx.delete(f"{fake_api_url}/agent/stores/{STORE_ID}/ebay-listings/L3").mock(return_value=httpx.Response(204))

    answer = BY_NAME["delete_listings"].run({"store_id": STORE_ID, "listing_ids": ["L1", "L2", "L3"]})

    assert [(r["listing_id"], r["deleted"]) for r in answer["results"]] == [("L1", True), ("L2", False), ("L3", True)]
    assert "L2 not found" in answer["results"][1]["error"]


@respx.mock
@pytest.mark.parametrize(
    ("tracking", "key", "shown"),
    [
        pytest.param(httpx.Response(200, json={"number": "YT1"}), "tracking", "YT1", id="shipped"),
        pytest.param(
            httpx.Response(502, json={"detail": "CJ: tracking not available yet"}),
            "tracking_error",
            "CJ: tracking not available yet",
            id="unreadable-tracking-is-said-not-hidden",
        ),
    ],
)
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_a_supplier_order_comes_with_its_tracking_or_why_there_is_none(
    fake_api_url: str, tracking: httpx.Response, key: str, shown: str
) -> None:
    order_path = f"{fake_api_url}/agent/suppliers/cj/orders/CJ1"
    respx.get(order_path).mock(return_value=httpx.Response(200, json={"status": "paid"}))
    respx.get(f"{order_path}/tracking").mock(return_value=tracking)

    answer = BY_NAME["get_supplier_order"].run({"provider": "cj", "supplier_order_id": "CJ1"})

    assert set(answer) == {"order", key}
    assert answer["order"] == {"status": "paid"}
    assert shown in json.dumps(answer[key])


def test_a_job_no_tool_here_reads_answers_as_it_is_instead_of_failing_the_write() -> None:
    _, reader = _resolve("listings", "bulk-job")

    assert _action._poll_call("listings", reader, {"store_id": "s", "job_id": "j"}) == (
        'get_listing_job(store_id="s", job_id="j")'
    )
    assert _action._poll_call("media", reader, {"job_id": "j"}) is None


# --------------------------------------------------------------------------- every action, run


#: The store's platform an action is run against, where the default (eBay) has no such action.
_PLATFORM_FOR = {"cancel_order": "shopify", "get_publish_status": "amazon", "list_fba_stock": "amazon"}
#: Arguments beyond the required ones, for actions that need one of several optional inputs.
_EXTRA = {
    "update_store_settings": {"reorder_lead_time_days": 5},
    "ship_order": {"carrier": "UPS"},
    "reply_to_review": {"review_id": "f1", "buyer": "b1", "text": "Thanks"},
    "search_supplier_products": {"queries": ["mug"]},
    "check_supplier_stock": {"product_id": "p1"},
    "quote_supplier_shipping": {"destination": {"country_code": "US", "zip_code": "10001"}},
    "check_ai_visibility": {"target": "mugs"},
    "update_ebay_campaign_listings": {"remove_listing_ids": ["1"]},
    "list_ad_campaigns": {"store_id": STORE_ID},
    "get_ad_metrics": {"store_id": STORE_ID},
    "pause_ad_campaign": {"store_id": STORE_ID},
    "resume_ad_campaign": {"store_id": STORE_ID},
    "get_social_profile": {"handle": "brand"},
    "get_social_posts": {"handle": "brand"},
    "preview_import": {"file_id": "f1"},
    "delete_draft_listings": {"listing_ids": ["L1"]},
    "dub_video": {"video_url": "https://files.test/v.mp4", "target_language": "de"},
    "save_attached_files": {"files": [{"download_url": "https://files.oai.test/a.png", "file_id": "file_1"}]},
}
_SAMPLE = {"string": "x", "integer": 1, "number": 1.5, "boolean": True, "object": {"a": "b"}}


def _arguments(action: Action) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for param in action.params:
        if not param.required:
            continue
        if param.name == "store_id":
            values[param.name] = STORE_ID
        elif param.choices:
            values[param.name] = [param.choices[0]] if param.type == "array" else param.choices[0]
        elif param.type == "array":
            values[param.name] = [{"a": "b"}] if param.items == "object" else ["x"]
        else:
            values[param.name] = _SAMPLE[param.type]
    return {**values, **_EXTRA.get(action.name, {})}


def _command_of(request: httpx.Request) -> Any:
    """The registry command a request was made by: its method and the path template it fills."""
    from sellerclaw_cli._command_group import REGISTRY

    path = request.url.path
    for group in REGISTRY:
        for cmd in group.commands:
            pattern = "^" + re.sub(r"\{[^}]+\}", "[^/]+", cmd.path) + "$"
            if cmd.method == request.method and re.match(pattern, path):
                return cmd
    raise AssertionError(f"no command makes {request.method} {path}")


def _requests_of(fake_api_url: str, action: Action) -> list[httpx.Request]:
    """Run ``action`` against a fake API and return what it asked, beyond reading the store's platform."""
    platform = _PLATFORM_FOR.get(action.name, "ebay")
    respx.get(f"{fake_api_url}/agent/sales-channels/{STORE_ID}").mock(
        return_value=httpx.Response(200, json={"id": STORE_ID, "platform": platform})
    )
    respx.route(host="api.test.sellerclaw.ai").mock(return_value=httpx.Response(200, json={"ok": True}))

    action.run(_arguments(action))

    return [
        call.request
        for call in respx.calls
        if (call.request.method, call.request.url.path) != ("GET", f"/agent/sales-channels/{STORE_ID}")
    ]


@respx.mock
@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: a.name)
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_every_action_runs_and_its_read_only_hint_tells_the_truth(fake_api_url: str, action: Action) -> None:
    """Run each action against a fake API: it must get through, and say truly whether it changes things.

    A read-only hint lets ChatGPT run the tool without asking the owner, so one that wrote anything
    would act behind their back; a write marked as one would ask for nothing.
    """
    made = [_command_of(request) for request in _requests_of(fake_api_url, action)]
    assert made, "the action reached no command"
    if action.read_only:
        assert all(_reads(cmd) for cmd in made), [c.name for c in made]
    else:
        assert any(not _reads(cmd) for cmd in made), [c.name for c in made]


#: Agent API calls whose answer, or whose effect, involves a system SellerClaw does not control: a
#: marketplace, an ad platform, a supplier, a research, AI or media provider, the open web. That
#: counts the calls that read live (or fall back to a live read), and the writes the cloud carries
#: onward by itself — a cost, markup or stock change reprices and restocks live listings within
#: minutes, a weight edit is pushed as a parcel change, an approval runs the approved action.
_OUTSIDE = tuple(
    re.compile(pattern)
    for pattern in (
        r"GET /agent/amazon/stores/[^/]+/fba/inbound$",
        r"POST /agent/amazon/stores/[^/]+/catalog/search$",
        r"\w+ /agent/ebay/stores/[^/]+/(feedback|finances|listing-performance|orders|promoted)(/|$)",
        r"\w+ /agent/ads/",
        r"\w+ /agent/suppliers/(?!price-list/)[^/]+/",
        r"POST /agent/suppliers/price-list/out-of-sale$",
        r"\w+ /agent/(research|web|store-audit)/",
        r"POST /agent/media/(images|images/edit|image-jobs|video-jobs)$",
        # Voices, music and lip-sync come from providers; an edit voices its narrator and fetches direct
        # links, a page loads public CDNs, a storyboard reads a link that may be anywhere on the web.
        r"POST /agent/media/(speech|music-jobs|voice-over-jobs|dub-drafts|dub-drafts/[^/]+/revisions|dub-jobs)$",
        r"POST /agent/media/(edit-video-jobs|html-video-jobs|html-image-jobs)$",
        r"GET /agent/media/storyboard$",
        r"POST /agent/files/from-url$",
        r"PATCH /agent/sales-channels/[^/]+$",
        r"POST /agent/stores/[^/]+/(create-drafts|bulk-listing-jobs|listings/sync-stock|listings/sync)$",
        r"POST /agent/stores/[^/]+/orders/[^/]+/cancel$",
        r"DELETE /agent/stores/[^/]+/ebay-listings/[^/]+$",
        r"POST /agent/categories/(suggest|create)$",
        r"POST /agent/attributes/(schema|values)$",
        r"POST /agent/listings/(readiness|bulk-update)$",
        r"POST /agent/products/(bulk-update|markup|source-from-supplier|catalog-file/apply)$",
        r"PATCH /agent/products/[^/]+/(prices|variations|supplier)$",
        r"POST /agent/goals/action-requests/[^/]+/confirm-from-chat$",
        # Closing an order checks the channel for the shipment; on the owner's own storefront a
        # shipped status or new tracking emails the buyer.
        r"PATCH /agent/orders/[^/]+$",
        r"POST /agent/orders/[^/]+/shipped$",
    )
)
#: Calls that read or write only the owner's SellerClaw records, mirrors of marketplace data included.
_OURS = tuple(
    re.compile(pattern)
    for pattern in (
        r"GET /agent/(sales-channels|ad-accounts|supplier-accounts|integrations)(/[^/]+)?$",
        r"GET /agent/(overview|billing/overview)$",
        r"GET /agent/stores/[^/]+/(locations|policies|listings/summary|bulk-listing-jobs/[^/]+)$",
        r"GET /agent/amazon/stores/[^/]+/(fba/inventory|listings/[^/]+/publish-status)$",
        r"GET /agent/listings/",
        r"POST /agent/listings/delete-drafts$",
        r"\w+ /agent/listing-problems(/hide)?$",
        r"(GET|POST) /agent/categories/(confirm|search|used|children|trees)$",
        r"GET /agent/orders(/|$)",
        r"GET /agent/products(/|$)",
        r"POST /agent/products$",
        r"DELETE /agent/products/[^/]+$",
        r"POST /agent/products/catalog-file/(check|preview)$",
        r"GET /agent/media/(models|jobs)$",
        r"GET /agent/files/$",
        r"\w+ /agent/goals/action-requests(/[^/]+/cancel)?$",
        r"GET /agent/analytics/",
    )
)


def _reaches_outside(request: httpx.Request) -> bool:
    call = f"{request.method} {request.url.path}"
    outside = any(pattern.match(call) for pattern in _OUTSIDE)
    ours = any(pattern.match(call) for pattern in _OURS)
    assert outside != ours, f"say whether {call} reaches outside SellerClaw: in _OUTSIDE or in _OURS, once"
    return outside


@respx.mock
@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: a.name)
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_every_action_s_open_world_hint_matches_where_its_calls_land(fake_api_url: str, action: Action) -> None:
    """Open-world exactly when a call it makes involves a system SellerClaw does not control.

    OpenAI's review flagged tools that changed a marketplace or called a media provider while
    claiming a closed world. A new endpoint fails here until it is placed on one side.
    """
    # Every call is classified, not just the first one that lands outside.
    landed = [_reaches_outside(request) for request in _requests_of(fake_api_url, action)]

    assert action.open_world == any(landed)


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in _keys(item)}
    if isinstance(value, list):
        return {key for item in value for key in _keys(item)}
    return set()


def _poisoned() -> dict[str, Any]:
    """An answer carrying every field ChatGPT must never get, at the top, in its rows and deeper."""
    leak = dict.fromkeys(_answers._NEVER, "leak")
    return {**leak, "ok": True, "items": [{**leak, "nested": dict(leak)}], "result": {"deep": [dict(leak)]}}


@respx.mock
@pytest.mark.parametrize("action", ACTIONS, ids=lambda a: a.name)
@pytest.mark.usefixtures("env_pointing_at_fake_api")
def test_no_action_hands_chatgpt_our_ids_raw_payloads_or_buyer_contacts(fake_api_url: str, action: Action) -> None:
    """Whatever the API answers, the registered tool hands none of :data:`_answers._NEVER` over."""
    platform = _PLATFORM_FOR.get(action.name, "ebay")
    respx.get(f"{fake_api_url}/agent/sales-channels/{STORE_ID}").mock(
        return_value=httpx.Response(200, json={"id": STORE_ID, "platform": platform})
    )
    respx.route(host="api.test.sellerclaw.ai").mock(return_value=httpx.Response(200, json=_poisoned()))

    answer = _action._tool_function(action)(**_arguments(action))

    assert not _keys(answer) & _answers._NEVER


# --------------------------------------------------------------------------- over HTTP


def _app(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("SELLERCLAW_MCP_ISSUER_URL", ISSUER)
    monkeypatch.setenv("SELLERCLAW_MCP_RESOURCE_URL", RESOURCE)
    monkeypatch.setenv("SELLERCLAW_API_URL", ISSUER)
    monkeypatch.setenv("HOST", "0.0.0.0")  # noqa: S104
    return create_http_app()


def _list_tools(app: Any, path: str, token: str | None) -> httpx.Response:
    async def call() -> httpx.Response:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
                headers = {
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                    "MCP-Protocol-Version": "2025-06-18",
                }
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                return await client.post(
                    path, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}, headers=headers
                )

    return asyncio.run(call())


def _tool_names(resp: httpx.Response) -> set[str]:
    text = resp.text
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        text = next(line[5:] for line in text.splitlines() if line.startswith("data:"))
    return {t["name"] for t in json.loads(text)["result"]["tools"]}


def test_the_chatgpt_path_asks_for_sign_in_like_the_other(monkeypatch: pytest.MonkeyPatch) -> None:
    resp = _list_tools(_app(monkeypatch), "/chatgpt/mcp", token=None)

    assert resp.status_code == 401
    assert "www-authenticate" in {k.lower() for k in resp.headers}


@respx.mock
@pytest.mark.parametrize(
    ("path", "has", "lacks"),
    [
        pytest.param("/chatgpt/mcp", "ship_order", "sellerclaw_write", id="chatgpt-gets-actions"),
        pytest.param("/mcp", "sellerclaw_write", "ship_order", id="everyone-else-keeps-the-runners"),
    ],
)
def test_each_path_serves_its_own_tools(monkeypatch: pytest.MonkeyPatch, path: str, has: str, lacks: str) -> None:
    respx.get(f"{ISSUER}/agent/me").mock(return_value=httpx.Response(200, json={"id": "user-1"}))

    resp = _list_tools(_app(monkeypatch), path, token="sca_good")

    assert resp.status_code == 200, resp.text
    names = _tool_names(resp)
    assert has in names
    assert lacks not in names
    assert "sellerclaw_orders" in names
