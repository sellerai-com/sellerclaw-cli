"""Images, videos, voices and music; the owner's clips and photos edited into one video; dubbing; and the
owner's file library.

ChatGPT has no guide to read, so each tool's description carries what the media guide teaches the
read/write runners' callers: the shape of an edit, the page format a video is rendered from, the
owner's yes before a dub.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sellerclaw_cli._errors import CliError, UserInputError
from sellerclaw_cli.chatgpt._action import Param, action, execute, runs

_MODEL = Param("model", "string", "A model id from list_media_models; omit for the owner's default.")
_SETTINGS = Param("params", "object", "That model's settings, e.g. {\"resolution\": \"2K\"}; needs model.")
_VOICE = Param(
    "voice",
    "string",
    "A voice id from list_media_models with task speech, where each voice has a sample to listen to; omit "
    "for the default. A voice belongs to one model, so naming it picks that model.",
)
_VOICE_MODEL = Param("model", "string", "A speech model id (task speech); omit for the owner's default.")
_STYLE = Param("style", "string", "How to say it, in a few words ('warm and unhurried'); only models that list style.")
_LANGUAGE = Param("language", "string", "ISO 639-1 code of the words, e.g. de; refused if the voice does not speak it.")
_VIDEO_URL_HELP = (
    "The video file: a link from the owner's files or a direct link to an MP4, MOV or WEBM — a YouTube or "
    "TikTok page is not a file."
)
_ASSETS = Param(
    "assets",
    "array",
    "Files the page shows, up to 30: [{\"name\": \"photo.jpg\", \"url\": a link from the owner's files or a "
    "direct link}]; the page refers to each as assets/<name>. Fonts, sounds and SVG only from their files.",
    items="object",
)
_CDNS = (
    "The page may load nothing but public CDNs — cdn.jsdelivr.net, unpkg.com, cdnjs.cloudflare.com, "
    "fonts.googleapis.com, fonts.gstatic.com (GSAP, fonts); any other file goes in assets."
)

#: What to do with jobs that are still generating, in this server's tools.
_IN_THE_BACKGROUND = (
    "Generating in the background — do not send the request again, that starts and bills another. "
    "Show the results as a card, sellerclaw_media with these job ids, and end your turn: each fills "
    "in as it finishes. A client without cards reads them with list_media_jobs."
)
#: The same for a dubbing draft, which waits for the owner's yes before anything is paid for.
_DRAFT_IN_THE_BACKGROUND = (
    _IN_THE_BACKGROUND + " Once the draft is ready the card shows it to the owner — every phrase, each "
    "voice with a sample, the soundtrack and the lip-sync cost in credits. Their changes and their yes come back "
    "to you in words; dub only after that yes."
)


def _pointed_at_the_card(result: Any, note: str) -> Any:
    """A queued job's answer, its note naming this server's way to show it.

    The Agent API's own note names the job reader of the read/write runners. A dry run answers with a
    note of its own — what to fix, or to send the same request again — which stays.
    """
    if isinstance(result, dict) and "note" in result and not result.get("dry_run"):
        return {**result, "note": note}
    return result


def _queued(group: str, command: str, note: str = _IN_THE_BACKGROUND) -> Any:
    """Run a command that queues media jobs, pointing the answer at this server's way to show them."""
    target = runs(group, command)

    def run(values: dict[str, Any], params: tuple[Param, ...]) -> Any:
        return _pointed_at_the_card(target(values, params), note)

    run.target = (group, command)  # type: ignore[attr-defined]
    return run


# ---------------------------------------------------------------------------------------------
# Dubbing: three commands behind one tool
# ---------------------------------------------------------------------------------------------

#: Each step of a dub: the command it runs, the inputs it needs, and the inputs it takes at all.
_DUB_STEPS: Mapping[str, tuple[str, tuple[str, ...], frozenset[str]]] = {
    "prepare": (
        "prepare-dub",
        ("video_url", "target_language"),
        frozenset({"video_url", "target_language", "source_language", "voices", "voice_model"}),
    ),
    "revise": ("revise-dub", ("draft_id",), frozenset({"draft_id", "phrases", "voices"})),
    "dub": ("dub-video", ("draft_id",), frozenset({"draft_id", "lipsync_model"})),
}
#: This tool's names for the commands' ``model`` fields, which mean a different model at each step.
_DUB_MODEL_FIELDS: Mapping[str, str] = {"voice_model": "model", "lipsync_model": "model"}


