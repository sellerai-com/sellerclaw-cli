from __future__ import annotations

import json

import httpx
import pytest
import respx
from typer.testing import CliRunner

from sellerclaw_cli._command_group import REGISTRY
from sellerclaw_cli.cli import app

pytestmark = pytest.mark.unit

runner = CliRunner()

ACCOUNT_ID = "22222222-2222-4222-8222-222222222222"
_FILTERS = '{"filters": {"stateFilter": {"include": ["ENABLED"]}}}'
_TURN_ON = '{"items": [{"campaignId": "1", "state": "ENABLED"}]}'


@pytest.fixture
def env_pointing_at_fake_api(
    monkeypatch: pytest.MonkeyPatch,
    fake_api_url: str,
    fake_token: str,
) -> None:
    monkeypatch.setenv("SELLERCLAW_API_URL", fake_api_url)
    monkeypatch.setenv("SELLERCLAW_TOKEN", fake_token)


def _command(name: str):  # type: ignore[no-untyped-def]
    return next(c for g in REGISTRY if g.name == "amazon-ads" for c in g.commands if c.name == name)


@respx.mock
def test_list_posts_filters_for_the_named_account_and_entity(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    answer = {"entity": "sp-keywords", "items": [{"keywordId": "7"}], "next_token": None}
    route = respx.post(f"{fake_api_url}/agent/ads/amazon/accounts/{ACCOUNT_ID}/entities/sp-keywords/list").mock(
        return_value=httpx.Response(200, json=answer)
    )

    result = runner.invoke(
        app,
        ["amazon-ads", "list", ACCOUNT_ID, "sp-keywords", "-b", _FILTERS],
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content) == {"filters": {"stateFilter": {"include": ["ENABLED"]}}}
    assert json.loads(result.stdout)["data"]["items"] == [{"keywordId": "7"}]


@respx.mock
def test_update_sends_a_put_and_passes_a_pending_approval_through(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.put(f"{fake_api_url}/agent/ads/amazon/accounts/{ACCOUNT_ID}/entities/sp-campaigns").mock(
        return_value=httpx.Response(
            202,
            json={"status": "pending_approval", "succeeded": [], "failed": [],
                  "pending_approval": {"status": "pending_approval", "action_type": "activate"}},
        )
    )

    result = runner.invoke(
        app,
        ["amazon-ads", "update", ACCOUNT_ID, "sp-campaigns", "-b", _TURN_ON],
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content) == {"items": [{"campaignId": "1", "state": "ENABLED"}]}
    assert json.loads(result.stdout)["data"]["pending_approval"]["action_type"] == "activate"


def test_update_refuses_a_body_without_items_before_calling_the_api(
    env_pointing_at_fake_api: None,  # noqa: ARG001
) -> None:
    result = runner.invoke(app, ["amazon-ads", "update", ACCOUNT_ID, "sp-campaigns", "-b", '{"campaignId": "1"}'])

    assert result.exit_code != 0
    assert "items" in (result.stderr + result.stdout)


@respx.mock
def test_launch_sp_posts_the_campaign_body(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.post(f"{fake_api_url}/agent/ads/amazon/accounts/{ACCOUNT_ID}/launch-sp").mock(
        return_value=httpx.Response(200, json={"status": "created_paused", "created": {"campaign_id": "9"}})
    )

    result = runner.invoke(
        app,
        ["amazon-ads", "launch-sp", ACCOUNT_ID, "-b", '{"daily_budget": 20, "skus": ["MUG-1"], "targeting": "auto"}'],
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content) == {"daily_budget": 20, "skus": ["MUG-1"], "targeting": "auto"}


@respx.mock
def test_get_report_forwards_the_row_limit(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.get(f"{fake_api_url}/agent/ads/amazon/accounts/{ACCOUNT_ID}/reports/r-1").mock(
        return_value=httpx.Response(200, json={"report_id": "r-1", "status": "PENDING"})
    )

    result = runner.invoke(app, ["amazon-ads", "get-report", ACCOUNT_ID, "r-1", "--limit", "50"])

    assert result.exit_code == 0, result.stderr
    assert route.calls.last.request.url.params["limit"] == "50"


@pytest.mark.parametrize(
    ("name", "read_only"),
    [
        pytest.param("list", True, id="list-is-a-read"),
        pytest.param("recommendations", True, id="recommendations-is-a-read"),
        pytest.param("create-report", True, id="report-request-is-a-read"),
        pytest.param("request", True, id="raw-request-is-read-only"),
        pytest.param("create", False, id="create-writes"),
        pytest.param("update", False, id="update-writes"),
        pytest.param("archive", False, id="archive-writes"),
    ],
)
def test_reads_and_writes_are_marked(name: str, read_only: bool) -> None:
    command = _command(name)
    assert command.read_only is read_only or (command.method == "GET" and read_only)


def test_every_account_command_names_the_account_first() -> None:
    for command in (c for g in REGISTRY if g.name == "amazon-ads" for c in g.commands):
        if "{account_id}" in command.path:
            assert command.path.startswith("/agent/ads/amazon/accounts/{account_id}"), command.name
