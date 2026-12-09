"""The pictures of frames the two command runners hand the model beside the answer.

In the Claude app an assistant could not open a storyboard's link, so it cut a Reels ad blind
(09.12.2026). These tests go through the registered tools, as a client does: the answer's JSON is
the first block, unchanged, and each picture it names follows as an image block.
"""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

import httpx
import pytest
import respx

from sellerclaw_cli.cli import app  # noqa: F401
from sellerclaw_cli.mcp_frames import MAX_PICTURE_BYTES, MAX_PICTURES, frame_links, picture_type
from sellerclaw_cli.mcp_server import build_server

pytestmark = pytest.mark.unit

FILES = "https://files.test.sellerclaw.ai/agent/files"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
WEBP = b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 64
CLIP = f"{FILES}/c1/clip.mp4"
JOB_ID = "2115025d-3701-4197-9b74-a0c4788ab422"


@pytest.fixture
def env_pointing_at_fake_api(
    monkeypatch: pytest.MonkeyPatch,
    fake_api_url: str,
    fake_token: str,
) -> None:
    monkeypatch.setenv("SELLERCLAW_API_URL", fake_api_url)
    monkeypatch.setenv("SELLERCLAW_TOKEN", fake_token)


def _call(tool: str, arguments: dict[str, Any]) -> list[Any]:
    return list(asyncio.run(build_server().call_tool(tool, arguments)).content)


def _storyboard(image_url: str) -> dict[str, Any]:
    return {"duration_seconds": 8.0, "width": 1080, "height": 1920, "has_sound": True,
            "image_url": image_url, "times": [0.0, 1.0, 2.0]}


def _job(**fields: Any) -> dict[str, Any]:
    return {"id": JOB_ID, "kind": "video_edit", "status": "succeeded", "result_url": f"{FILES}/r/ad.mp4",
            "storyboard_url": f"{FILES}/s/edit-storyboard.jpg", "checks": [], **fields}


