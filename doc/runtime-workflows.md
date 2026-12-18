# Runtime Workflows

This document summarizes the main application workflows.

## 1. Startup and Playback

```mermaid
sequenceDiagram
    participant User
    participant Main as __main__.py
    participant SL as Streamlink API
    participant Buffer as Buffer Engine
    participant UI as UI App

    User->>Main: clippiti <url> <quality>
    Main->>Main: load/normalize config
    Main->>SL: resolve_stream(url, quality, args)
    SL-->>Main: stream + plugin + author + title + category
    Main->>UI: run_app(startup_task=...)
    UI->>Buffer: start_single_session_pipeline(...)
    Buffer-->>UI: runtime with local playlist path
    UI->>UI: set_media_source(live.m3u8)
```

## 2. Quality Switch

The variants offered by the stream are stored at startup (highest first; aliases such as `best`/`worst` and audio-only streams are left out). Pressing `Q` opens a rotating picker centered on the current quality: `Up`/`Down` (or the mouse wheel) rotate the list, `Enter` applies, `Esc` cancels. Switching is refused while recording, and recording cannot start while a switch is in progress.

```mermaid
sequenceDiagram
    participant User
    participant UI
    participant Switcher as QualitySwitcher
    participant SL as Streamlink API
    participant Pump as Stream pump
    participant FF as ffmpeg (HLS buffer)

    User->>UI: Q, pick a variant, Enter
    UI->>Switcher: switch(variant)
    Switcher->>SL: open the variant stored at startup (background thread)
    Note over Pump,FF: old variant keeps playing meanwhile
    Switcher->>Pump: replace_stream(new stream)
    Pump->>FF: old stream up to its next frame start, then the new stream
    UI->>User: OSD "Quality: <variant>" (or "Could not switch")
```

The same ffmpeg process keeps running, so the buffer, playlist and player are not restarted; mpv picks up the resolution change in-band. The cut happens at an MPEG-TS packet boundary, right before an access unit delimiter of the old stream, so no truncated frame reaches the decoder. The streams resolved at startup are reused, so a switch skips the plugin lookup; only if the stored stream fails to open (e.g. an expired playlist URL) is the stream resolved again. If the new variant still cannot be opened, nothing changes. Reconnects always resolve again: they reopen the current variant, falling back to the CLI `<quality>` list if it disappeared. The window title shows the current variant (`[twitch · 720p60]`) and follows switches and fallbacks.

Stream metadata (title, category) is kept current: every reconnect lookup updates it, and a background thread looks the stream up again every 60 seconds. Changes update the window title and the names of clips, recordings and snapshots saved afterwards; failed refreshes are ignored (reconnects handle a stream that is really gone).

Clips taken from a buffer range spanning a switch contain both resolutions.

## 3. Clip Export

```mermaid
sequenceDiagram
    participant User
    participant UI
    participant Clip as Clip Service
    participant Queue as Remux Queue

    User->>UI: Open clip dialog and select range
    UI->>Clip: prepare_stage(runtime)
    Clip-->>UI: staged merged.ts + duration
    UI->>Clip: build_export_job(stage, start, end)
    Clip-->>UI: ffmpeg job
    UI->>Queue: enqueue(job)
    Queue-->>UI: job_finished(success/failure)
    UI->>User: desktop notification (success) / OSD (failure)
```

## 4. Recording and Optional Remux

```mermaid
sequenceDiagram
    participant User
    participant UI
    participant Rec as Recording Service
    participant Queue as Remux Queue

    User->>UI: Start recording
    UI->>Rec: start(runtime, cfg)
    Rec-->>UI: recording.ts
    User->>UI: Stop recording
    UI->>Rec: request_stop / stop
    Rec-->>UI: stopped ts path
    UI->>Queue: enqueue remux job (optional)
    Queue-->>UI: job_finished(success/failure)
    UI->>User: desktop notification
```

Rotation is blocked while recording. If the view was rotated before recording started, the stop step forces a lossless remux that carries the rotation flag: to mp4 when auto-remux is enabled, otherwise to mkv. Without rotation and with auto-remux disabled the raw `.ts` is kept.

## 5. Snapshot

```mermaid
sequenceDiagram
    participant User
    participant UI
    participant Snap as Snapshot Service
    participant MPV as mpv

    User->>UI: Snapshot (key/toolbar)
    UI->>Snap: capture(runtime, rotation)
    Snap->>MPV: command_async screenshot-to-file (software) to local temp
    MPV-->>Snap: on_done(success/failure)
    Snap->>Snap: rotate temp to match viewer (Pillow), move to output
    Snap-->>UI: snapshot_ready / snapshot_failed
    UI->>User: OSD thumbnail + debounced desktop notification
```

mpv's software screenshot (`screenshot-sw`) keeps correct colors under the libmpv render VO but ignores `video-rotate`, so the saved frame is rotated afterwards to match what the viewer sees. The command is async because a synchronous screenshot deadlocks the render API.

## 6. Shutdown

```mermaid
flowchart TD
    A[Window close / app exit] --> B[Cancel startup if pending]
    B --> C[Terminate recording/remux services]
    C --> D[Stop stream pump + terminate ffmpeg runtime process]
    D --> E[Cleanup session artifacts]
    E --> F[Exit]
```
