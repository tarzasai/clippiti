import errno
import threading
import time

import pytest

import clippiti.services.slsession as ss
from clippiti.services.slsession import (
  NonInteractiveUserInputRequester,
  StreamMetadata,
  StreamPump,
)


class _FakeFd:
  def __init__(self, chunks) -> None:
    self._chunks = list(chunks)
    self.closed = False

  def read(self, size):
    if self._chunks:
      return self._chunks.pop(0)
    return b""

  def close(self):
    self.closed = True


class _FakeStdin:
  def __init__(self) -> None:
    self.data = bytearray()
    self.closed = False

  def write(self, chunk):
    self.data.extend(chunk)

  def close(self):
    self.closed = True


class _FakePlugin:
  def __init__(self, streams, metadata) -> None:
    self._streams = streams
    self._metadata = metadata

  def streams(self, *a, **k):
    return self._streams

  def get_metadata(self):
    return self._metadata


class _FakePluginClass:
  def __init__(self, plugin) -> None:
    self._plugin = plugin

  def __call__(self, session, url, options):
    return self._plugin


class _FakeSession:
  def __init__(self, pluginclass) -> None:
    self._pluginclass = pluginclass

  def resolve_url(self, url):
    return "twitch", self._pluginclass, url


def _patch_parse(monkeypatch):
  monkeypatch.setattr(ss, "parse_streamlink_tokens", lambda session, tokens: object())
  monkeypatch.setattr(ss, "setup_session_options", lambda session, args: None)
  monkeypatch.setattr(ss, "setup_plugin_options", lambda *a, **k: object())


def test_streamlink_config_tokens(monkeypatch, tmp_path) -> None:
  main_cfg = tmp_path / "config"
  main_cfg.write_text("hls-live-edge=6\n", encoding="utf-8")
  plugin_cfg = tmp_path / "config.twitch"
  plugin_cfg.write_text("twitch-disable-ads\n", encoding="utf-8")
  monkeypatch.setattr(ss, "CONFIG_FILES", [main_cfg])

  tokens = ss._streamlink_config_tokens("twitch", [])
  assert tokens == [f"@{main_cfg}", f"@{plugin_cfg}"]


def test_streamlink_config_tokens_no_plugin_config(monkeypatch, tmp_path) -> None:
  main_cfg = tmp_path / "config"
  main_cfg.write_text("hls-live-edge=6\n", encoding="utf-8")
  monkeypatch.setattr(ss, "CONFIG_FILES", [main_cfg])

  tokens = ss._streamlink_config_tokens("twitch", [])
  assert tokens == [f"@{main_cfg}"]


def test_streamlink_config_tokens_no_config_flag(monkeypatch, tmp_path) -> None:
  main_cfg = tmp_path / "config"
  main_cfg.write_text("hls-live-edge=6\n", encoding="utf-8")
  monkeypatch.setattr(ss, "CONFIG_FILES", [main_cfg])

  assert ss._streamlink_config_tokens("twitch", ["--no-config"]) == []


def test_streamlink_config_tokens_none_present(monkeypatch, tmp_path) -> None:
  monkeypatch.setattr(ss, "CONFIG_FILES", [tmp_path / "config"])
  assert ss._streamlink_config_tokens("twitch", []) == []


def test_user_input_requester_ask_raises() -> None:
  req = NonInteractiveUserInputRequester()
  with pytest.raises(OSError):
    req.ask("username?")
  with pytest.raises(OSError):
    req.ask_password("password?")


def test_resolve_stream_success(monkeypatch) -> None:
  _patch_parse(monkeypatch)
  streams = {"best": object(), "worst": object()}
  metadata = {"author": "streamer", "category": "Just Chatting", "title": "hello"}
  plugin = _FakePlugin(streams, metadata)
  session = _FakeSession(_FakePluginClass(plugin))

  resolved = ss.resolve_stream(session, "https://twitch.tv/x", "best", [])

  assert resolved.stream is streams["best"]
  assert resolved.quality == "best"
  assert isinstance(resolved.metadata, StreamMetadata)
  assert resolved.metadata.plugin == "twitch"
  assert resolved.metadata.author == "streamer"
  assert resolved.available == ["best", "worst"]


