from __future__ import annotations

import json

import httpx
import pytest
import respx
from typer.testing import CliRunner

from sellerclaw_cli.cli import app

pytestmark = pytest.mark.unit

runner = CliRunner()

POST_ID = "1110001_2220002"
ASK = {
    "status": "pending_approval",
    "action_request_id": "33333333-3333-4333-8333-333333333333",
    "page": {"id": "1110001", "name": "Zonesmart Distribution LLC"},
    "post_id": None,
    "text": "Back in stock.",
    "message": "Waiting for the owner to approve. Nothing is posted until then.",
}


@pytest.fixture
def env_pointing_at_fake_api(
    monkeypatch: pytest.MonkeyPatch,
    fake_api_url: str,
    fake_token: str,
) -> None:
    monkeypatch.setenv("SELLERCLAW_API_URL", fake_api_url)
    monkeypatch.setenv("SELLERCLAW_TOKEN", fake_token)


@respx.mock
def test_list_page_posts_reads_the_named_page(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.get(f"{fake_api_url}/agent/ads/facebook/page-posts").mock(
        return_value=httpx.Response(
            200, json={"page": ASK["page"], "items": [{"id": POST_ID, "text": "Hi"}]}
        )
    )

    result = runner.invoke(
        app, ["facebook-ads", "list-page-posts", "--page-id", "1110001", "--limit", "5"]
    )

    assert result.exit_code == 0, result.stderr
    assert dict(route.calls.last.request.url.params) == {"page_id": "1110001", "limit": "5"}
    assert json.loads(result.stdout)["data"]["items"] == [{"id": POST_ID, "text": "Hi"}]


@respx.mock
def test_create_page_post_sends_the_post_and_passes_the_ask_through(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.post(f"{fake_api_url}/agent/ads/facebook/page-posts").mock(
        return_value=httpx.Response(202, json=ASK)
    )
    body = {"text": "Back in stock.", "link": "https://shop.example/a", "file_id": "file-spacers"}

    result = runner.invoke(app, ["facebook-ads", "create-page-post", "-b", json.dumps(body)])

    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content) == body
    assert json.loads(result.stdout)["data"]["status"] == "pending_approval"


def test_create_page_post_refuses_an_unknown_field_before_calling_the_api(
    env_pointing_at_fake_api: None,  # noqa: ARG001
) -> None:
    result = runner.invoke(
        app, ["facebook-ads", "create-page-post", "-b", json.dumps({"message": "Hi"})]
    )

    assert result.exit_code != 0
    assert "message" in result.stderr


@respx.mock
def test_edit_page_post_patches_the_post_by_its_id(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.patch(f"{fake_api_url}/agent/ads/facebook/page-posts/{POST_ID}").mock(
        return_value=httpx.Response(202, json={**ASK, "post_id": POST_ID, "text": None})
    )

    result = runner.invoke(
        app, ["facebook-ads", "edit-page-post", POST_ID, "-b", json.dumps({"text": "2 left."})]
    )

    assert result.exit_code == 0, result.stderr
    assert json.loads(route.calls.last.request.content) == {"text": "2 left."}
    assert json.loads(result.stdout)["data"]["post_id"] == POST_ID


def test_edit_page_post_needs_the_new_text(
    env_pointing_at_fake_api: None,  # noqa: ARG001
) -> None:
    result = runner.invoke(app, ["facebook-ads", "edit-page-post", POST_ID, "-b", "{}"])

    assert result.exit_code != 0
    assert "text" in result.stderr


@respx.mock
def test_delete_page_post_sends_a_delete(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    route = respx.delete(f"{fake_api_url}/agent/ads/facebook/page-posts/{POST_ID}").mock(
        return_value=httpx.Response(202, json={**ASK, "status": "approved_queued", "post_id": POST_ID})
    )

    result = runner.invoke(app, ["facebook-ads", "delete-page-post", POST_ID])

    assert result.exit_code == 0, result.stderr
    assert route.called
    assert json.loads(result.stdout)["data"]["status"] == "approved_queued"
