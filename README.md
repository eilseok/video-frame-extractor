# Video Frame Extractor — Keyframes, SRT Caption Frames & Contact Sheet for AI

Extract keyframes, scene cuts, evenly spaced frames, or one frame per SRT/VTT caption from a **direct video file link** (MP4, MOV, WEBM, MKV, M4V, TS). Every frame is saved as an image with a public URL and its timestamp, and every video returns one AI-ready JSON row plus a labeled contact sheet PNG.

**Direct file links only — YouTube, TikTok, Instagram, Facebook, X, Vimeo, Twitch and other platform page links are not supported.** This Actor never downloads, scrapes or logs into those sites. Paste a direct link to a video file you are allowed to process.

## What you get

- **One dataset row per video** — status, duration, resolution, fps, codec, and every delivered frame with `timestamp`, `timestampSec`, `sceneScore`, `sharpness`, `key`, `url`, `width`, `height`, `bytes` and `caption`.
- **Frame images in the key-value store** — JPG, PNG or WEBP at up to 1280 px wide by default (original resolution optional), with a stable public URL per frame.
- **A labeled contact sheet PNG** — up to 4 columns, timestamp under each frame.
- **Per-caption frames** — in `captions` mode the SRT/VTT cue text is attached to the frame taken at the cue midpoint, so a lecture or webinar becomes slide-like frames with its transcript.

## What it costs

| Example video | Source size | Frames | You pay |
|---|---:|---:|---:|
| 30 s 1080p | 30 MB | 8 | **$0.021** |
| 1 min 1080p | 60 MB | 12 | **$0.036** |
| 5 min 1080p | 300 MB | 20 | **$0.120** |
| 10 min 1080p | 600 MB | 24 | **$0.216** |

- **$1.50 per 1,000 frames** ($0.0015 per saved frame, FREE tier).
- **$0.00030 per started MB of source video** — the same as **$0.30 per GB** (1 MB = 1,000,000 bytes, rounded up).
- **Failed videos are free.** Nothing is charged unless at least one frame was saved and delivered. The run-level `apify-actor-start` event (about $0.0002) applies once per run.

## Quick start

1. Paste one or more **direct video file URLs** in `Video file URLs` (for example `https://your-bucket.s3.amazonaws.com/clip.mp4`).
2. Choose a `mode` — `auto` works for most videos (scene cuts plus evenly spaced frames). Use `captions` and paste your SRT/VTT in `SRT/VTT captions` for one frame per subtitle cue.
3. Click **Start**. Open the **Output** tab: one row per video, frame image URLs inside `frames`, the contact sheet URL in `contactSheetUrl`, and the images themselves under the run's key-value store.

Example input:

```json
{
  "videoUrls": ["https://your-bucket.s3.amazonaws.com/clip.mp4"],
  "mode": "auto",
  "frameCount": 12
}
```

Example input for captions:

```json
{
  "videoUrls": ["https://your-bucket.s3.amazonaws.com/lecture.mp4"],
  "mode": "captions",
  "captionsText": "1\n00:00:01,000 --> 00:00:04,000\nFirst caption\n\n2\n00:00:04,500 --> 00:00:08,000\nSecond caption"
}
```

## Extraction modes

| Mode | What it does |
|---|---|
| `auto` | Frame at the start, then the strongest scene cuts (above `sceneThreshold`), topped up with evenly spaced frames until `frameCount` frames are planned. |
| `keyframes` | Scene-cut frames only (strongest cuts first, capped by `maxFramesPerVideo`, returned in time order). |
| `count` | N evenly spaced frames (`frameCount`), placed at the middle of N equal slices of the video (or of your time window). |
| `interval` | One frame every `intervalSeconds`, starting at the window start. |
| `timestamps` | One frame at each timestamp you list. Accepts `90`, `1:30`, `00:01:30.500` (comma decimals also work: `00:00:01,500`). Timestamps outside the video are skipped with a warning. |
| `captions` | One frame at the midpoint of every SRT or VTT cue in `captionsText`; the cue text, start and end are attached to that frame. |

All modes honor `startTimeSec` / `endTimeSec` (optional window), `maxFramesPerVideo` and `maxSourceSizeMb`.

## Input fields

