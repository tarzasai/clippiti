"""Rotating stream quality picker overlay.

The entries form a belt (the last one sits right above the first) and the
selected entry always sits in the middle row; Up/Down (or the mouse wheel)
rotate the whole belt around it. Enter confirms, Esc (or Q) cancels.
"""

from PyQt6.QtCore import QEvent, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QKeyEvent, QMouseEvent, QPainter, QPen, QWheelEvent
from PyQt6.QtWidgets import QWidget


class QualityPicker(QWidget):
  selected = pyqtSignal(str)
  cancelled = pyqtSignal()

  MAX_ROWS = 7
  ROW_HEIGHT = 44
  FONT_SIZE = 24
  FONT_SIZE_STEP = 4
  ALPHA_STEP = 80
  MIN_PANEL_WIDTH = 220
  PANEL_RADIUS = 18
  PANEL_PADDING = 12
  CURRENT_MARK = "\u2022"

  def __init__(self, parent: QWidget) -> None:
    super().__init__(parent)
    self._items: list[str] = []
    self._current = ""
    self._index = 0
    self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    self.hide()
    parent.installEventFilter(self)

  # --- public API --------------------------------------------------------

  def open(self, items: list[str], current: str) -> None:
    if not items:
      return
    self._items = list(items)
    self._current = current
    self._index = self._items.index(current) if current in self._items else 0
    parent = self.parentWidget()
    if parent is not None:
      self.setGeometry(parent.rect())
    self.raise_()
    self.show()
    self.setFocus(Qt.FocusReason.PopupFocusReason)
    self.update()

  def is_open(self) -> bool:
    return self.isVisible()

  def selection(self) -> str | None:
    return self._items[self._index] if self._items else None

  def move_selection(self, step: int) -> None:
    if self._items:
      self._index = (self._index + step) % len(self._items)
      self.update()

  def confirm(self) -> None:
    choice = self.selection()
    self._close()
    if choice is not None:
      self.selected.emit(choice)

  def cancel(self) -> None:
    self._close()
    self.cancelled.emit()

  # --- layout ------------------------------------------------------------

  def _row_count(self) -> int:
    # One row per entry (a belt: the last entry sits right above the first),
    # capped for long lists, which then show a rotating window.
    return min(self.MAX_ROWS, len(self._items))

  def _selected_row(self) -> int:
    return self._row_count() // 2

  def _entry_at(self, offset: int) -> str:
    return self._items[(self._index + offset) % len(self._items)]

  def _row_font(self, distance: int) -> QFont:
    font = QFont(self.font())
    font.setPixelSize(max(10, self.FONT_SIZE - self.FONT_SIZE_STEP * distance))
    font.setBold(distance == 0)
    return font

  def _label(self, entry: str) -> str:
    return f"{entry}  {self.CURRENT_MARK}" if entry == self._current else entry

  def _panel_rect(self) -> QRectF:
    metrics = QFontMetrics(self._row_font(0))
    text_width = max((metrics.horizontalAdvance(self._label(item)) for item in self._items), default=0)
    width = max(self.MIN_PANEL_WIDTH, text_width + 4 * self.PANEL_PADDING)
    height = self._row_count() * self.ROW_HEIGHT + 2 * self.PANEL_PADDING
    # Keep the selected row at the center even when it is not the panel's middle row.
    top = self.height() / 2 - self.PANEL_PADDING - (self._selected_row() + 0.5) * self.ROW_HEIGHT
    return QRectF((self.width() - width) / 2, top, width, height)

  def _row_rect(self, panel: QRectF, row: int) -> QRectF:
    return QRectF(
      panel.left() + self.PANEL_PADDING,
      panel.top() + self.PANEL_PADDING + row * self.ROW_HEIGHT,
      panel.width() - 2 * self.PANEL_PADDING,
      self.ROW_HEIGHT,
    )

  # --- events ------------------------------------------------------------

  def eventFilter(self, obj, event) -> bool:  # noqa: N802
    if obj is self.parentWidget() and event.type() == QEvent.Type.Resize and self.isVisible():
      self.setGeometry(obj.rect())
    return super().eventFilter(obj, event)

  def paintEvent(self, event) -> None:  # noqa: N802
    if not self._items:
      return
    painter = QPainter(self)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    panel = self._panel_rect()
    painter.setPen(QPen(QColor(255, 255, 255, 38), 1))
    painter.setBrush(QColor(12, 12, 16, 185))
    painter.drawRoundedRect(panel, self.PANEL_RADIUS, self.PANEL_RADIUS)

    rows = self._row_count()
    middle = self._selected_row()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(255, 255, 255, 40))
    painter.drawRoundedRect(self._row_rect(panel, middle), 10, 10)

    for row in range(rows):
      entry = self._entry_at(row - middle)
      distance = abs(row - middle)
      painter.setFont(self._row_font(distance))
      painter.setPen(QColor(245, 247, 250, max(40, 255 - self.ALPHA_STEP * distance)))
      painter.drawText(self._row_rect(panel, row), Qt.AlignmentFlag.AlignCenter, self._label(entry))
    painter.end()

  def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
    key = event.key()
    if key == Qt.Key.Key_Up:
      self.move_selection(-1)
    elif key == Qt.Key.Key_Down:
      self.move_selection(1)
    elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
      self.confirm()
    elif key in (Qt.Key.Key_Escape, Qt.Key.Key_Q):
      self.cancel()
    # Swallow every other key so player shortcuts do not fire while picking.
    event.accept()

  def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
    delta = event.angleDelta().y()
    if delta:
      self.move_selection(-1 if delta > 0 else 1)
    event.accept()

  def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
    event.accept()
    if event.button() != Qt.MouseButton.LeftButton:
      return
    panel = self._panel_rect()
    pos = event.position()
    if not panel.contains(pos):
      self.cancel()
      return
    middle = self._selected_row()
    for row in range(self._row_count()):
      if self._row_rect(panel, row).contains(pos):
        if row == middle:
          self.confirm()
        else:
          self.move_selection(row - middle)
        return

  def _close(self) -> None:
    self.hide()
    parent = self.parentWidget()
    if parent is not None:
      parent.setFocus(Qt.FocusReason.OtherFocusReason)