def _dub(values: dict[str, Any]) -> Any:
    """Run the step of a dub the call names, refusing — before anything is sent — what it lacks or does not take."""
    step = str(values.get("step"))
    command, needed, takes = _DUB_STEPS[step]
    given = {k: v for k, v in values.items() if k != "step" and v not in (None, "", [], {})}
    missing = [name for name in needed if name not in given]
    if missing:
        raise UserInputError(f"step {step} needs {' and '.join(missing)}.")
    stray = sorted(set(given) - takes)
    if stray:
        raise UserInputError(f"step {step} does not take {', '.join(stray)}; send only what this step uses.")
    if step == "revise" and not ({"phrases", "voices"} & set(given)):
        raise UserInputError("step revise needs phrases or voices: what the owner wants changed.")
    body = {_DUB_MODEL_FIELDS.get(k, k): v for k, v in given.items() if k != "draft_id" or step == "dub"}
    positionals = {"draft_id": given["draft_id"]} if step == "revise" else None
    result = execute("media", command, positionals, None, body)
    return _pointed_at_the_card(result, _DRAFT_IN_THE_BACKGROUND if step != "dub" else _IN_THE_BACKGROUND)


# ---------------------------------------------------------------------------------------------
# Files the owner attached in ChatGPT
# ---------------------------------------------------------------------------------------------

#: A file the owner attached in the conversation, as ChatGPT hands it to a tool that lists the input
#: in ``openai/fileParams``: its scan refuses a schema that does not declare these four fields, with
#: the first two required.
_OPENAI_FILE: Mapping[str, Any] = {
    "type": "object",
    "properties": {
        "download_url": {"type": "string", "description": "A temporary link to the file."},
        "file_id": {"type": "string", "description": "The file's id in the conversation."},
        "mime_type": {"type": "string", "description": "Its type, e.g. video/mp4."},
        "file_name": {"type": "string", "description": "Its name."},
    },
    "required": ["download_url", "file_id"],
}
_MAX_ATTACHED = 10
_NO_LINK = (
    "{name} came without a download link — ChatGPT's mobile app sends some attachments that way. Ask the "
    "owner to attach it again in ChatGPT on the web, or to upload it with the Upload button on the "
    "sellerclaw_media_studio card."
)


def _save_attached(values: dict[str, Any]) -> Any:
    """Copy each attached file into the owner's SellerClaw files, where every other tool can use it.

    Every file is checked first, so one without a link saves none of them. A file the library refuses
    (too large, not a file type it keeps) is reported beside the ones that were saved, rather than
    failing a call that has already stored the others.
    """
    files = values.get("files") or []
    if not files:
        raise UserInputError("Attach the files in this chat first, then call this with them.")
    if len(files) > _MAX_ATTACHED:
        raise UserInputError(f"Up to {_MAX_ATTACHED} files at a time; send the rest in another call.")
    for number, item in enumerate(files, start=1):
        link = str(item.get("download_url") or "") if isinstance(item, Mapping) else ""
        if not link.startswith(("https://", "http://")):
            name = item.get("file_name") if isinstance(item, Mapping) else None
            raise UserInputError(_NO_LINK.format(name=f"The file {name}" if name else f"File {number}"))
    saved: list[Any] = []
    refused: list[dict[str, Any]] = []
    first_error: CliError | None = None
    for item in files:
        body = {"url": item["download_url"]}
        if item.get("file_name"):
            body["filename"] = str(item["file_name"])
        try:
            saved.append(execute("files", "from-url", None, None, body))
        except CliError as exc:
            first_error = first_error or exc
            refused.append({"file_name": item.get("file_name"), "error": exc.message})
    if not saved and first_error is not None:
        raise first_error
    return {"files": saved, **({"refused": refused} if refused else {})}