def test_resolve_stream_quality_missing(monkeypatch) -> None:
  _patch_parse(monkeypatch)
  streams = {"720p": object(), "480p": object()}
  plugin = _FakePlugin(streams, {})
  session = _FakeSession(_FakePluginClass(plugin))

  with pytest.raises(RuntimeError) as exc:
    ss.resolve_stream(session, "https://twitch.tv/x", "best", [])
  assert "not available" in str(exc.value)


def test_resolve_stream_quality_fallback_list(monkeypatch) -> None:
  _patch_parse(monkeypatch)
  streams = {"480p": object(), "best": object()}
  plugin = _FakePlugin(streams, {})
  session = _FakeSession(_FakePluginClass(plugin))

  # 720p is unavailable, so it falls back to best.
  resolved = ss.resolve_stream(session, "https://twitch.tv/x", "720p,best", [])
  assert resolved.quality == "best"
  assert resolved.stream is streams["best"]


def test_resolve_stream_quality_fallback_first_wins(monkeypatch) -> None:
  _patch_parse(monkeypatch)
  streams = {"720p": object(), "480p": object(), "best": object()}
  plugin = _FakePlugin(streams, {})
  session = _FakeSession(_FakePluginClass(plugin))

  resolved = ss.resolve_stream(session, "https://twitch.tv/x", "720p, best", [])
  assert resolved.quality == "720p"
  assert resolved.stream is streams["720p"]


def test_resolve_stream_quality_list_none_available(monkeypatch) -> None:
  _patch_parse(monkeypatch)
  streams = {"1080p": object(), "worst": object()}
  plugin = _FakePlugin(streams, {})
  session = _FakeSession(_FakePluginClass(plugin))

  with pytest.raises(RuntimeError) as exc:
    ss.resolve_stream(session, "https://twitch.tv/x", "720p,480p", [])
  assert "not available" in str(exc.value)


def test_resolve_stream_no_streams(monkeypatch) -> None:
  _patch_parse(monkeypatch)
  plugin = _FakePlugin({}, {})
  session = _FakeSession(_FakePluginClass(plugin))

  with pytest.raises(RuntimeError) as exc:
    ss.resolve_stream(session, "https://twitch.tv/x", "best", [])
  assert "no playable streams" in str(exc.value).lower()


def test_resolve_stream_metadata_defaults(monkeypatch) -> None:
  _patch_parse(monkeypatch)
  streams = {"best": object()}
  plugin = _FakePlugin(streams, {"author": None, "category": None, "title": None})
  session = _FakeSession(_FakePluginClass(plugin))

  resolved = ss.resolve_stream(session, "https://twitch.tv/x", "best", [])
  assert resolved.metadata.author == "unknown"
  assert resolved.metadata.category == "unknown"
  assert resolved.metadata.title == "https://twitch.tv/x"


def test_open_stream_reads_prebuffer() -> None:
  class _Stream:
    def open(self):
      return _FakeFd([b"abc"])

  fd, prebuffer = ss.open_stream(_Stream())
  assert prebuffer == b"abc"
  fd.close()


def test_open_stream_empty_raises() -> None:
  class _Stream:
    def open(self):
      return _FakeFd([])

  with pytest.raises(RuntimeError) as exc:
    ss.open_stream(_Stream())
  assert "no data" in str(exc.value).lower()


def test_stream_pump_pumps_bytes_and_closes() -> None:
  fd = _FakeFd([b"one", b"two"])
  stdin = _FakeStdin()
  pump = StreamPump(fd, stdin, prebuffer=b"pre")
  pump.start()
  pump._thread.join(timeout=2.0)
  pump.stop()

  assert bytes(stdin.data) == b"preonetwo"
  assert pump.poll() == 0
  assert pump.error is None
  assert stdin.closed is True
  assert fd.closed is True
  assert pump.close_pending is False