@respx.mock
def test_a_storyboard_comes_back_with_the_picture_of_its_frames(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    answer = _storyboard(f"{FILES}/sb/storyboard.jpg")
    respx.get(f"{fake_api_url}/agent/media/storyboard").mock(return_value=httpx.Response(200, json=answer))
    picture = respx.get(f"{FILES}/sb/storyboard.jpg").mock(return_value=httpx.Response(200, content=JPEG))

    blocks = _call("sellerclaw_read", {"group": "media", "command": "storyboard", "flags": {"url": CLIP}})

    assert [block.type for block in blocks] == ["text", "image"]
    assert json.loads(blocks[0].text) == answer
    assert blocks[1].mime_type == "image/jpeg"
    assert base64.b64decode(blocks[1].data) == JPEG
    # A capability link: fetched as it is, without the account's token.
    assert "authorization" not in picture.calls.last.request.headers


@respx.mock
def test_a_page_dry_run_through_the_write_tool_comes_back_with_its_frames(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    answer = {"dry_run": True, "ok": True, "seconds": 5.0, "problems": [], "warnings": [],
              "image_url": f"{FILES}/p/html-preview.jpg", "times": [0.31, 0.94]}
    respx.post(f"{fake_api_url}/agent/media/html-video-jobs").mock(return_value=httpx.Response(200, json=answer))
    respx.get(f"{FILES}/p/html-preview.jpg").mock(return_value=httpx.Response(200, content=JPEG))

    blocks = _call("sellerclaw_write", {"group": "media", "command": "render-html",
                                        "body": {"html": "<html></html>", "dry_run": True}})

    assert [block.type for block in blocks] == ["text", "image"]
    assert json.loads(blocks[0].text) == answer


@pytest.mark.parametrize(
    ("job", "pictures"),
    [
        pytest.param(_job(), [f"{FILES}/s/edit-storyboard.jpg"], id="finished-edit-shows-its-frames"),
        pytest.param(_job(status="running", result_url=None, storyboard_url=None), [], id="running-edit-has-none-yet"),
        pytest.param(
            _job(kind="html_image", storyboard_url=None, result_url=f"{FILES}/i/picture.png"),
            [f"{FILES}/i/picture.png"],
            id="finished-page-picture-is-its-own-frame",
        ),
        pytest.param(
            _job(kind="html_image", status="failed", storyboard_url=None, result_url=None), [], id="failed-picture",
        ),
        pytest.param(
            _job(kind="image", storyboard_url=None, result_url=f"{FILES}/g/generated.png"), [],
            id="generated-image-is-not-a-frame",
        ),
    ],
)
def test_which_links_of_a_job_are_frames(job: dict[str, Any], pictures: list[str]) -> None:
    assert frame_links(job) == pictures


@pytest.mark.parametrize(
    ("answer", "pictures"),
    [
        pytest.param({"image_url": f"{FILES}/g/mug.png", "job_id": JOB_ID}, [], id="generated-image-alone"),
        pytest.param([{"image_url": f"{FILES}/x.jpg", "times": [0.0]}], [], id="a-list-answer"),
        pytest.param(
            {"jobs": [_job(), _job(storyboard_url=f"{FILES}/s/two.jpg"), _job()]},
            [f"{FILES}/s/edit-storyboard.jpg", f"{FILES}/s/two.jpg"],
            id="jobs-one-by-one-without-repeats",
        ),
        pytest.param(
            {"jobs": [_job(storyboard_url=f"{FILES}/s/{n}.jpg") for n in range(MAX_PICTURES + 2)]},
            [f"{FILES}/s/{n}.jpg" for n in range(MAX_PICTURES)],
            id="at-most-a-few",
        ),
        pytest.param({"image_url": "file:///etc/passwd", "times": [0.0]}, [], id="not-a-web-link"),
    ],
)
def test_which_links_of_an_answer_are_frames(answer: Any, pictures: list[str]) -> None:
    assert frame_links(answer) == pictures


@pytest.mark.parametrize(
    ("response", "why"),
    [
        pytest.param(httpx.Response(404, json={"detail": "gone"}), "the link is gone", id="not-found"),
        pytest.param(httpx.Response(200, content=b"<html>login</html>"), "not an image", id="not-an-image"),
        pytest.param(
            httpx.Response(200, content=JPEG + b"\x00" * MAX_PICTURE_BYTES), "too large for the model", id="too-large",
        ),
        pytest.param(httpx.ConnectError("refused"), "the network failed", id="network"),
    ],
)
@respx.mock
def test_a_picture_that_cannot_go_along_leaves_the_answer_as_it_was(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
    response: httpx.Response | Exception,
    why: str,
) -> None:
    answer = _job()
    respx.get(f"{fake_api_url}/agent/media/jobs/{JOB_ID}").mock(return_value=httpx.Response(200, json=answer))
    route = respx.get(f"{FILES}/s/edit-storyboard.jpg")
    if isinstance(response, Exception):
        route.mock(side_effect=response)
    else:
        route.mock(return_value=response)

    blocks = _call("sellerclaw_read", {"group": "media", "command": "job-status", "positionals": {"job_id": JOB_ID}})

    assert [block.type for block in blocks] == ["text"], why
    assert json.loads(blocks[0].text) == answer


@respx.mock
def test_an_answer_without_frames_is_untouched(
    env_pointing_at_fake_api: None,  # noqa: ARG001
    fake_api_url: str,
) -> None:
    answer = {"files": [], "total": 0}
    respx.get(f"{fake_api_url}/agent/files/").mock(return_value=httpx.Response(200, json=answer))

    blocks = _call("sellerclaw_read", {"group": "files", "command": "list"})

    assert [block.type for block in blocks] == ["text"]
    assert json.loads(blocks[0].text) == answer


@pytest.mark.parametrize(
    ("data", "mime"),
    [
        pytest.param(JPEG, "image/jpeg", id="jpeg"),
        pytest.param(PNG, "image/png", id="png"),
        pytest.param(WEBP, "image/webp", id="webp"),
        pytest.param(b"GIF89a" + b"\x00" * 8, "image/gif", id="gif"),
        pytest.param(b"\x00\x00\x00\x18ftypmp42", None, id="a-video"),
        pytest.param(b"", None, id="empty"),
    ],
)
def test_picture_type_reads_the_first_bytes(data: bytes, mime: str | None) -> None:
    assert picture_type(data) == mime
