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

