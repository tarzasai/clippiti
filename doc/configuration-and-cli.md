# Configuration and CLI

## CLI Interface

`clippiti <url> <quality> [options] [-- <streamlink args>]`

`<quality>` accepts a comma-separated fallback list (e.g. `720p,best`); each candidate is tried in order and the first available stream is used. Since plugins name their variants inconsistently, a resolution without an exact match also matches any variant of the same height, highest frame rate first (e.g. `720p` picks `720p60`, `720p30` or `720p_alt`); other names must match exactly.

Options:

- `--mpv`: additional mpv options (YAML mapping or key=value pairs); `mute=yes` starts playback muted (toggle it later as usual)
- `--config`: explicit config file path
- `--workdir`: explicit runtime workdir path
- `--verbose`: debug logging
- everything after a `--` separator is forwarded to Streamlink's own argument parser

Example (Twitch):

```bash
clippiti https://www.twitch.tv/example_channel best --mpv "vf=hflip" -- --retry-max 5 --twitch-disable-ads
```

Example (YouTube):

```bash
clippiti https://www.youtube.com/watch?v=dQw4w9WgXcQ best
```

## Config Resolution Order

1. `--config <path>`
2. user config location (`clippiti.yaml`) if it already exists
3. `<workdir>/config.yaml` if it already exists
4. fallback to `<workdir>/config.yaml` (or `./clippiti.yaml` when no workdir)

Typical user config locations:

- Linux: `~/.config/clippiti.yaml`
- Windows: `%APPDATA%\clippiti.yaml`
- macOS: `~/Library/Application Support/clippiti.yaml`

Default workdir:

- `/tmp/clippiti`

## Main Config Sections

- `general`
  - `ffmpeg_path`, `segment_seconds`, `window_segments`, `controls_area`, `controls_resize_debounce_ms`, `controls_position`, `mpv_options`
  - `controls_position` accepts one of: `top-left-horizontal`, `top-left-vertical`, `top-right-horizontal`, `top-right-vertical`, `bottom-left-horizontal`, `bottom-left-vertical`, `bottom-right-horizontal`, `bottom-right-vertical` (default `bottom-right-vertical`); an unknown value falls back to the default.
  - `mpv_options` defaults to `hwdec: auto-copy` and `vd_lavc_threads: 4`; see [Resource Footprint](resource-footprint.md) for the rationale.
- `streamlink`
  - `default_args` (string of Streamlink options, merged before any `--` passthrough args)
- `clip`
  - `dir`, `default_duration`, `filename_format`, `auto_remux_to_mp4`, `notify`
- `recording`
  - `dir`, `filename_format`, `auto_remux_to_mp4`, `notify`
- `snapshot`
  - `dir`, `filename_format`, `notify`
- `notify` (default `true`) shows a desktop notification with an "Open folder" action when a file is saved. When disabled, clips and recordings report the saved file on the OSD instead, and snapshots show only the OSD thumbnail.

## Output Formats

Both **recordings** and **clips** share the same container-selection logic, driven by a per-feature `auto_remux_to_mp4` flag (`recording.auto_remux_to_mp4`, `clip.auto_remux_to_mp4`) and whether the view was rotated.

Recordings always capture to **MPEG-TS (`.ts`)** first. TS is chosen for capture because it is a streaming container with no index/`moov` written at the end: if the app crashes or is killed mid-recording, the partial `.ts` is still fully playable, and the source is already TS-based (HLS segments) so the write is a pure stream copy. Clips are extracted from the live buffer through the same path.

The final container depends on the flag and rotation state (recording rotation is captured when it starts and is blocked while recording; clip rotation is captured when the clip is taken):

| `auto_remux_to_mp4` | rotated | final file |
| --- | --- | --- |
| `false` | no | `.ts` (kept as captured) |
| `true` | no | `.mp4` (lossless `-c copy` remux, `+faststart`) |
| `true` | yes | `.mp4` with a display-rotation flag |
| `false` | yes | `.mkv` with a display-rotation flag |

Defaults differ: `recording.auto_remux_to_mp4` defaults to `false` (keep the raw `.ts`), while `clip.auto_remux_to_mp4` defaults to `true` (keep the shareable `.mp4`).

A rotation is stored as a lossless **display-rotation flag** (via ffmpeg `-display_rotation`, `-c copy`), never a re-encode. MPEG-TS cannot carry that flag, so a rotated output must use a container that can:

- With auto-remux enabled it becomes `.mp4`.
- With auto-remux disabled it falls back to `.mkv` (also lossless and rotation-capable) so the user still avoids an unwanted `.mp4`.

### Player support for the rotation flag

- **`.mp4`** stores rotation in the track display matrix, which is honored by essentially all players (mpv, VLC, browsers, QuickTime) and file-manager thumbnailers.
- **`.mkv`** stores rotation in the Matroska projection element. mpv and ffmpeg-based thumbnailers apply it, but **some players (notably VLC) ignore it** and show the video un-rotated.

If a rotated recording or clip must play correctly in VLC, enable `auto_remux_to_mp4` so the output is `.mp4`.


