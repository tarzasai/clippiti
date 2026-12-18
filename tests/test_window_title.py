from types import SimpleNamespace

from clippiti.ui.app import MainWindow


class _Window:
  _refresh_window_title = MainWindow._refresh_window_title
  _sync_title = MainWindow._sync_title
  set_stream_metadata = MainWindow.set_stream_metadata

  def __init__(self) -> None:
    self.title = ""
    self.switcher = None
    self._ctx = SimpleNamespace(runtime=None)
    self._stream_metadata = None
    self._title_quality = None

  def setWindowTitle(self, title: str) -> None:  # noqa: N802
    self.title = title

  def _quality_switcher(self):
    return self.switcher


def test_title_shows_quality_and_follows_switches() -> None:
  window = _Window()
  metadata = SimpleNamespace(author="streamer", title="hello", category="Chatting", plugin="twitch")
  window.set_stream_metadata(metadata, "1080p60")
  assert window.title == "streamer - hello - Chatting [twitch \u00b7 1080p60] - clippiti"

  window.switcher = SimpleNamespace(current="480p")
  window._sync_title()
  assert window.title == "streamer - hello - Chatting [twitch \u00b7 480p] - clippiti"


def test_title_without_quality_keeps_plain_platform() -> None:
  window = _Window()
  window.set_stream_metadata(SimpleNamespace(author="a", title="t", category="c", plugin="kick"))
  assert window.title == "a - t - c [kick] - clippiti"


def test_title_and_runtime_follow_refreshed_metadata() -> None:
  window = _Window()
  window.set_stream_metadata(SimpleNamespace(author="a", title="old", category="c", plugin="twitch"), "720p")
  fresh = SimpleNamespace(author="a", title="new", category="IRL", plugin="twitch")
  runtime = SimpleNamespace(metadata_source=SimpleNamespace(metadata=fresh), stream_title="old", stream_category="c", stream_author="a")
  window._ctx.runtime = runtime
  window.switcher = SimpleNamespace(current="720p")

  window._sync_title()
  assert window.title == "a - new - IRL [twitch \u00b7 720p] - clippiti"
  assert (runtime.stream_title, runtime.stream_category) == ("new", "IRL")