| Field | Type | Default | Description |
|---|---|---|---|
| `videoUrls` | string[] | — (required) | Direct http(s) links to video files (MP4, MOV, WEBM, MKV, M4V, TS), up to 50. Platform page links are rejected. |
| `mode` | string | `auto` | `auto`, `keyframes`, `count`, `interval`, `timestamps` or `captions`. |
| `frameCount` | integer 1–100 | `12` | Target frame count for `auto` and `count`. |
| `intervalSeconds` | number ≥ 0.1 | `10` | Step for `interval` mode. |
| `timestamps` | string[] | — | Times for `timestamps` mode: `90`, `1:30`, `00:01:30.500`. |
| `captionsText` | string | — | SRT or WebVTT text for `captions` mode (LF/CRLF, BOM, comma or dot milliseconds, overlapping cues are fine). |
| `startTimeSec` | number | — | Optional time window start (seconds). |
| `endTimeSec` | number | — | Optional time window end (seconds). |
| `sceneThreshold` | number 0.05–0.9 | `0.30` | ffmpeg scene score threshold for `auto` and `keyframes`. Lower = more cuts. |
| `maxFramesPerVideo` | integer 1–300 | `40` | Hard cap on frames per video in every mode. |
| `imageFormat` | `jpg` \| `png` \| `webp` | `jpg` | Image format of the saved frames. |
| `maxWidth` | integer 0–4096 | `1280` | Width cap in pixels; height follows the aspect ratio (even number). `0` = original resolution. |
| `jpegQuality` | integer 2–12 | `3` | 2 = highest quality, 12 = smallest file. For WEBP this is mapped to a 10–100 quality value. |
| `contactSheet` | boolean | `true` | Build a labeled PNG contact sheet of the delivered frames. |
| `maxSourceSizeMb` | integer 10–3000 | `500` | Larger files are skipped with a `TOO_LARGE` row and are not charged. |

## Output

### Dataset row (one per video)

| Field | Type | Description |
|---|---|---|
| `videoUrl` | string | The URL that was processed. |
| `status` | string | `succeeded`, `failed` or `skipped`. |
| `mode` | string | Mode used for this video. |
| `durationSec`, `width`, `height` | number / integer | Source video facts (null on failed rows). |
| `frameCount` | integer | Frames that were saved and delivered (this is what gets billed). |
| `framesRequested` | integer | Frames that were planned for extraction. |
| `frames` | array | Frame objects (see below). |
| `contactSheetUrl` | string \| null | Public URL of the contact sheet PNG. |
| `contactSheet` | object \| null | `key`, `url`, `columns`, `rows`, `width`, `height`, `bytes`. |
| `errorCode`, `errorMessage`, `error` | string \| object \| null | Error code, message and `{code, message}` object (null when succeeded). |
| `video` | object \| null | `durationSec`, `width`, `height`, `fps`, `codec`, `sizeBytes`, `bitRate`. |
| `billed` | object | `frames` (frame-extracted count), `sourceMb` (video-mb count, started MB rounded up), `sourceGb`, `started` (true when the video was billable), `estimatedUsd` (user price estimate, excluding the run start event). |
| `warnings` | string[] | Non-fatal notes, e.g. timestamps outside the video range that were skipped. |

Frame object:

```json
{
  "index": 0,
  "timestampSec": 0.0,
  "timestamp": "00:00:00.000",
  "sceneScore": null,
  "sharpness": 23.2,
  "key": "frames/0/0001-00-00-00.000.jpg",
  "url": "https://api.apify.com/v2/key-value-stores/<storeId>/records/frames%2F0%2F0001-00-00-00.000.jpg",
  "width": 1280,
  "height": 720,
  "bytes": 41234,
  "caption": null
}
```

- `sceneScore` — ffmpeg scene score (0–1) for frames chosen by `auto` / `keyframes`; `null` otherwise.
- `sharpness` — standard deviation of an edge filter on the grayscale frame (higher = more edge energy). Useful to pick the least blurry frame of a slide.
- `caption` — in `captions` mode: `{"startSec": 1.0, "endSec": 4.0, "text": "First caption"}`; `null` otherwise.

### Key-value store layout

- `frames/<videoIndex>/<frameNumber>-<HH>-<MM>-<SS>.<mmm>.<ext>` — one image per delivered frame, e.g. `frames/0/0001-00-00-02.500.jpg`.
- `contact-sheet-<videoIndex>.png` — the labeled contact sheet.

Video indexes follow the order of `videoUrls` (0-based), so failed URLs keep their index.

## Pricing

