---
name: sellerclaw-media
description: "Use when the user wants product images, videos, voices or music made through SellerClaw — generate a photo, edit or combine the owner's photos, make a product video, cut their clips and photos into a finished video or ad, a collage, a voice-over, music, dub a video into another language, or pick the model and its settings."
---

# SellerClaw — images, videos, voice and music

Generating an image, a video, a voice or music costs the owner credits; the price depends on the
model. Editing their clips and photos and rendering a page are free — only a narrator's words are
charged, as voiced text. Say how many credits a step uses before running it.

## The owner's own files

- Files they attach in this chat: `save_attached_files` first — it stores them in their SellerClaw
  files and returns the links every other tool takes.
- Files already there: `list_files` (`category` image, video or audio). To let them pick in order,
  open `sellerclaw_media_studio` with `task` "files"; their pick comes back as a message with each
  file's link.

## Make a finished video from them

- Look at a clip before cutting it: `see_video_frames` returns a picture of its frames, each stamped
  with its time.
- `edit_video` cuts clips and photos into one video: scenes of shots, a `frame` (9:16 for Reels,
  TikTok and Shorts), each scene's `say` for the narrator, `captions`, texts in the style `title`,
  `caption`, `price` or `cta`, `music` from their files, a `logo`. Send `dry_run` true first — free,
  it lists every problem with its place — then the same request without it.
- To change a finished video, send the same request with the change: phrases already voiced use no
  credits again.
- A layout no edit draws — motion text, a product card: `render_video_from_page` renders a page you
  write; a collage or a price card as a picture: `render_picture_from_page`. Both check with
  `dry_run` or refuse at once, with every problem named.

## Voice, music, dubbing

- A voice from a text: `generate_speech`, ready in the call. Voices are in `list_media_models` with
  `task` speech, each with a sample — offer a few when the owner has not chosen.
- A voice over a finished video: `voice_over_video`.
- Music: `generate_music`; it lands in their files, ready for `edit_video`'s `music`.
- Dubbing into another language: `dub_video` — `step` prepare makes a draft the card shows the owner;
  revise applies their changes; dub runs only after their explicit yes to the whole draft and its
  cost in credits.

## Generate from a description

- One image you need now, e.g. a product photo: `generate_image`, which returns its link.
- From the owner's photos — change one, or combine up to six: `edit_image` with their links.
- Several images, or versions to choose from: `generate_images` runs in the background.
- A video, from a description or a photo: `generate_video`, in the background; `count` makes up to
  three versions.
- Without a `model`, the owner's default is used. `list_media_models` lists the models, their
  prices and settings; pass `params` only with a `model`.

## Show it

- Background jobs: open `sellerclaw_media` with their job ids and end your turn — each result fills
  in on the card as it finishes, and its link reaches you with the owner's next message. Don't send
  the request again: that starts and bills another one.
- Without the card, read them with `list_media_jobs`. A failed edit or page says what to fix.
- When the owner wants to choose the quality, price or settings themselves, open
  `sellerclaw_media_studio`.

## Use it

A finished image's link goes straight into `update_listings` (images) or `update_products`. To keep
a picture from elsewhere, `save_file_from_url`.