def test_stream_pump_stop_does_not_block_on_slow_close() -> None:
  release = threading.Event()

  class _BlockingCloseFd(_FakeFd):
    def close(self):
      release.wait(timeout=5.0)
      super().close()

  fd = _BlockingCloseFd([b"one"])
  pump = StreamPump(fd, _FakeStdin())
  pump.start()
  pump._thread.join(timeout=2.0)

  started = time.monotonic()
  pump.stop(timeout=0.2)
  assert time.monotonic() - started < 1.0
  assert pump.close_pending is True
  assert pump.poll() == 0

  release.set()
  pump._close_async(fd).join(timeout=2.0)
  assert pump.close_pending is False
  assert fd.closed is True


def _run_pump(pump: StreamPump) -> None:
  pump.start()
  pump._thread.join(timeout=5.0)
  assert not pump.is_alive()


def test_stream_pump_reconnects_after_eof() -> None:
  first = _FakeFd([b"one"])
  second = _FakeFd([b"three"])
  stdin = _FakeStdin()
  reopened = []

  def reopen():
    reopened.append(True)
    if len(reopened) == 1:
      return second, b"two"
    raise ss.StreamOfflineError("offline")

  pump = StreamPump(first, stdin, reopen=reopen)
  _run_pump(pump)

  assert bytes(stdin.data) == b"onetwothree"
  assert pump.reconnect_count == 1
  assert pump.poll() == 0
  assert pump.error is None
  assert first.closed is True
  assert second.closed is True


def test_stream_pump_retries_transient_reopen_failures() -> None:
  attempts = []
  stdin = _FakeStdin()

  def reopen():
    attempts.append(True)
    if len(attempts) < 3:
      raise RuntimeError("network down")
    if len(attempts) == 3:
      return _FakeFd([b"b"]), b""
    raise ss.StreamOfflineError("offline")

  pump = StreamPump(_FakeFd([b"a"]), stdin, reopen=reopen, reconnect_max_delay_s=0.01)
  pump._stop.wait = lambda timeout=None: False
  _run_pump(pump)

  assert bytes(stdin.data) == b"ab"
  assert len(attempts) == 4
  assert pump.reconnect_count == 1
  assert pump.poll() == 0


def test_stream_pump_gives_up_after_reconnect_window() -> None:
  def reopen():
    raise RuntimeError("network down")

  pump = StreamPump(_FakeFd([b"a"]), _FakeStdin(), reopen=reopen, reconnect_window_s=0.0)
  _run_pump(pump)

  assert pump.poll() == 1
  assert "network down" in (pump.error or "")
  assert pump.reconnecting is False


def test_stream_pump_no_reconnect_when_output_closed() -> None:
  class _BrokenStdin(_FakeStdin):
    def write(self, chunk):
      raise BrokenPipeError(errno.EPIPE, "broken pipe")

  def reopen():
    raise AssertionError("must not reconnect")

  pump = StreamPump(_FakeFd([b"a"]), _BrokenStdin(), reopen=reopen)
  _run_pump(pump)

  assert pump.poll() == 0


def test_stream_pump_stop_during_reconnect_closes_new_stream() -> None:
  new_fd = _FakeFd([b"late"])
  entered = threading.Event()
  proceed = threading.Event()

  def reopen():
    entered.set()
    proceed.wait(timeout=5.0)
    return new_fd, b""

  stdin = _FakeStdin()
  pump = StreamPump(_FakeFd([b"a"]), stdin, reopen=reopen)
  pump.start()
  assert entered.wait(timeout=2.0)
  assert pump.reconnecting is True

  pump._stop.set()
  proceed.set()
  pump._thread.join(timeout=2.0)
  pump._close_async(new_fd).join(timeout=2.0)

  assert bytes(stdin.data) == b"a"
  assert new_fd.closed is True
  assert pump.reconnect_count == 0


