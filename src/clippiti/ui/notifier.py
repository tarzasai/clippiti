"""Desktop notifications for saved files (snapshots, clips, recordings).

Backed by desktop-notifier. Its action callbacks only fire while an asyncio loop
is running to receive the platform's DBus/WinRT signals, so the async backend is
driven on a dedicated background loop. Callbacks run on that loop thread and emit
a Qt signal, which is delivered on the notifier's (main) thread.
"""

import asyncio
import logging
import threading
from pathlib import Path

from PyQt6.QtCore import QObject, QTimer, QUrl, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QDesktopServices
from desktop_notifier import Button, DesktopNotifier, Icon

log = logging.getLogger("clippiti")

_LABELS = {
  "snapshot": ("Snapshot saved", "snapshots saved"),
  "clip": ("Clip saved", "clips saved"),
  "recording": ("Recording saved", "recordings saved"),
}


class Notifier(QObject):
  """Notify saved files with an "Open folder" action; optionally debounced per kind."""

  _open_folder_requested = pyqtSignal(str)

  def __init__(
    self,
    app_name: str = "Clippiti",
    icon_path: Path | None = None,
    debounce_ms: int = 1500,
    timeout_s: int = 10,
    parent: QObject | None = None,
  ) -> None:
    super().__init__(parent)
    self._icon = Icon(path=icon_path) if icon_path is not None and icon_path.is_file() else None
    self._debounce_ms = max(0, int(debounce_ms))
    self._timeout_s = timeout_s
    self._pending: dict[str, list[Path]] = {}
    self._timers: dict[str, QTimer] = {}
    self._futures: set = set()
    self._backend = None
    self._loop: asyncio.AbstractEventLoop | None = None
    self._thread: threading.Thread | None = None
    self._open_folder_requested.connect(self._open_folder)
    try:
      self._loop = asyncio.new_event_loop()
      self._thread = threading.Thread(target=self._run_loop, name="clippiti-notifier", daemon=True)
      self._thread.start()
      self._backend = DesktopNotifier(app_name=app_name)
    except Exception as err:
      log.error("notifier: failed to initialize desktop-notifier: %s", err)
      self._backend = None

  def _run_loop(self) -> None:
    asyncio.set_event_loop(self._loop)
    self._loop.run_forever()

  @property
  def available(self) -> bool:
    return self._backend is not None

  def notify_saved(self, kind: str, path: Path, *, debounce: bool = False) -> bool:
    """Queue a "file saved" notification. Returns False if notifications are unavailable.

    With ``debounce``, notifications of the same kind arriving within the debounce
    window are coalesced into a single one.
    """
    if self._backend is None:
      return False
    self._pending.setdefault(kind, []).append(Path(path))
    if not debounce or self._debounce_ms == 0:
      self._flush(kind)
      return True
    timer = self._timers.get(kind)
    if timer is None:
      timer = QTimer(self)
      timer.setSingleShot(True)
      timer.timeout.connect(lambda k=kind: self._flush(k))
      self._timers[kind] = timer
    timer.start(self._debounce_ms)
    return True

  def _flush(self, kind: str) -> None:
    paths = self._pending.pop(kind, [])
    if not paths:
      return
    single, plural = _LABELS.get(kind, ("File saved", "files saved"))
    last = paths[-1]
    folder = last.parent
    if len(paths) == 1:
      title, message = single, last.name
    else:
      title, message = f"{len(paths)} {plural}", str(folder)
    self._send(title, message, folder)

  def _send(self, title: str, message: str, folder: Path) -> None:
    if self._backend is None or self._loop is None:
      return
    open_folder = lambda: self._open_folder_requested.emit(str(folder))  # noqa: E731
    coro = self._backend.send(
      title=title,
      message=message,
      icon=self._icon,
      buttons=[Button("Open folder", on_pressed=open_folder)],
      on_clicked=open_folder,
      timeout=self._timeout_s,
    )
    try:
      future = asyncio.run_coroutine_threadsafe(coro, self._loop)
    except Exception as err:
      coro.close()
      log.error("notifier: send failed: %s", err)
      return
    self._futures.add(future)
    future.add_done_callback(self._on_send_done)

  def _on_send_done(self, future) -> None:
    self._futures.discard(future)
    err = future.exception()
    if err is not None:
      log.error("notifier: send failed: %s", err)

  @pyqtSlot(str)
  def _open_folder(self, folder: str) -> None:
    if not QDesktopServices.openUrl(QUrl.fromLocalFile(folder)):
      log.warning("notifier: could not open folder %s", folder)

  def shutdown(self) -> None:
    for timer in self._timers.values():
      timer.stop()
    for kind in list(self._pending):
      self._flush(kind)
    for future in list(self._futures):
      try:
        future.result(timeout=2)
      except Exception:
        pass
    if self._loop is not None:
      self._loop.call_soon_threadsafe(self._loop.stop)
    if self._thread is not None:
      self._thread.join(timeout=2)
