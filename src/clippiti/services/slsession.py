"""In-process Streamlink integration.

This module owns:

- a persistent :class:`Streamlink` session,
- a non-interactive user-input requester (Clippiti has no console prompt),
- parsing of Streamlink arguments through Streamlink's own CLI argument parser
  (so behavior matches the real `streamlink` command exactly),
- resolving a URL + quality to a ready-to-open stream plus its metadata,
- a background pump that reads stream bytes and writes them to ffmpeg's stdin,
- switching the pump to another quality variant without restarting ffmpeg.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
import errno
import logging
import re
import threading
import time

from streamlink import Streamlink
from streamlink.exceptions import FatalPluginError, NoPluginError, PluginError, StreamError
from streamlink.stream.stream import Stream, StreamIO
from streamlink.user_input import UserInputRequester
from streamlink_cli.argparser import (
  build_parser,
  setup_plugin_args,
  setup_plugin_options,
  setup_session_options,
)
from streamlink_cli.constants import CONFIG_FILES, PLUGIN_DIRS

log = logging.getLogger("clippiti")

# errno values that mean "the reader (ffmpeg) went away", not a real stream error.
_ACCEPTABLE_ERRNO = (errno.EPIPE, errno.EINVAL, errno.ECONNRESET)

_TS_PACKET_SIZE = 188
# How much of the old stream a quality switch may forward while looking for a frame start.
_SWAP_SCAN_LIMIT = 4 * 1024 * 1024
# Video PES starts seen without an access unit delimiter before accepting any PES start.
_AUD_FALLBACK_PES = 30
# H.264 (NAL type 9) and HEVC (NAL type 35) access unit delimiters, after a start code.
_AUD_NAL_PREFIXES = (b"\x09", b"\x46\x01")


def _read_quietly(fd: StreamIO, size: int) -> bytes:
  try:
    return fd.read(size)
  except Exception:
    return b""


def _video_pes_starts(packets: bytes):
  """Yield ``(offset, frame_start)`` for TS packets starting a video PES.

  ``frame_start`` is True when the PES payload opens with an access unit
  delimiter (a new frame begins exactly there); some encoders also start PES
  packets mid-frame. Non-MPEG-TS data yields ``(offset, None)`` once and stops,
  so the caller cuts there instead of scanning arbitrary bytes.
  """
  for offset in range(0, len(packets) - _TS_PACKET_SIZE + 1, _TS_PACKET_SIZE):
    packet = packets[offset:offset + _TS_PACKET_SIZE]
    if packet[0] != 0x47:
      yield offset, None
      return
    if not packet[1] & 0x40:  # payload_unit_start_indicator
      continue
    adaptation = (packet[3] >> 4) & 0x3
    if adaptation not in (1, 3):
      continue
    start = 4 + (1 + packet[4] if adaptation == 3 else 0)
    if start + 9 > _TS_PACKET_SIZE or packet[start:start + 3] != b"\x00\x00\x01":
      continue
    if not 0xE0 <= packet[start + 3] <= 0xEF:
      continue
    payload = packet[start + 9 + packet[start + 8]:]
    nal = payload[4:] if payload.startswith(b"\x00\x00\x00\x01") else payload[3:] if payload.startswith(b"\x00\x00\x01") else b""
    yield offset, nal.startswith(_AUD_NAL_PREFIXES)


class StreamOfflineError(RuntimeError):
  """The plugin reports the stream as unavailable, as opposed to a transient failure."""


@dataclass
class StreamMetadata:
  plugin: str
  author: str
  category: str
  title: str


@dataclass
class ResolvedStream:
  metadata: StreamMetadata
  stream: Stream
  quality: str
  available: list[str]
  # Selectable video variants, highest first (aliases such as "best" excluded).
  variants: list[str] = field(default_factory=list)
  # The concrete variant behind ``quality`` (e.g. "1080p60" when "best" was asked).
  variant: str = ""
  # Every stream the plugin returned, by name (aliases included).
  streams: dict[str, Stream] = field(default_factory=dict)


_RESOLUTION_RE = re.compile(r"^(\d+)p(\d+)?")
_BITRATE_RE = re.compile(r"^(\d+)k$")


def _variant_sort_key(name: str) -> tuple[int, ...] | None:
  """Sort key for a selectable video variant name, or None if it is not one."""
  match = _RESOLUTION_RE.match(name)
  if match:
    return (1, int(match.group(1)), int(match.group(2) or 0), -len(name))
  match = _BITRATE_RE.match(name)
  if match:
    return (0, int(match.group(1)))
  return None


def selectable_variants(streams: dict[str, Stream]) -> list[str]:
  """Return the video variants a user can pick from, highest quality first.

  Synonyms (``best``/``worst``), audio-only and other non-resolution names are
  left out; a stream object listed under several names appears once.
  """
  keyed = [(key, name) for name in streams if (key := _variant_sort_key(name)) is not None]
  keyed.sort(reverse=True)
  seen: set[int] = set()
  result: list[str] = []
  for _key, name in keyed:
    if id(streams[name]) in seen:
      continue
    seen.add(id(streams[name]))
    result.append(name)
  return result


def _match_quality(candidate: str, streams: dict[str, Stream], variants: list[str]) -> str | None:
  """Stream name for a requested quality: an exact name, else a variant of the same resolution."""
  if candidate in streams:
    return candidate
  wanted = _RESOLUTION_RE.fullmatch(candidate)
  if wanted is None:
    return None
  # ``variants`` is sorted highest first, so higher frame rates win.
  for name in variants:
    match = _RESOLUTION_RE.match(name)
    if match and match.group(1) == wanted.group(1):
      log.info("streamlink: quality %r not offered; using %r", candidate, name)
      return name
  return None


class NonInteractiveUserInputRequester(UserInputRequester):
  """Fail clearly instead of prompting. Clippiti has no interactive console."""

  def ask(self, prompt: str) -> str:
    raise OSError(
      f"Streamlink requested interactive input ({prompt!r}), which Clippiti does not support. "
      "Provide the value through Streamlink arguments (after '--') or the config file instead."
    )

  def ask_password(self, prompt: str) -> str:
    raise OSError(
      f"Streamlink requested a password ({prompt!r}), which Clippiti does not support. "
      "Provide credentials through Streamlink arguments (after '--') or the config file instead."
    )


def create_session() -> Streamlink:
  """Create a single reusable Streamlink session with built-in plugins loaded.

  User-provided ("sideloaded") plugins are loaded from Streamlink's standard
  plugin directories, matching the behavior of the ``streamlink`` command so a
  custom plugin dropped into e.g. ``~/.local/share/streamlink/plugins`` works.
  """
  session = Streamlink({"user-input-requester": NonInteractiveUserInputRequester()})
  _load_sideloaded_plugins(session)
  return session


def _load_sideloaded_plugins(session: Streamlink) -> None:
  for directory in PLUGIN_DIRS:
    if not directory.is_dir():
      continue
    try:
      if session.plugins.load_path(directory):
        log.debug("streamlink: sideloaded plugins from %s", directory)
    except Exception:
      log.debug("streamlink: failed to load plugins from %s", directory, exc_info=True)


def parse_streamlink_tokens(session: Streamlink, tokens: list[str]):
  """Parse Streamlink option tokens using Streamlink's own CLI parser.

  Plugin-specific arguments are registered first so that plugin flags are
  recognized. Unknown flags raise a clear ``RuntimeError`` instead of dumping
  Streamlink's full usage text.
  """
  parser = build_parser()
  setup_plugin_args(session, parser)

  try:
    args, extras = parser.parse_known_args(tokens)
  except SystemExit as exc:
    raise RuntimeError("invalid Streamlink arguments") from exc

  if extras:
    raise RuntimeError(f"unrecognized Streamlink arguments: {' '.join(extras)}")

  return args


def _streamlink_config_tokens(pluginname: str, tokens: list[str]) -> list[str]:
  """Return ``@file`` argparse tokens for Streamlink's config files.

  Mirrors the ``streamlink`` command: it loads the first existing main config
  (e.g. ``~/.config/streamlink/config``) and the first existing plugin-specific
  config (``config.<pluginname>``), where per-plugin credentials are typically
  stored. Skipped entirely if ``--no-config`` is passed through.
  """
  if "--no-config" in tokens:
    return []

  config_tokens: list[str] = []

  for config_file in CONFIG_FILES:
    if config_file.is_file():
      config_tokens.append(f"@{config_file}")
      break

  for config_file in CONFIG_FILES:
    plugin_config = config_file.with_name(f"{config_file.name}.{pluginname}")
    if plugin_config.is_file():
      config_tokens.append(f"@{plugin_config}")
      break

  if config_tokens:
    log.debug("streamlink: loading config files %s", config_tokens)
  return config_tokens


def resolve_stream(
  session: Streamlink,
  url: str,
  quality: str,
  tokens: list[str],
) -> ResolvedStream:
  """Resolve a URL + quality to a ready-to-open stream and its metadata.

  This performs the network plugin probe once; the returned :class:`Stream`
  should later be opened with :func:`open_stream` on the thread that consumes it.
  """
  # Resolve the plugin first (cached) so the matching per-plugin config file can
  # be loaded alongside the main config and the CLI tokens.
  try:
    pluginname, pluginclass, resolved_url = session.resolve_url(url)
  except NoPluginError:
    raise RuntimeError(f"no Streamlink plugin can handle URL: {url}") from None
  except PluginError as exc:
    raise RuntimeError(str(exc)) from exc

  config_tokens = _streamlink_config_tokens(pluginname, tokens)
  args = parse_streamlink_tokens(session, config_tokens + tokens)

  try:
    setup_session_options(session, args)
  except Exception as exc:
    raise RuntimeError(f"failed to apply Streamlink options: {exc}") from exc

  try:
    options = setup_plugin_options(session, args, pluginname, pluginclass)
  except Exception as exc:
    raise RuntimeError(f"failed to apply Streamlink plugin options: {exc}") from exc

  plugin = pluginclass(session, resolved_url, options)

  log.debug("streamlink: resolved plugin=%s url=%s", pluginname, resolved_url)

  try:
    streams = plugin.streams()
  except FatalPluginError as exc:
    raise StreamOfflineError(str(exc)) from exc
  except PluginError as exc:
    raise RuntimeError(str(exc)) from exc

  if not streams:
    raise StreamOfflineError(f"no playable streams found on this URL: {url}")

  # Streamlink accepts a comma-separated priority list, e.g. "720p,best": each
  # candidate is tried in order and the first available one is used. Since
  # plugins name variants inconsistently, a resolution such as "720p" also
  # matches "720p60" or "720p_alt" when there is no exact match.
  candidates = [part.strip().lower() for part in quality.split(",") if part.strip()]
  if not candidates:
    candidates = ["best"]

  variants = selectable_variants(streams)
  chosen = next((match for cand in candidates if (match := _match_quality(cand, streams, variants))), None)
  if chosen is None:
    available = ", ".join(sorted(streams))
    raise RuntimeError(f"quality {quality!r} is not available. Available: {available}")

  meta = plugin.get_metadata()
  metadata = StreamMetadata(
    plugin=pluginname or "unknown",
    author=str(meta.get("author") or "unknown"),
    category=str(meta.get("category") or "unknown"),
    title=str(meta.get("title") or url),
  )

  log.debug(
    "streamlink: metadata plugin=%s author=%s category=%s title=%s",
    metadata.plugin,
    metadata.author,
    metadata.category,
    metadata.title,
  )

  variant = chosen if chosen in variants else next(
    (name for name in variants if streams[name] is streams[chosen]), chosen
  )

  return ResolvedStream(
    metadata=metadata,
    stream=streams[chosen],
    quality=chosen,
    available=sorted(streams),
    variants=variants,
    variant=variant,
    streams=dict(streams),
  )


def open_stream(stream: Stream, prebuffer_size: int = 8192) -> tuple[StreamIO, bytes]:
  """Open a stream and read an initial chunk to fail fast on empty/broken streams.

  Returns the open stream file object and the already-read prebuffer bytes, which
  the caller must write to the output before continuing to pump.
  """
  try:
    stream_fd = stream.open()
  except StreamError as exc:
    raise RuntimeError(f"could not open stream: {exc}") from exc

  try:
    prebuffer = stream_fd.read(prebuffer_size)
  except OSError as exc:
    stream_fd.close()
    raise RuntimeError(f"failed to read data from stream: {exc}") from exc

  if not prebuffer:
    stream_fd.close()
    raise RuntimeError("no data returned from stream")

  return stream_fd, prebuffer


class StreamPump:
  """Reads bytes from a Streamlink stream and writes them to ffmpeg's stdin.

  When the stream ends and a ``reopen`` callable is given, the pump resolves
  and opens the stream again, feeding the same ffmpeg process, until the plugin
  reports the stream offline or ``reconnect_window_s`` elapses.

  Exposes a :meth:`poll`/:attr:`returncode` interface compatible with the
  pipeline health check so callers can treat it like a subprocess handle.
  """

  def __init__(
    self,
    stream_fd: StreamIO,
    ffmpeg_stdin,
    prebuffer: bytes = b"",
    chunk_size: int = 8192,
    reopen: Callable[[], tuple[StreamIO, bytes]] | None = None,
    reconnect_window_s: float = 90.0,
    reconnect_max_delay_s: float = 10.0,
  ) -> None:
    self._fd = stream_fd
    self._stdin = ffmpeg_stdin
    self._prebuffer = prebuffer
    self._chunk_size = chunk_size
    self._reopen = reopen
    self._reconnect_window_s = reconnect_window_s
    self._reconnect_max_delay_s = reconnect_max_delay_s
    self._reconnect_deadline = 0.0
    self._stop = threading.Event()
    self._thread = threading.Thread(target=self._run, name="clippiti-stream-pump", daemon=True)
    self._close_lock = threading.Lock()
    self._close_threads: dict[int, threading.Thread] = {}
    self.error: str | None = None
    self.returncode: int | None = None
    self.reconnecting = False
    self.reconnect_count = 0
    self.switch_count = 0
    self._swap: tuple[StreamIO, bytes] | None = None
    # Bytes written from the current stream, to switch streams at a TS packet boundary.
    self._written = 0

  def start(self) -> None:
    self._thread.start()

  def _run(self) -> None:
    try:
      while self._pump_current() and self._reopen is not None and not self._stop.is_set():
        if not self._reconnect():
          break
    except Exception as exc:  # pragma: no cover - defensive
      self.error = str(exc)
      log.debug("stream pump: unexpected error: %s", exc, exc_info=True)
    finally:
      with self._close_lock:
        self.returncode = 1 if self.error else 0
        swap, self._swap = self._swap, None
      try:
        self._stdin.close()
      except Exception:
        pass
      self._close_async(self._fd)
      if swap is not None:
        self._close_async(swap[0])

  def _pump_current(self) -> bool:
    """Pump the current stream until it ends. Returns False if the output side is gone."""
    fd = self._fd
    write = self._stdin.write
    try:
      while not self._stop.is_set():
        if self._prebuffer:
          write(self._prebuffer)
          self._written += len(self._prebuffer)
          self._prebuffer = b""
        if self._swap is not None:
          fd = self._apply_swap(fd)
          continue
        try:
          data = fd.read(self._chunk_size)
        except Exception as exc:
          if self._stop.is_set():
            return True
          if self._swap is not None:
            log.debug("stream pump: read error before queued switch: %s", exc)
            fd = self._apply_swap(fd)
            continue
          self.error = str(exc) or type(exc).__name__
          log.debug("stream pump: read error: %s", exc, exc_info=True)
          return True
        if data == b"":
          if self._swap is not None:
            fd = self._apply_swap(fd)
            continue
          log.debug("stream pump: stream ended")
          return True
        write(data)
        self._written += len(data)
    except OSError as exc:
      if getattr(exc, "errno", None) in _ACCEPTABLE_ERRNO:
        log.debug("stream pump: output closed (%s)", exc)
      else:
        self.error = str(exc)
        log.debug("stream pump: write error: %s", exc, exc_info=True)
      return False
    return True

  def _apply_swap(self, fd: StreamIO) -> StreamIO:
    """Switch to the stream queued by :meth:`replace_stream` at a clean MPEG-TS boundary."""
    self._finish_old_stream(fd)

    with self._close_lock:
      swap, self._swap = self._swap, None
      if swap is None:
        return fd
      self._fd = swap[0]
    self._close_async(fd)
    self._prebuffer = swap[1]
    self._written = 0
    self.switch_count += 1
    log.info("stream pump: switched to the new stream")
    return swap[0]

  def _finish_old_stream(self, fd: StreamIO) -> None:
    """Forward the old stream up to the start of its next video frame.

    Cutting there (instead of mid-frame) leaves no truncated picture for the
    decoder before the new stream's first keyframe.
    """
    write = self._stdin.write
    # Complete the current 188-byte TS packet first.
    missing = -self._written % _TS_PACKET_SIZE
    while missing:
      data = _read_quietly(fd, missing)
      if not data:
        return
      write(data)
      self._written += len(data)
      missing -= len(data)

    budget = _SWAP_SCAN_LIMIT
    leftover = b""
    plain_starts = 0
    while budget > 0:
      data = _read_quietly(fd, _TS_PACKET_SIZE * 64)
      if not data:
        return
      buf = leftover + data
      whole = len(buf) - len(buf) % _TS_PACKET_SIZE
      leftover = buf[whole:]
      for offset, frame_start in _video_pes_starts(buf[:whole]):
        if frame_start is False and plain_starts < _AUD_FALLBACK_PES:
          plain_starts += 1
          continue
        write(buf[:offset])
        return
      write(buf[:whole])
      budget -= whole

  def replace_stream(self, stream_fd: StreamIO, prebuffer: bytes = b"") -> bool:
    """Queue an already open stream to replace the current one without stopping ffmpeg.

    The pump thread applies the switch between reads. Returns False (and leaves
    the caller to close ``stream_fd``) if the pump is stopping, finished or
    reconnecting.
    """
    with self._close_lock:
      if self._stop.is_set() or self.returncode is not None or self.reconnecting:
        return False
      previous, self._swap = self._swap, (stream_fd, prebuffer)
    if previous is not None:
      self._close_async(previous[0])
    return True

  def _reconnect(self) -> bool:
    """Resolve and open the stream again. Returns True once a new stream is in place."""
    assert self._reopen is not None
    self.reconnecting = True
    self._close_async(self._fd)
    now = time.monotonic()
    # A stream that keeps dropping right after reconnecting shares one window instead of looping forever.
    if now >= self._reconnect_deadline:
      self._reconnect_deadline = now + self._reconnect_window_s
    log.info("stream pump: stream ended (%s); reconnecting", self.error or "EOF")
    delay = 1.0
    attempt = 0
    try:
      while not self._stop.is_set():
        attempt += 1
        try:
          new_fd, prebuffer = self._reopen()
        except StreamOfflineError as exc:
          log.info("stream pump: stream is offline: %s", exc)
          self.error = None
          return False
        except Exception as exc:
          log.info("stream pump: reconnect attempt %d failed: %s", attempt, exc)
          if time.monotonic() + delay >= self._reconnect_deadline:
            log.warning("stream pump: giving up reconnecting after %d attempt(s)", attempt)
            self.error = f"reconnect failed: {exc}"
            return False
          self._stop.wait(delay)
          delay = min(delay * 2, self._reconnect_max_delay_s)
          continue

        with self._close_lock:
          stopped = self._stop.is_set()
          if not stopped:
            self._fd = new_fd
        if stopped:
          self._close_async(new_fd)
          return False

        self._prebuffer = prebuffer
        self._written = 0
        self.error = None
        self.reconnect_count += 1
        log.info("stream pump: reconnected after %d attempt(s)", attempt)
        return True
      return False
    finally:
      self.reconnecting = False

  def _close_async(self, fd: StreamIO) -> threading.Thread:
    # Closing a Streamlink stream may block until the plugin gives up reconnecting.
    with self._close_lock:
      thread = self._close_threads.get(id(fd))
      if thread is None:
        thread = threading.Thread(target=_close_quietly, args=(fd,), name="clippiti-stream-close", daemon=True)
        self._close_threads[id(fd)] = thread
        thread.start()
      return thread

  @property
  def close_pending(self) -> bool:
    """True while any Streamlink stream opened by this pump is still closing."""
    return any(thread.is_alive() for thread in list(self._close_threads.values()))

  def poll(self) -> int | None:
    """Return ``None`` while pumping, or an exit-like code once finished."""
    return self.returncode

  def is_alive(self) -> bool:
    return self._thread.is_alive()

  def stop(self, timeout: float = 3.0) -> None:
    self._stop.set()
    with self._close_lock:
      fd = self._fd
    # Closing the stream fd unblocks a pending read().
    self._close_async(fd).join(timeout=timeout)
    if self.close_pending:
      log.debug("stream pump: stream close still pending after %.1fs", timeout)
    if self._thread.is_alive():
      self._thread.join(timeout=timeout)


def _close_quietly(fd: StreamIO) -> None:
  try:
    fd.close()
  except Exception:
    log.debug("stream pump: stream close failed", exc_info=True)


# Opens a variant: ``(quality, strict) -> (stream_fd, prebuffer, variant)``. With
# ``strict=False`` the opener may fall back to another quality (e.g. the CLI one).
VariantOpener = Callable[[str, bool], tuple[StreamIO, bytes, str]]


class CachedVariantOpener:
  """:data:`VariantOpener` that reuses the streams resolved at startup for quality switches.

  The variants of a live stream do not change, so a switch opens the stored
  stream directly and skips the plugin round-trip. Only if that fails (e.g. an
  expired playlist URL) is the stream resolved again. Reconnects (``strict=False``)
  always resolve again, falling back to ``fallback_quality``.

  Every lookup (reconnects and :meth:`refresh`) also updates :attr:`metadata`,
  so a changed stream title or category is picked up.
  """

  def __init__(self, resolve: Callable[[str], ResolvedStream], fallback_quality: str, initial: ResolvedStream) -> None:
    self._resolve = resolve
    self._fallback_quality = fallback_quality
    self._streams = dict(initial.streams)
    # Lookups reconfigure the shared Streamlink session, so they must not overlap.
    self._resolve_lock = threading.Lock()
    self.metadata = initial.metadata

  def __call__(self, quality: str, strict: bool) -> tuple[StreamIO, bytes, str]:
    cached = self._streams.get(quality) if strict else None
    if cached is not None:
      try:
        return (*open_stream(cached), quality)
      except Exception as exc:
        log.info("quality: stored %s stream failed to open (%s); resolving again", quality, exc)

    resolved = self._lookup(quality if strict else f"{quality},{self._fallback_quality}")
    return (*open_stream(resolved.stream), resolved.variant)

  def refresh(self) -> None:
    """Look the stream up again to update :attr:`metadata` (and the stored streams)."""
    self._lookup(self._fallback_quality)

  def _lookup(self, quality: str) -> ResolvedStream:
    with self._resolve_lock:
      resolved = self._resolve(quality)
    self._streams = dict(resolved.streams)
    if resolved.metadata != self.metadata:
      log.info(
        "metadata: updated author=%s category=%s title=%s",
        resolved.metadata.author, resolved.metadata.category, resolved.metadata.title,
      )
      self.metadata = resolved.metadata
    return resolved


class MetadataRefresher:
  """Background thread calling :meth:`CachedVariantOpener.refresh` periodically."""

  def __init__(self, opener: CachedVariantOpener, interval_s: float = 60.0) -> None:
    self._opener = opener
    self._interval_s = interval_s
    self._stop = threading.Event()
    self._thread = threading.Thread(target=self._run, name="clippiti-metadata-refresh", daemon=True)

  def start(self) -> None:
    self._thread.start()

  def stop(self) -> None:
    self._stop.set()

  def _run(self) -> None:
    while not self._stop.wait(self._interval_s):
      try:
        self._opener.refresh()
      except Exception as exc:
        # Offline or transient failures are the reconnect logic's business.
        log.debug("metadata: refresh failed: %s", exc)


class QualitySwitcher:
  """Tracks the stream variant being buffered and switches a :class:`StreamPump` to another one.

  A switch resolves and opens the new variant on a background thread while the
  current one keeps playing, then hands it to the pump, so the buffer and ffmpeg
  keep running. If the new variant cannot be opened, nothing changes.
  """

  def __init__(self, opener: VariantOpener, current: str, variants: list[str]) -> None:
    self._opener = opener
    self._lock = threading.Lock()
    self._pump: StreamPump | None = None
    self.current = current
    self.variants = list(variants)
    self.pending: str | None = None
    self.last_error: str | None = None

  def attach(self, pump: StreamPump) -> None:
    self._pump = pump

  def reopen(self) -> tuple[StreamIO, bytes]:
    """Reconnect callback for :class:`StreamPump`: reopen the current variant (with fallback)."""
    fd, prebuffer, variant = self._opener(self.current, False)
    if variant != self.current:
      log.info("quality: reconnected as %s (was %s)", variant, self.current)
      self.current = variant
    return fd, prebuffer

  def switch(self, quality: str) -> bool:
    """Start switching to ``quality``. Returns False if not possible right now."""
    with self._lock:
      if self._pump is None or self.pending is not None or quality == self.current:
        return False
      self.pending = quality
      self.last_error = None
    log.info("quality: switching %s -> %s", self.current, quality)
    threading.Thread(target=self._run_switch, args=(quality,), name="clippiti-quality-switch", daemon=True).start()
    return True

  def _run_switch(self, quality: str) -> None:
    error: str | None = None
    try:
      fd, prebuffer, variant = self._opener(quality, True)
    except Exception as exc:
      error = str(exc) or type(exc).__name__
    else:
      pump = self._pump
      if pump is not None and pump.replace_stream(fd, prebuffer):
        self.current = variant
      else:
        error = "stream is not running"
        _close_quietly(fd)
    if error:
      log.warning("quality: switch to %s failed: %s", quality, error)
    with self._lock:
      self.last_error = error
      self.pending = None