def test_resolve_stream_fatal_plugin_error_is_offline(monkeypatch) -> None:
  from streamlink.exceptions import FatalPluginError

  class _OfflinePlugin(_FakePlugin):
    def streams(self, *a, **k):
      raise FatalPluginError("Room is offline")

  session = _FakeSession(_FakePluginClass(_OfflinePlugin({}, {})))
  _patch_parse(monkeypatch)

  with pytest.raises(ss.StreamOfflineError):
    ss.resolve_stream(session, "https://twitch.tv/x", "best", [])


def test_stream_pump_output_closed_is_not_error() -> None:
  fd = _FakeFd([b"data"])

  class _BrokenStdin:
    def __init__(self):
      self.closed = False

    def write(self, chunk):
      err = OSError("broken pipe")
      import errno
      err.errno = errno.EPIPE
      raise err

    def close(self):
      self.closed = True

  pump = StreamPump(fd, _BrokenStdin(), prebuffer=b"x")
  pump.start()
  pump._thread.join(timeout=2.0)

  assert pump.error is None
  assert pump.poll() == 0


def test_parse_streamlink_tokens_unknown_flag(monkeypatch) -> None:
  session = ss.create_session()
  with pytest.raises(RuntimeError) as exc:
    ss.parse_streamlink_tokens(session, ["--definitely-not-a-flag", "value"])
  assert "unrecognized" in str(exc.value).lower()


def test_selectable_variants_sorted_without_aliases() -> None:
  s1080, s720, s480 = object(), object(), object()
  streams = {
    "480p": s480,
    "1080p60": s1080,
    "720p": s720,
    "audio_only": object(),
    "best": s1080,
    "worst": s480,
  }
  assert ss.selectable_variants(streams) == ["1080p60", "720p", "480p"]


def test_selectable_variants_bitrate_names_and_fps_order() -> None:
  streams = {"720p": object(), "720p60": object(), "2500k": object(), "800k": object()}
  assert ss.selectable_variants(streams) == ["720p60", "720p", "2500k", "800k"]


def test_resolve_stream_maps_alias_to_variant(monkeypatch) -> None:
  _patch_parse(monkeypatch)
  top = object()
  streams = {"1080p60": top, "480p": object(), "best": top}
  session = _FakeSession(_FakePluginClass(_FakePlugin(streams, {})))

  resolved = ss.resolve_stream(session, "https://twitch.tv/x", "best", [])
  assert resolved.quality == "best"
  assert resolved.variant == "1080p60"
  assert resolved.variants == ["1080p60", "480p"]


def _ts(tag: bytes, packets: int) -> bytes:
  return (tag * 188)[:188] * packets


def _ts_packet(fill: bytes, pes: bytes | None = None) -> bytes:
  # Sync byte, PID 0x100, payload only; a PES start sets payload_unit_start and
  # carries a video PES header (with PTS) followed by ``pes`` elementary data.
  header = bytes([0x47, 0x41 if pes is not None else 0x01, 0x00, 0x10])
  payload = b""
  if pes is not None:
    payload = b"\x00\x00\x01\xe0\x00\x00\x80\x80\x05" + b"\x21\x00\x01\x00\x01" + pes
  return (header + payload + fill * 188)[:188]


_AUD = b"\x00\x00\x00\x01\x09\xf0"
_MID_FRAME = b"\x00\x00\x01\x01\x9e"  # a slice continuing the previous frame


