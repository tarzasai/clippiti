from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QWidget

from clippiti.ui.quality import QualityPicker


def _picker(qtbot, items, current):
  host = QWidget()
  host.resize(640, 360)
  qtbot.addWidget(host)
  picker = QualityPicker(host)
  host.show()
  picker.open(items, current)
  picker.host = host  # keep the parent alive for the test's duration
  return picker


def test_opens_on_current_and_wraps_both_ways(qtbot) -> None:
  picker = _picker(qtbot, ["1080p60", "720p", "480p"], "720p")
  assert picker.is_open()
  assert picker.selection() == "720p"

  qtbot.keyClick(picker, Qt.Key.Key_Down)
  qtbot.keyClick(picker, Qt.Key.Key_Down)
  assert picker.selection() == "1080p60"
  qtbot.keyClick(picker, Qt.Key.Key_Up)
  assert picker.selection() == "480p"


def test_enter_confirms_and_closes(qtbot) -> None:
  picker = _picker(qtbot, ["1080p60", "720p", "480p"], "1080p60")
  qtbot.keyClick(picker, Qt.Key.Key_Down)
  with qtbot.waitSignal(picker.selected) as blocker:
    qtbot.keyClick(picker, Qt.Key.Key_Return)
  assert blocker.args == ["720p"]
  assert not picker.is_open()


def test_escape_cancels_without_selection(qtbot) -> None:
  picker = _picker(qtbot, ["1080p60", "720p"], "1080p60")
  chosen = []
  picker.selected.connect(chosen.append)
  qtbot.keyClick(picker, Qt.Key.Key_Down)
  with qtbot.waitSignal(picker.cancelled):
    qtbot.keyClick(picker, Qt.Key.Key_Escape)
  assert chosen == []
  assert not picker.is_open()


def _shown(picker) -> list[str]:
  middle = picker._selected_row()
  return [picker._entry_at(row - middle) for row in range(picker._row_count())]


def test_list_rotates_like_a_belt(qtbot) -> None:
  picker = _picker(qtbot, ["A", "B", "C", "D"], "C")
  assert _shown(picker) == ["A", "B", "C", "D"]
  assert picker.selection() == "C"

  qtbot.keyClick(picker, Qt.Key.Key_Down)
  assert _shown(picker) == ["B", "C", "D", "A"]
  qtbot.keyClick(picker, Qt.Key.Key_Down)
  assert _shown(picker) == ["C", "D", "A", "B"]
  qtbot.keyClick(picker, Qt.Key.Key_Up)
  qtbot.keyClick(picker, Qt.Key.Key_Up)
  qtbot.keyClick(picker, Qt.Key.Key_Up)
  assert _shown(picker) == ["D", "A", "B", "C"]
  assert picker.selection() == "B"


def test_long_lists_show_a_rotating_window(qtbot) -> None:
  items = [str(n) for n in range(9)]
  picker = _picker(qtbot, items, "0")
  assert _shown(picker) == ["6", "7", "8", "0", "1", "2", "3"]