| Event | Kind | FREE | BRONZE | SILVER | GOLD | Charged when |
|---|---|---:|---:|---:|---:|---|
| `frame-extracted` (primary) | custom | $0.0015 | $0.0014 | $0.0012 | $0.0010 | Per saved frame, after the image is stored and the dataset row is pushed. |
| `video-mb` | custom | $0.00030 | $0.00028 | $0.00025 | $0.00024 | Per started MB of the source video (rounded up), once per video that returned at least one frame. |
| `apify-actor-start` | synthetic | ~$0.0002 | ~$0.0002 | ~$0.0002 | ~$0.0002 | Once per run. |

- **Why `video-mb` and not `video-gb`:** `Actor.charge(event_name, count=...)` in the Apify Python SDK takes an **integer** `count` (and the "Charge events in Actor run" API expects an integer count), so a fractional GB count such as `0.0043` cannot be charged. Billing per started megabyte keeps the exact same price ($0.00030 per MB = $0.30 per GB) with integer counts. `sourceMb = ceil(sizeBytes / 1,000,000)`.
- **GOLD tier source price** is $0.24/GB ($0.00024 per MB): 80% of $0.22 would be $0.176, below the $0.18/GB GOLD data-transfer cost, so the GOLD tier would lose money on large videos.
- **Charging order:** after a video's row is pushed, `frame-extracted` is charged for the saved frames, then `video-mb` for the source size. If the user's max total charge is reached (`ChargeResult.eventChargeLimitReached`), the run stops and the remaining URLs are written as `skipped` / `USER_LIMIT_REACHED` rows without any charge.
- **Nothing is charged** for invalid URLs, unsupported platform links, HEAD failures, non-video responses, files above `maxSourceSizeMb`, undecodable files, empty windows or 0-frame results.

Estimated developer margin on the examples above (FREE tier; platform cost model: external data transfer $0.20/GB, 2 GB memory at ~30× realtime decode, key-value store and dataset writes):

| Example | You pay | Platform cost (est.) | Profit (est.) | Margin of the 80% net revenue |
|---|---:|---:|---:|---:|
| 30 s 1080p, 30 MB, 8 frames | $0.021 | $0.0066 | $0.0102 | 61% |
| 1 min 1080p, 60 MB, 12 frames | $0.036 | $0.0129 | $0.0159 | 55% |
| 5 min 1080p, 300 MB, 20 frames | $0.120 | $0.0622 | $0.0338 | 35% |
| 10 min 1080p, 600 MB, 24 frames | $0.216 | $0.1235 | $0.0493 | 29% |

These platform costs are estimates from Apify's published unit prices; check the run's Billing tab for measured values. Frame-only pricing would lose money on long videos, which is why the source MB event exists.

### Monetization setup in Apify Console

`.actor/pay_per_event.json` is a draft in the same shape as the Apify template example (`<event>: {eventTitle, eventDescription, eventPriceUsd}`), with the FREE-tier flat prices. In **Console → Actor → Publishing → Monetization**:

1. Pricing model: **Pay per event**.
2. Add both events from `.actor/pay_per_event.json`; mark `frame-extracted` as the **primary event**.
3. Enter the four discount-tier prices from the table above (actor pricing API fields: `eventTieredPricingUsd` per tier, `isPrimaryEvent`; these fields are not part of the template `pay_per_event.json` example, so set them in the Console/API).
4. Keep `apify-actor-start` enabled with its default price; the `apify-default-dataset-item` synthetic event can be removed (there is only one dataset row per video).
5. Set `minimalMaxTotalChargeUsd` to **$0.01** (covers the start event plus one frame).

## Limits and unsupported links

- **Not supported:** YouTube, TikTok, Instagram, Facebook, X/Twitter, Vimeo, Twitch and Netflix page links (`UNSUPPORTED_PLATFORM_PAGE`, no request is made to those sites, nothing is charged). This is a deliberate v1 limit: the Actor does not download or scrape platform pages.
- **Not supported:** live streams, DRM-protected media, login/cookie-protected URLs. A signed URL with a token in the query string works if it is a direct video file.
- Up to **50 URLs** per run and **500 MB** per file by default (`maxSourceSizeMb`).
- Timeouts: 30 s for the HEAD check (one retry on network errors and 5xx), and for ffmpeg/ffprobe `max(120 s, 2 s × source MB)` per call (capped at 30 min). A stalled download ends that video with `DOWNLOAD_STALL` and costs nothing.
- Only one video stream is used per file (the first real video stream; cover art in audio files is ignored).

## Permissions