ACTIONS = (
    action(
        "list_media_models",
        "List media models",
        "The models the owner can use for each task — images, videos, voices, music, lip-sync — with each "
        "one's price in credits, its settings and which is the default. Speech models list their voices, "
        "each with a sample to listen to and the languages it speaks. Pass task for one task's models: the "
        "full list is long.",
        (
            Param(
                "task",
                "string",
                "Only this task's models, e.g. speech for the voices.",
                to="flag",
                choices=("image", "image_edit", "video", "video_from_image", "speech", "lipsync", "music"),
            ),
        ),
        runs("media", "models"),
        read_only=True,
    ),
    action(
        "generate_image",
        "Generate an image",
        "Generate one image from a description and return its link in this call, e.g. for a "
        "product photo. Uses credits.",
        (
            Param("prompt", "string", "What the image shows.", required=True),
            Param("aspect_ratio", "string", "e.g. 1:1, 16:9."),
            Param("size", "string", "Default model only: pixel size, e.g. 1024x1024."),
            _MODEL,
            _SETTINGS,
        ),
        runs("media", "generate-image"),
        read_only=False,
        open_world=True,
    ),
    action(
        "generate_images",
        "Generate images",
        "Generate up to 5 images in the background, each from its own description or the owner's "
        "photos, or several versions of one. Returns job ids to show with sellerclaw_media. Uses "
        "credits.",
        (
            Param(
                "images", "array",
                "1-5 items, each {prompt, aspect_ratio?, size?, reference_urls?, model?, params?}; "
                "reference_urls (1-6 photos) makes it from photos.",
                required=True, items="object",
            ),
        ),
        _queued("media", "generate-images"),
        read_only=False,
        open_world=True,
    ),
    action(
        "edit_image",
        "Edit an image",
        "Make one image from the owner's photos — change one, or combine up to six — and return its "
        "link. Uses credits.",
        (
            Param("prompt", "string", "What to make; it may name the photos by order.", required=True),
            Param("reference_urls", "array", "Links to 1-6 photos, in order.", required=True, items="string"),
            Param("size", "string", "Default model only: pixel size."),
            _MODEL,
            _SETTINGS,
        ),
        runs("media", "edit-image"),
        read_only=False,
        open_world=True,
    ),
    action(
        "generate_video",
        "Generate a video",
        "Generate a video in the background from a description, or from a photo; count makes up to "
        "3 versions. Returns job ids to show with sellerclaw_media. Uses credits.",
        (
            Param("prompt", "string", "What the video shows.", required=True),
            Param("reference_image_url", "string", "A photo to start the video from."),
            Param("aspect_ratio", "string", "16:9 or 9:16; with a model, one it draws."),
            Param("duration_seconds", "integer", "Clip length in seconds."),
            Param("count", "integer", "Versions to make (1-3), each charged."),
            _MODEL,
            _SETTINGS,
        ),
        _queued("media", "generate-video"),
        read_only=False,
        open_world=True,
    ),
    action(
        "list_media_jobs",
        "List media jobs",
        "Media jobs by id (up to 10), or the most recent ones — images, videos, voices, music, edited "
        "videos, videos and pictures from a page, voice-overs, dubbing drafts and dubs: status, the result "
        "link once finished (an edit also its frames and what was adjusted, a draft its phrases and voices), "
        "or why it failed.",
        (
            Param("job_ids", "array", "Jobs to read.", items="string", to="flag", key="id"),
            Param("limit", "integer", "How many recent jobs.", to="flag"),
        ),
        runs("media", "jobs"),
        read_only=True,
        shows_frames=True,
    ),
    action(
        "list_files",
        "List files",
        "The owner's SellerClaw files, newest first, with their links.",
        (
            Param("q", "string", "Text in the file name.", to="flag"),
            Param("category", "string", "Kind of file.", to="flag", choices=("image", "video", "audio", "file")),
            Param("limit", "integer", "Files per page.", to="flag"),
            Param("offset", "integer", "Files to skip.", to="flag"),
        ),
        runs("files", "list"),
        read_only=True,
    ),
    action(
        "save_file_from_url",
        "Save a file from a URL",
        "Download a file from a public URL into the owner's SellerClaw files and return its id and "
        "link, for photos, spreadsheets or price lists to use with other tools.",
        (
            Param("url", "string", "The file's URL.", required=True),
            Param("filename", "string", "Name to save it under."),
        ),
        runs("files", "from-url"),
        read_only=False,
        open_world=True,
    ),
    action(
        "save_attached_files",
        "Save attached files",
        "Save the photos, videos and sounds the owner attached in this chat into their SellerClaw files "
        "(up to 10 at a time, 100 MB each) and return each one's link. Call it before using an attached file "
        "with any other tool — an edit, a voice-over, a dub, a product photo: those take links from the "
        "owner's files, and a video is remade from the same files later.",
        (
            Param(
                "files",
                "array",
                "The files the owner attached in this conversation.",
                required=True,
                item_schema=_OPENAI_FILE,
            ),
        ),
        _save_attached,
        read_only=False,
        open_world=True,
        meta={"openai/fileParams": ["files"]},
    ),
    action(
        "see_video_frames",
        "See a video's frames",
        "See a video at a glance: a picture of frames taken evenly through it, each stamped with its time, "
        "plus its length, size and whether it has sound. Look at it to choose where to cut before "
        "edit_video — what is in each moment, where the product shows best. The picture comes with the "
        "answer; its link is image_url. Takes seconds, free.",
        (
            Param("url", "string", _VIDEO_URL_HELP, required=True, to="flag"),
            Param("frames", "integer", "How many frames to show, 4-24 (12).", to="flag"),
        ),
        runs("media", "storyboard"),
        read_only=True,
        open_world=True,
        shows_frames=True,
    ),
    action(
        "edit_video",
        "Edit a video",
        "Cut the owner's clips and photos into one finished video, up to a minute, in the background: "
        "scenes of shots, transitions, a frame (9:16 for Reels, TikTok and Shorts), photos that slowly "
        "move, before/after splits, texts, a narrator the picture follows, captions in step with the "
        "voice, music, a logo, subtitles. Editing is free; only the narrator's words (say) use credits, as "
        "voiced text — tell the owner how many first. Send dry_run true first: it answers each scene's "
        "start and length, the total and every problem with its place (scenes[1].shots[0].end), free and "
        "without making anything; fix them, then send the same request without dry_run. Clips and photos "
        "come from the owner's files (list_files, save_attached_files) or direct links; music, a logo and "
        "subtitles only from their files. Texts stay inside the area social apps leave clear, and music "
        "dips under the narrator by itself. To change a finished video, send the same request with the "
        "change: phrases already voiced use no credits again. Returns a job id to show with sellerclaw_media; "
        "the finished job has the frames of the result and what was adjusted. Two edits at a time.",
        (
            Param(
                "scenes",
                "array",
                "The scenes in order, up to 20. A scene: {shots: 1-6 shots played back to back, say?: the "
                "narrator's phrase over it (the scene lasts at least as long), text?: words over the whole "
                "scene — a string or {text, style: caption|title|price|cta, position: top|center|bottom, "
                "size: small|medium|large}, transition?: into this scene}. A shot is one of: {video_url, "
                "start?, end?, seconds?, sound?: false to mute it} — a clip plays start to end of its "
                "source, all of it by default; {image_url, seconds?} — a photo plays 3 s by default, or "
                "its share of the phrase; {split: [two links], labels?: [two words], seconds?} — before "
                "and after side by side. Clips and photos also take motion (zoom_in, zoom_out, pan_left, "
                "pan_right, none) and focus (center, top, bottom, left, right): what a move or a crop keeps "
                "in view.",
                required=True,
                items="object",
            ),
            Param(
                "frame", "string", "The video's shape; source keeps the first shot's.",
                choices=("9:16", "1:1", "4:5", "16:9", "source"),
            ),
            Param("fit", "string", "How a shot of another shape fills it (blur).", choices=("blur", "crop", "pad")),
            Param(
                "transition", "string", "Between scenes (crossfade); a scene's own transition overrides it.",
                choices=("crossfade", "cut", "fade", "slide_left", "slide_up", "zoom"),
            ),
            Param("transition_seconds", "number", "Each transition's length, 0-2 (0.4)."),
            Param(
                "voice",
                "string",
                "The narrator's voice for say: a voice id from list_media_models with task speech.",
            ),
            Param("captions", "boolean", "Show the narrator's words on screen in step with the voice."),
            Param("music", "object", "{url: a sound from the owner's files, volume?: 0-1 (0.5)}."),
            Param(
                "voice_track", "object",
                "Instead of say: {url: a voice made with generate_speech (its audio_url), starts_at?: seconds}.",
            ),
            Param("logo", "string", "A PNG from the owner's files, shown small in a corner."),
            Param("subtitles_url", "string", "An .srt from the owner's files, burned into the picture."),
            Param("fade_in", "boolean", "Fade in from black (off: the first frame is the cover)."),
            Param("fade_out", "boolean", "Fade out at the end (on)."),
            Param("dry_run", "boolean", "Check it and lay out the timeline only — free, at once, nothing made."),
        ),
        _queued("media", "edit-video"),
        read_only=False,
        open_world=True,
    ),
    action(
        "render_video_from_page",
        "Render a video from a page",
        "Render a page you write — HTML animated in time — into an MP4 up to a minute, in the background, "
        "for motion text, product cards, prices and layouts edit_video does not draw. Free. The page: one "
        "root element with data-composition-id=\"main\", data-start=\"0\", data-duration (seconds, 0.5-60), "
        "data-width and data-height (even pixels, the longer side 240-1920: 1080x1920 vertical, 1920x1080 "
        "wide, 1080x1080 square). The animation is a paused GSAP timeline registered as "
        "window.__timelines[\"main\"] (gsap.timeline({paused: true})): the renderer seeks it frame by frame, "
        "so time comes only from the timeline — never setTimeout, CSS animations or Date. A clip or a sound "
        "in the page is an element with data-start and data-duration (seconds on the video's timeline), and "
        "data-media-start or data-volume if needed. " + _CDNS + " Send dry_run true first: it answers every "
        "problem with its place and a picture of its frames, free; look at it, fix what is wrong, then send "
        "the same request without dry_run. The finished video can be a shot in edit_video. Returns a job id "
        "to show with sellerclaw_media. Two at a time.",
        (
            Param("html", "string", "The whole page, up to 512 KB.", required=True),
            _ASSETS,
            Param("fps", "integer", "Frame rate: 24, 25 or 30 (30)."),
            Param("dry_run", "boolean", "Check it and see its frames only — free, nothing is rendered."),
        ),
        _queued("media", "render-html"),
        read_only=False,
        open_world=True,
        shows_frames=True,
    ),
    action(
        "render_picture_from_page",
        "Render a picture from a page",
        "Make a picture from a page you write — a collage of the owner's photos with captions, a price "
        "card, a banner — taken as one PNG at its own size, in the background. Free. The page's root "
        "element carries data-composition-id=\"main\", data-width and data-height (the picture in pixels, "
        "up to 2400 a side); nothing needs to move. A page breaking a rule is refused at once with every "
        "problem and its place. " + _CDNS + " Returns a job id to show with sellerclaw_media; the finished "
        "PNG lands in the owner's files.",
        (
            Param("html", "string", "The whole page, up to 512 KB.", required=True),
            _ASSETS,
        ),
        _queued("media", "render-image"),
        read_only=False,
        open_world=True,
    ),
    action(
        "generate_speech",
        "Voice a text",
        "Voice a text, up to 2000 characters, and return the MP3's link and job id in this call; it is kept "
        "in the owner's files. Show it with sellerclaw_media, which plays it. Uses credits per 1000 "
        "characters, as list_media_models with task speech shows. A narrator under an edit needs no separate "
        "voice: edit_video voices each scene's say itself.",
        (
            Param("text", "string", "The words to voice, exactly as they should be said.", required=True),
            _VOICE,
            _VOICE_MODEL,
            _STYLE,
            _LANGUAGE,
        ),
        runs("media", "generate-speech"),
        read_only=False,
        open_world=True,
    ),
    action(
        "generate_music",
        "Make music",
        "Compose a piece of music from a description, in the background; it lands in the owner's files, "
        "ready for edit_video's music. lyria-2 (Standard) makes instrumental pieces of exactly 30 s; "
        "elevenlabs-music (Best) any length from 5 to 180 s, and sings when instrumental is false. Without "
        "model, the cheaper one that makes the length and vocals asked for. Uses credits per piece or per "
        "started minute, as list_media_models with task music shows. Returns a job id to show with sellerclaw_media.",
        (
            Param(
                "prompt", "string", "The genre, instruments, tempo and mood; the lyrics too when it sings.",
                required=True,
            ),
            Param("seconds", "integer", "Length in seconds, 5-180 (30; lyria-2 makes 30 only)."),
            Param("model", "string", "lyria-2 or elevenlabs-music; omit for the cheapest that fits."),
            Param("instrumental", "boolean", "false lets it sing (elevenlabs-music only)."),
        ),
        _queued("media", "generate-music"),
        read_only=False,
        open_world=True,
    ),
    action(
        "voice_over_video",
        "Lay a voice over a video",
        "Lay a voice over a video of up to a minute (100 MB), in the background: the clip's own sound dips "
        "under it, and a voice longer than the clip holds its last frame. Pass the words (text) or a voice "
        "already made with generate_speech (audio_url). Uses credits as voiced text. Returns a job id to show with "
        "sellerclaw_media.",
        (
            Param("video_url", "string", _VIDEO_URL_HELP, required=True),
            Param("text", "string", "The words to voice over it; either this or audio_url."),
            Param("audio_url", "string", "A voice made earlier with generate_speech (its audio_url), instead of text."),
            _VOICE,
            _VOICE_MODEL,
            _STYLE,
            _LANGUAGE,
        ),
        _queued("media", "voice-over"),
        read_only=False,
        open_world=True,
    ),
    action(
        "dub_video",
        "Dub a video",
        "Dub the owner's video (up to a minute, 100 MB) into another language, in three steps. prepare: "
        "the speech is transcribed with who says what, translated phrase by phrase to fit where each was "
        "said, voiced in catalog voices with the background kept, and a soundtrack preview made — a draft, "
        "in a minute or two. Show it with sellerclaw_media: the owner reads every phrase, listens to each "
        "voice and sees the lip-sync cost in credits. revise: a new draft from it with their changes — new "
        "wording for phrases (voiced as written, never shortened) or new voices for speakers; only what "
        "changed is voiced again. dub: the speaker's lips moved to the new voice, with subtitles — several "
        "minutes, using the credits the draft shows. Never run dub without the owner's explicit yes to the "
        "whole draft and its cost. Lips follow best with one face in the frame at a time; say so when "
        "several people are on screen at once.",
        (
            Param("step", "string", "Which step to run.", required=True, choices=("prepare", "revise", "dub")),
            Param("video_url", "string", "prepare: " + _VIDEO_URL_HELP),
            Param("target_language", "string", "prepare: ISO 639-1 code to dub into, e.g. de, es, ja."),
            Param("source_language", "string", "prepare: ISO 639-1 code of the speech; omit to detect it."),
            Param("draft_id", "string", "revise and dub: the draft's job id."),
            Param(
                "phrases", "array",
                "revise: phrases to reword, [{index, text}] — index is the phrase's number in the draft minus one.",
                items="object",
            ),
            Param(
                "voices", "object",
                "prepare or revise: voices by speaker letter, e.g. {\"A\": \"Maya\"}; usually left to the draft.",
            ),
            Param("voice_model", "string", "prepare: a speech model id (task speech); omit for the default."),
            Param(
                "lipsync_model", "string",
                "dub: a lip-sync model id (task lipsync); omit for the default. Pro suits close-ups.",
            ),
        ),
        _dub,
        read_only=False,
        open_world=True,
    ),
)
