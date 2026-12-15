from pathlib import Path

import pytest

from clippiti.ui import notifier as notifier_mod


class _FakeBackend:
  def __init__(self, app_name: str) -> None:
    self.sent: list[dict] = []

  async def send(self, **kwargs) -> str:
    self.sent.append(kwargs)
    return "id"


@pytest.fixture
def notifier(qtbot, monkeypatch):
  monkeypatch.setattr(notifier_mod, "DesktopNotifier", _FakeBackend)
  n = notifier_mod.Notifier(debounce_ms=50)
  yield n
  n.shutdown()


def _wait_sent(qtbot, n, count: int) -> list[dict]:
  qtbot.waitUntil(lambda: len(n._backend.sent) >= count, timeout=2000)
  return n._backend.sent


def test_debounced_snapshots_are_coalesced(qtbot, notifier):
  for i in range(3):
    assert notifier.notify_saved("snapshot", Path(f"/shots/s{i}.png"), debounce=True)
  assert notifier._backend.sent == []

  sent = _wait_sent(qtbot, notifier, 1)
  qtbot.wait(100)
  assert len(sent) == 1
  assert sent[0]["title"] == "3 snapshots saved"
  assert sent[0]["message"] == "/shots"


def test_single_debounced_snapshot_shows_filename(qtbot, notifier):
  notifier.notify_saved("snapshot", Path("/shots/a.png"), debounce=True)
  sent = _wait_sent(qtbot, notifier, 1)
  assert (sent[0]["title"], sent[0]["message"]) == ("Snapshot saved", "a.png")


def test_undebounced_notification_is_immediate_with_open_folder_action(qtbot, notifier, monkeypatch):
  opened: list[str] = []
  monkeypatch.setattr(notifier_mod.QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)

  notifier.notify_saved("clip", Path("/clips/c.mp4"))
  sent = _wait_sent(qtbot, notifier, 1)
  assert (sent[0]["title"], sent[0]["message"]) == ("Clip saved", "c.mp4")

  button = sent[0]["buttons"][0]
  assert button.title == "Open folder"
  # Callbacks fire on the asyncio thread in production; the signal hop queues to Qt.
  button.on_pressed()
  qtbot.waitUntil(lambda: opened == ["/clips"], timeout=2000)


def test_shutdown_flushes_pending(qtbot, monkeypatch):
  monkeypatch.setattr(notifier_mod, "DesktopNotifier", _FakeBackend)
  n = notifier_mod.Notifier(debounce_ms=10_000)
  n.notify_saved("snapshot", Path("/shots/a.png"), debounce=True)
  backend = n._backend
  n.shutdown()
  assert [s["title"] for s in backend.sent] == ["Snapshot saved"]


def test_unavailable_backend_returns_false(qtbot, monkeypatch):
  def _boom(app_name):
    raise RuntimeError("no dbus")

  monkeypatch.setattr(notifier_mod, "DesktopNotifier", _boom)
  n = notifier_mod.Notifier()
  try:
    assert not n.notify_saved("clip", Path("/clips/c.mp4"))
  finally:
    n.shutdown()
