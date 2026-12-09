"""Pictures of frames, handed to the model beside the answer that names them.

A storyboard answers the link to a picture of a clip's frames, and a video edit or a page's dry run
the link to a picture of the result's frames, so that whoever cuts the video can see what is in it
first. A link is all an assistant gets, though, and in the Claude app it could not open one: asked
for a Reels ad, Claude said it "couldn't open the clip previews", picked the cuts blind and warned
the owner that the hook might miss their best moment (09.12.2026). So the two runners fetch such a
picture themselves and return it as an image beside the JSON, which every MCP client shows the model.

Only pictures made to be looked at go along — the frames of a clip or of a result, and a picture
made from a page, which is its own single frame — never every image link an answer holds. Each is
best effort: one that cannot be fetched, is not an image or is too large is left out, and the answer
is the same JSON as before.
"""

from __future__ import annotations

import base64
import functools
import logging
from collections.abc import Callable, Iterator
from typing import Any, Final

from sellerclaw_cli._client import fetch_file
from sellerclaw_cli._errors import CliError

_logger = logging.getLogger(__name__)

#: Pictures one answer carries at most: a few jobs read together should not turn into a gallery.
MAX_PICTURES: Final[int] = 4
#: Larger than this is left out: an image block travels base64-encoded, a third larger, and the
#: model's limit for one image is 5 MB. A storyboard JPEG is a few hundred KB.
MAX_PICTURE_BYTES: Final[int] = 3_500_000
#: A picture is a nicety beside the answer: give up on it rather than hold the answer back.
FETCH_TIMEOUT_SECONDS: Final[float] = 20.0

#: The job whose finished result is a single picture made from a page (``media render-image``).
_PICTURE_JOB_KIND: Final[str] = "html_image"

_MAGIC: Final[tuple[tuple[bytes, str], ...]] = (
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def frame_links(result: Any) -> list[str]:
    """The links in an answer that are pictures for the model to look at, in order, without repeats.

    - a picture of frames: an ``image_url`` beside the ``times`` each frame is stamped with
      (``media storyboard``, a ``render-html`` dry run);
    - a job's ``storyboard_url`` — the frames of an edited or rendered video once it has finished;
    - the ``result_url`` of a finished picture made from a page.

    The jobs of ``media jobs`` count one by one. A generated image's ``image_url`` stands alone,
    with no ``times``, and is not one of them.
    """
    if not isinstance(result, dict):
        return []
    links: list[str] = []
    if isinstance(result.get("times"), list):
        _add(links, result.get("image_url"))
    for job in _jobs(result):
        _add(links, job.get("storyboard_url"))
        if job.get("kind") == _PICTURE_JOB_KIND and job.get("status") == "succeeded":
            _add(links, job.get("result_url"))
    return links[:MAX_PICTURES]


def with_frames(tool: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a command runner so that the pictures its answer names come back with it as images."""

    @functools.wraps(tool)
    def _tool(*args: Any, **kwargs: Any) -> Any:
        result = tool(*args, **kwargs)
        pictures = list(_pictures(frame_links(result)))
        return [result, *pictures] if pictures else result

    return _tool


def picture_type(data: bytes) -> str | None:
    """The MIME type of an image the model can read, told from its first bytes; None for anything else."""
    for magic, mime in _MAGIC:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _jobs(result: dict[str, Any]) -> Iterator[dict[str, Any]]:
    if "kind" in result and "status" in result:
        yield result
    jobs = result.get("jobs")
    if isinstance(jobs, list):
        yield from (job for job in jobs if isinstance(job, dict))


def _add(links: list[str], value: object) -> None:
    if isinstance(value, str) and value.startswith(("https://", "http://")) and value not in links:
        links.append(value)


def _pictures(links: list[str]) -> Iterator[Any]:
    from mcp.types import ImageContent

    for link in links:
        try:
            data = fetch_file(link, timeout=FETCH_TIMEOUT_SECONDS)
        except CliError as exc:
            _logger.warning("mcp_frame_not_fetched error=%s", type(exc).__name__)
            continue
        mime = picture_type(data)
        if mime is None or len(data) > MAX_PICTURE_BYTES:
            _logger.info("mcp_frame_left_out mime=%s bytes=%d", mime, len(data))
            continue
        yield ImageContent(type="image", data=base64.b64encode(data).decode("ascii"), mime_type=mime)
