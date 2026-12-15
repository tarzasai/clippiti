# Operations and Troubleshooting

## Local Development Commands

Create and activate environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Run app:

```bash
PYTHONPATH=src ./.venv/bin/python -m clippiti https://www.twitch.tv/example_channel best
```

Run tests:

```bash
PYTHONPATH=src ./.venv/bin/python -m pytest -q
```

## Runtime Health Checklist

- `streamlink` Python package is importable in the active environment
- `ffmpeg` is installed and in `PATH` (or `general.ffmpeg_path` is correct)
- stream resolution succeeds
- local playlist is created under `<workdir>/sessions/<session_id>/live.m3u8`

## Typical Failures

- Stream resolution error:
  - URL is offline/private/invalid
  - provider-specific authentication or restrictions
  - invalid Streamlink arguments after `--`
- Buffer startup timeout:
  - stream unavailable
  - ffmpeg invocation issue
- Playback issues:
  - mpv runtime or graphics driver issue
  - invalid mpv option override
- Rotated recording or clip plays un-rotated in some players:
  - A rotation is saved as a lossless display-rotation flag. With `auto_remux_to_mp4` disabled, a rotated recording or clip is written as `.mkv`, whose rotation flag is ignored by some players (notably VLC), while mpv and thumbnailers honor it. Enable `auto_remux_to_mp4` (in the `recording` or `clip` config section) to get a `.mp4`, whose rotation flag is honored everywhere. See "Output Formats" in the configuration doc.
- No desktop notification after saving a snapshot, clip, or recording:
  - `desktop-notifier` backend unavailable (e.g. no notification daemon on DBus); Clippiti falls back to an OSD message for clips and recordings
  - Snapshot notifications are debounced: several snapshots taken in quick succession produce a single "N snapshots saved" notification

## Logging Tips

Use `--verbose` to include startup and process diagnostics. Verbose runs also log mpv's warnings and errors (`mpv[warn] ...`), the buffer ffmpeg's warnings such as timestamp discontinuities (`ffmpeg segmenter: ...`), Streamlink's per-segment debug output, and an A/V offset sample every 10 s (`av-sync: ...`). Streamlink's output is high-volume, so expect large logs on long sessions.

Regardless of `--verbose`, Clippiti checks the live player's audio/video offset every second and logs a warning when audio stays more than 0.5 s behind or ahead of the video for 3 s (and an info line when it recovers). If the audio is audibly out of sync but no such warning appears, the player is in sync with the stream's timestamps and the offset comes from upstream (Streamlink, or the stream itself).

When launched from Lurkiti with debug logging enabled, Lurkiti passes `--verbose` and keeps the output in a log under `<tmp>/lurkiti/`.

When debug logs are enabled, stderr logs for remux commands may be written next to the output files and can be inspected after failures.
