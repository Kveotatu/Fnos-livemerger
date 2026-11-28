
# fnos-livemerger

> Live stream VOD stitching & ASS subtitle burn-in — packaged as a Feiniu fnOS (`.fpk`) application.

A small, dependency-free web tool that concatenates split livestream recordings and can
burn ASS danmaku subtitles into the picture, with each subtitle segment automatically
offset to match its corresponding video segment.

[English](README.en.md) | [简体中文](README.md)

## Features

- **Two stitching modes**
  - *Lossless concat* (`-c copy`) — near-instant, no re-encoding, no subtitle support
  - *Re-encode + burn-in* — burns ASS subtitles into the video, subtitle timelines auto-offset per segment
- **Automatic ASS timeline offsetting** — multi-part recordings with multi-part subtitle files
  are merged with the correct accumulated offset
- **Honest encoder detection** — probes device nodes *and* runs a real 1-second encode,
  so hardware encoders that are compiled in but unusable are filtered out with a reason
- **Browser UI, no desktop GUI** — browse NAS volumes, pick files, submit jobs, watch
  live progress, cancel mid-encode
- **Zero third-party Python packages** — standard library only, nothing to `pip install`
- **fpk-native** — follows the official fnOS package layout, installs from App Center

![UI Preview](ui-preview.png "Web UI of Livemerger")

## Requirements

| Item | Value |
| --- | --- |
| Device | Feiniu fnOS NAS, x86_64 |
| FFmpeg | System `/usr/trim/lib/mediasrv/ffmpeg` — verified on `ffmpeg version 8.1.1-mediasrv` |
| libass | **Required for subtitle burn-in** — verified present on the reference device |
| ffprobe | Same directory as ffmpeg (falls back to parsing `ffmpeg -i` if missing) |
| Python | Python 3, built into fnOS |
| Port | `18085` |

Run the bundled health check first — it reports everything in one shot:

```bash
bash tools/check-env.sh

```

It checks, in the same order the app searches: architecture, candidate ffmpeg binaries and
versions, **libass availability**, **usable H.264 encoders**, ffprobe presence, shared-library
dependencies (whether the binary can be copied elsewhere), installed fonts, and `/dev/dri`.

## Installation

### Option 1 — App Center, manual install (recommended)

1. Download `livemerger-1.0.0.fpk`
2. fnOS → **App Center → “Manual install”** (bottom-left) → upload the `.fpk`
3. Follow the wizard (it explains the ffmpeg and root-permission implications)
4. A desktop icon appears; open it

> 
> The shipped package is **unsigned** (`fnpack build --nosign`), which is intended for
> local/self-use debugging. It will not pass App Store review.

### Option 2 — Build it yourself

**Build on the NAS, not on Windows.** The fnpack 1.3.3 *Windows* binary currently fails during
compression with `sync ... Access is denied` (verified: directory ACLs, `FlushFileBuffers`,
alternate drives and alternate `TMP` all check out — the Linux binary builds the same project
first try).

```
# On the NAS over SSH
curl -o /root/fnpack https://static2.fnnas.com/fnpack/fnpack-1.3.3-linux-amd64
chmod +x /root/fnpack

cd /path/to/fnos-livemerger
/root/fnpack build --nosign      # unsigned, for local use
```

Output: `livemerger.fpk` (~29 KB). Drop `--nosign` once a developer certificate is imported:

```
fnpack cert import -key developer.key -crt developer.crt
fnpack cert status
```

## Usage

1. Open the app, browse to your recordings under `/vol1`, `/vol2`, …
2. Tick the video segments → **Add to video list**; do the same for `.ass` files
3. Reorder with **Up / Down / Sort by filename** (natural sort, so `part2` precedes `part10`)
4. Pick format, encoder, CRF and speed, then set the output path
(left blank → `merged_output.*` next to the first video)
5. **Start** — progress bar and live log; **Stop** cancels the job and kills ffmpeg

## Output settings that actually matter