def test_stream_pump_switch_cuts_old_stream_at_next_video_frame() -> None:
  old_data = _ts_packet(b"a") + _ts_packet(b"b", pes=_MID_FRAME) + _ts_packet(b"c", pes=_AUD) + _ts_packet(b"d")
  switched = threading.Event()

  class _OldFd(_FakeFd):
    def __init__(self, data):
      super().__init__([])
      self._buf = bytearray(data)

    def read(self, size):
      if not self._buf:
        switched.wait(timeout=2.0)
        return b""
      chunk = bytes(self._buf[:min(size, 100)])
      del self._buf[:len(chunk)]
      return chunk

  old = _OldFd(old_data)
  new_prebuffer = _ts_packet(b"N", pes=_AUD)
  new = _FakeFd([_ts_packet(b"M")])
  stdin = _FakeStdin()
  pump = StreamPump(old, stdin)

  # Queue the switch mid-packet: the pump must finish packet "a", pass the mid-frame
  # PES "b" and cut before the access unit delimiter starting frame "c".
  orig_write = stdin.write

  def write(chunk):
    orig_write(chunk)
    if len(stdin.data) == 100:
      assert pump.replace_stream(new, new_prebuffer)

  stdin.write = write
  pump.start()
  pump._thread.join(timeout=2.0)
  switched.set()
  pump.stop()

  assert bytes(stdin.data) == old_data[:2 * 188] + new_prebuffer + _ts_packet(b"M")
  assert pump.switch_count == 1
  assert old.closed is True
  assert new.closed is True


def test_video_pes_starts_detects_aud_with_short_start_code() -> None:
  packets = _ts_packet(b"x") + _ts_packet(b"y", pes=b"\x00\x00\x01\x09\xf0") + _ts_packet(b"z", pes=_MID_FRAME)
  assert list(ss._video_pes_starts(packets)) == [(188, True), (376, False)]
  assert list(ss._video_pes_starts(b"\x00" * 376)) == [(0, None)]


def test_stream_pump_replace_stream_rejected_after_stop() -> None:
  pump = StreamPump(_FakeFd([]), _FakeStdin())
  pump._stop.set()
  assert pump.replace_stream(_FakeFd([]), b"") is False


def test_quality_switcher_switches_and_keeps_current_on_failure() -> None:
  opened = []

  def opener(quality, strict):
    opened.append((quality, strict))
    if quality == "160p":
      raise RuntimeError("quality '160p' is not available")
    return _FakeFd([]), b"pre", quality

  class _Pump:
    def __init__(self):
      self.replaced = []

    def replace_stream(self, fd, prebuffer):
      self.replaced.append(prebuffer)
      return True

  pump = _Pump()
  switcher = ss.QualitySwitcher(opener, "1080p60", ["1080p60", "480p", "160p"])
  assert switcher.switch("480p") is False  # no pump attached yet
  switcher.attach(pump)
  assert switcher.switch("1080p60") is False  # already playing

  assert switcher.switch("480p") is True
  _wait_for(lambda: switcher.pending is None)
  assert switcher.current == "480p"
  assert switcher.last_error is None
  assert pump.replaced == [b"pre"]

  assert switcher.switch("160p") is True
  _wait_for(lambda: switcher.pending is None)
  assert switcher.current == "480p"
  assert "not available" in (switcher.last_error or "")
  assert opened == [("480p", True), ("160p", True)]


def test_quality_switcher_reopen_follows_fallback_variant() -> None:
  def opener(quality, strict):
    assert strict is False
    return _FakeFd([]), b"", "720p"

  switcher = ss.QualitySwitcher(opener, "1080p60", ["1080p60", "720p"])
  fd, prebuffer = switcher.reopen()
  assert prebuffer == b""
  assert switcher.current == "720p"


def _wait_for(predicate, timeout: float = 2.0) -> None:
  deadline = time.monotonic() + timeout
  while not predicate():
    assert time.monotonic() < deadline, "condition not met in time"
    time.sleep(0.01)


class _OpenableStream:
  def __init__(self, data: bytes = b"data", fail: bool = False) -> None:
    self._data = data
    self._fail = fail

  def open(self):
    if self._fail:
      raise ss.StreamError("403 Client Error: Forbidden")
    return _FakeFd([self._data])


def _resolved(streams, quality, variant=None):
  return ss.ResolvedStream(
    metadata=StreamMetadata("twitch", "a", "c", "t"),
    stream=streams[quality],
    quality=quality,
    available=sorted(streams),
    variant=variant or quality,
    streams=streams,
  )