This Actor is designed for **Limited permissions** (the default for new Actors — verify it in Console → Actor → Settings → Actor permissions). It only reads its own input and writes to its own default key-value store and dataset. It has no access to your other Apify data, uses no proxy and calls no external APIs.

## Use cases

- **Vision LLM input** — send `frames[].url` to GPT-4o, Claude or Gemini with `timestamp` labels instead of uploading a whole video.
- **Video RAG** — `captions` mode pairs each frame with its transcript text, giving one chunk per subtitle cue.
- **Lecture / webinar to slides** — one frame per caption cue or N evenly spaced frames, plus a contact sheet to skim.
- **Storyboards and contact sheets** — scene-cut keyframes and a labeled grid for editors and reviewers.
- **Thumbnails and previews** — exact timestamps at the original or 1280 px resolution as JPG/PNG/WEBP.

## FAQ

**Can I pass a YouTube or TikTok link?**
No. Platform page links are rejected with `UNSUPPORTED_PLATFORM_PAGE` and nothing is charged. Use a direct video file link (MP4, MOV, WEBM, MKV, M4V, TS) that you are allowed to process.

**Which links work?**
Any `http://` or `https://` link that serves the video file itself — object storage (S3, GCS, R2), a CDN, your own server, or a signed URL. The response must be `video/*` (or `application/octet-stream`) and decodable by ffmpeg.

**How does `auto` choose its frames?**
It starts with the first frame (or the window start), adds the strongest scene cuts above `sceneThreshold`, then fills the remaining slots up to `frameCount` with evenly spaced frames, keeping at least 0.15 s between frames.

**What are `sceneScore` and `sharpness`?**
`sceneScore` is ffmpeg's scene-change score (0–1) for frames picked by `auto` or `keyframes`. `sharpness` is the standard deviation of an edge filter on the grayscale frame — higher means more edge energy, which helps pick the clearest frame of a slide.

**Are failed videos charged?**
No. Charges are applied only after at least one frame is saved and the dataset row is pushed. Errors, skipped files and empty results cost nothing apart from the run's start event.

**What happens when my spending limit is reached?**
The run stops after the current video. Remaining URLs are written as `skipped` rows with error code `USER_LIMIT_REACHED`.

**Can I read a video from my own Apify key-value store?**
Not in v1. Upload the file to any HTTP-accessible location and pass its direct URL.

## Development and local tests

Requirements: Python 3.12, `ffmpeg` and `ffprobe` on the PATH.

```bash
pip install -r requirements.txt -r tests/requirements-dev.txt
python -m pytest
```

The tests cover timestamp parsing, SRT/VTT parsing (BOM, CRLF, overlaps, cue settings), every extraction mode, URL blocking, HEAD/404/non-video/too-large handling, charge planning, margin arithmetic and full end-to-end runs against `samples/sample.mp4` through a local HTTP server with real ffmpeg.

To run the Actor locally with the Apify SDK's local storage, put an `INPUT.json` in `storage/key_value_stores/default/` and run:

```bash
APIFY_LOCAL_STORAGE_DIR=./storage python -m src
```

Project layout:

```
.actor/            actor.json, input/output/dataset schemas, pay_per_event.json draft
src/main.py        orchestration: input options, frame planning, dataset rows, Apify sink
src/extract.py     URL validation, HTTP HEAD probe, ffprobe, scene scan, frame grab
src/captions.py    SRT/VTT parser
src/timeparse.py   timestamp parsing and formatting
src/sheet.py       contact sheet builder and image statistics (Pillow)
src/pricing.py     pay-per-event prices, charge plan, margin arithmetic
samples/sample.mp4 7-second test clip used by the tests and the input prefill
tests/             pytest suite
```

**Sample video:** `samples/sample.mp4` (7.0 s, 640×360, 24 fps, H.264, 97 KB) has three hard-cut scenes — SMPTE color bars, a title card and a test pattern — generated with ffmpeg's built-in test sources (`smptebars`, `color` + `drawtext`, `testsrc2`). It contains no third-party footage.

Public sample URL used in the input prefill:
`https://raw.githubusercontent.com/eilseok/video-frame-extractor/main/samples/sample.mp4`

## Keywords

video frame extractor, extract frames from video, keyframe extractor, scene detection, video to images, video thumbnail, contact sheet, storyboard, video to slides, srt frames, caption frames, video RAG, vision model, GPT-4o, Claude, Gemini, multimodal, MP4, ffmpeg API