On a box with no GPU passthrough (`/dev/dri` absent, no `/dev/nvidia0`), `h264_qsv`,
`h264_nvenc` and `h264_amf` are compiled in but **cannot run** — the app filters them out
automatically and exposes the reason via a tooltip on the status badge.

That leaves pure CPU encoding, where preset choice dominates:


| Setting | Recommended | Why |
| --- | --- | --- |
| Encoder | `libx264` | only usable option without GPU passthrough |
| Preset | `veryfast` | roughly 1.5–2× realtime; `medium` can be 5 h+ for a 3 h 1080p VOD |
| CRF | `23`–`25` | CRF 20 wastes a lot of bitrate on VOD content |
| Container | `MP4` | FLV cannot hold HEVC/PCM streams |

Use *lossless concat* whenever subtitles are not needed — it completes in seconds and
costs no CPU.

## Repository layout (fnOS package spec)

```
fnos-livemerger/
├── manifest                 # key=value plain text, NOT JSON
├── ICON.PNG                 # 64×64
├── ICON_256.PNG             # 256×256
├── config/
│   ├── privilege            # run-as: root
│   └── resource             # {} — no extra capabilities declared
├── cmd/                     # 9 lifecycle scripts (only `main` has logic)
│   └── main                 # start / stop / status
├── wizard/
│   └── install              # JSON install-wizard steps
├── app/                     # copied to $TRIM_APPDEST on install
│   ├── ui/
│   │   ├── config           # iframe desktop entry, port 18085
│   │   └── images/          # entry icons
│   └── server/
│       ├── main.py          # web server + stitching pipeline
│       ├── bin/             # optional: drop a full static ffmpeg here
│       └── fonts/           # optional: create this and add fonts for ASS styles
├── tools/check-env.sh       # one-shot environment health check
├── build.sh                 # validates JSON/shell/python/port, then packs
└── README.md
```

## Notes & caveats

1. **Hardware encoders ≠ available encoders.** `ffmpeg -encoders` only reports compile-time
support. The app additionally checks device nodes and runs a real encode before listing one.
2. **Lossless concat is strict** — all segments must share identical codec parameters,
otherwise it fails; use re-encode instead.
3. **Run as root by default**, so it can read and write anywhere under your volumes.
For redistribution, switch `config/privilege` to `run-as: package` and handle directory
authorization, then re-verify ACL access to your media.
4. **Missing fonts render as tofu** — libass does not fail on a missing font; it silently
draws blank glyphs and still exits 0. Put the fonts used by your ASS styles into
`app/server/fonts/` (the code passes `fontsdir` automatically when that directory exists).

## Troubleshooting


| Symptom | Cause / fix |
| --- | --- |
| No desktop icon after install | `systemctl restart trim_app_center.service` |
| App opens in a browser tab instead of a window | entry `type` must be `iframe` |
| Won't start, status stuck at stopped | tail `/var/apps/livemerger/var/livemerger.log` |
| Badge says ffmpeg not found | put an ffmpeg in `app/server/bin/` or install one system-wide |
| Subtitle option refused, libass missing | replace ffmpeg with a build that includes libass |
| FLV lossless concat fails | source is HEVC/PCM — use MP4/MOV or re-encode |
| Danmaku misplaced | enable auto-offset, and keep subtitle count aligned with video count |
| Danmaku renders as boxes | missing font — see note 4 |

## Background

Made by AI

Originally a Windows Tkinter desktop tool. Since fnOS apps run as a background service rendered
in a browser window — and the NAS has no X11 display, so `tk.Tk()` raises
`_tkinter.TclError: no display name and no $DISPLAY` — the GUI was replaced with a web UI.

The core algorithm is unchanged: natural sort, ASS time parsing/formatting, UTF-8/BOM/GBK
subtitle decoding, multi-segment offset merging, concat-list generation, lossless copy,
per-encoder argument mapping, and progress parsing from `time=` markers.

## License

MIT