def test_cached_opener_switch_reuses_startup_streams() -> None:
  streams = {"1080p60": _OpenableStream(b"hd"), "480p": _OpenableStream(b"sd")}

  def resolve(quality):
    raise AssertionError("must not resolve again")

  opener = ss.CachedVariantOpener(resolve, "best", _resolved(streams, "1080p60"))
  fd, prebuffer, variant = opener("480p", True)
  assert (prebuffer, variant) == (b"sd", "480p")


def test_cached_opener_resolves_again_when_stored_stream_fails() -> None:
  fresh = {"1080p60": _OpenableStream(b"hd"), "480p": _OpenableStream(b"fresh")}
  asked = []

  def resolve(quality):
    asked.append(quality)
    return _resolved(fresh, quality)

  stale = {"1080p60": _OpenableStream(b"hd"), "480p": _OpenableStream(fail=True)}
  opener = ss.CachedVariantOpener(resolve, "best", _resolved(stale, "1080p60"))
  _fd, prebuffer, variant = opener("480p", True)
  assert (prebuffer, variant, asked) == (b"fresh", "480p", ["480p"])

  # The refreshed streams are reused by the next switch.
  _fd, prebuffer, _variant = opener("480p", True)
  assert prebuffer == b"fresh"
  assert asked == ["480p"]


def test_cached_opener_reconnect_always_resolves_with_fallback() -> None:
  streams = {"720p": _OpenableStream(b"hd"), "best": None}
  streams["best"] = streams["720p"]
  asked = []

  def resolve(quality):
    asked.append(quality)
    return _resolved(streams, "best", variant="720p")

  opener = ss.CachedVariantOpener(resolve, "best", _resolved(streams, "720p"))
  _fd, _prebuffer, variant = opener("1080p60", False)
  assert asked == ["1080p60,best"]
  assert variant == "720p"


def test_resolve_stream_matches_resolution_variants(monkeypatch) -> None:
  _patch_parse(monkeypatch)
  streams = {"720p30": object(), "720p60": object(), "480p_alt": object(), "best": object()}
  session = _FakeSession(_FakePluginClass(_FakePlugin(streams, {})))

  # No exact "720p": the same-height variant with the higher frame rate wins over "best".
  assert ss.resolve_stream(session, "https://twitch.tv/x", "720p,best", []).quality == "720p60"
  assert ss.resolve_stream(session, "https://twitch.tv/x", "720p30,best", []).quality == "720p30"
  assert ss.resolve_stream(session, "https://twitch.tv/x", "480p", []).quality == "480p_alt"
  # Unknown resolutions and non-resolution names still fall through to the next candidate.
  assert ss.resolve_stream(session, "https://twitch.tv/x", "1080p,hd,best", []).quality == "best"


def test_cached_opener_lookups_update_metadata_and_streams() -> None:
  fresh = {"720p": _OpenableStream(b"fresh")}
  new_meta = StreamMetadata("twitch", "a", "IRL", "new title")
  asked = []

  def resolve(quality):
    asked.append(quality)
    resolved = _resolved(fresh, "720p")
    resolved.metadata = new_meta
    return resolved

  opener = ss.CachedVariantOpener(resolve, "720p,best", _resolved({"720p": _OpenableStream(fail=True)}, "720p"))
  opener.refresh()
  assert asked == ["720p,best"]
  assert opener.metadata == new_meta
  # The refreshed streams replace the stale stored ones.
  _fd, prebuffer, _variant = opener("720p", True)
  assert prebuffer == b"fresh"
  assert asked == ["720p,best"]


def test_metadata_refresher_calls_refresh_and_survives_errors() -> None:
  calls = []

  class _Opener:
    def refresh(self):
      calls.append(True)
      if len(calls) == 1:
        raise ss.StreamOfflineError("offline")

  refresher = ss.MetadataRefresher(_Opener(), interval_s=0.01)
  refresher.start()
  _wait_for(lambda: len(calls) >= 3)
  refresher.stop()
  refresher._thread.join(timeout=2.0)
  assert not refresher._thread.is_alive()
