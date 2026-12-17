"""Task history and six-clock timing inspector window."""

from __future__ import annotations

import datetime as dt

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .brain_client import TaskItem, TaskStep
from .theme import PALETTE

CLOCK_KEYS: list[tuple[str, str, str]] = [
    ("obs", "See", "#6F7B8A"),
    ("net", "Send", "#A7B1BE"),
    ("inf", "Think", "#22C55E"),
    ("line", "Line", "#4ADE80"),
    ("disp", "Act", "#38BDF8"),
    ("app", "App", "#818CF8"),
    ("fb", "Check", "#A855F7"),
]


class ClockBar(QWidget):
    """Proportional stacked timing bar for one executed command."""

    def __init__(self, clocks: dict[str, float | None], max_total_ms: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.clocks = clocks
        self.max_total_ms = max(1.0, max_total_ms)
        self.setFixedHeight(8)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.fillRect(self.rect(), QColor(PALETTE["surface_alt"]))
        x = 0.0
        w = float(self.width())
        for key, _label, hex_color in CLOCK_KEYS:
            val = self.clocks.get(key)
            if not isinstance(val, (int, float)) or val <= 0:
                continue
            seg_w = max(2.0, (float(val) / self.max_total_ms) * w)
            p.fillRect(int(x), 0, int(seg_w), self.height(), QColor(hex_color))
            x += seg_w


class HistoryWindow(QWidget):
    """Split-pane task history with search, replay in dry-run, copy log, and six clocks."""

    replay_requested = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Freefall History")
        self.resize(800, 520)
        self._tasks: list[TaskItem] = []

        root = QHBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(8)
        self._search = QLineEdit(self)
        self._search.setPlaceholderText("Search tasks...")
        self._search.textChanged.connect(self._refresh_list)
        left.addWidget(self._search)

        self._list = QListWidget(self)
        self._list.setFixedWidth(250)
        self._list.currentItemChanged.connect(self._on_selected)
        left.addWidget(self._list, 1)
        root.addLayout(left)

        right = QVBoxLayout()
        right.setSpacing(10)

        self._detail_title = QLabel("No tasks yet", self)
        self._detail_title.setWordWrap(True)
        self._detail_title.setStyleSheet("font-size: 18px; font-weight: 700;")
        right.addWidget(self._detail_title)

        self._detail_meta = QLabel("", self)
        self._detail_meta.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 12px;")
        right.addWidget(self._detail_meta)

        self._notes_lbl = QLabel("", self)
        self._notes_lbl.setWordWrap(True)
        self._notes_lbl.setStyleSheet(f"color: {PALETTE['ink2']};")
        self._notes_lbl.hide()
        right.addWidget(self._notes_lbl)

        # Clock legend
        legend = QHBoxLayout()
        legend.setSpacing(10)
        for _k, name, color in CLOCK_KEYS:
            dot = QLabel(f"<span style='color:{color}'>■</span> {name}", self)
            dot.setStyleSheet(f"color: {PALETTE['ink2']}; font-size: 11px;")
            legend.addWidget(dot)
        legend.addStretch()
        right.addLayout(legend)

        self._scroll = QScrollArea(self)
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._steps_host = QWidget(self._scroll)
        self._steps_lay = QVBoxLayout(self._steps_host)
        self._steps_lay.setContentsMargins(0, 0, 0, 0)
        self._steps_lay.setSpacing(8)
        self._scroll.setWidget(self._steps_host)
        right.addWidget(self._scroll, 1)

        actions = QHBoxLayout()
        self._replay_btn = QPushButton("Replay in Dry-run", self)
        self._replay_btn.clicked.connect(self._on_replay)
        actions.addWidget(self._replay_btn)
        self._copy_btn = QPushButton("Copy log", self)
        self._copy_btn.clicked.connect(self._on_copy)
        actions.addWidget(self._copy_btn)
        actions.addStretch()
        right.addLayout(actions)

        root.addLayout(right, 1)
        self._update_buttons(None)

    def set_tasks(self, tasks: list[TaskItem]) -> None:
        self._tasks = list(tasks)
        self._refresh_list()

    def _refresh_list(self) -> None:
        selected_id = None
        cur = self._list.currentItem()
        if cur is not None:
            selected_id = cur.data(Qt.ItemDataRole.UserRole)

        term = self._search.text().strip().lower()
        visible = [t for t in self._tasks if not term or term in t.title.lower()]
        self._list.clear()
        for t in visible:
            ts = dt.datetime.fromtimestamp(t.started_at).strftime("%H:%M")
            item = QListWidgetItem(f"{t.title}\n{ts} · {t.mode} · {t.state}")
            item.setData(Qt.ItemDataRole.UserRole, t.task_id)
            self._list.addItem(item)
            if t.task_id == selected_id:
                self._list.setCurrentItem(item)

        if self._list.currentItem() is None and self._list.count() > 0:
            self._list.setCurrentRow(0)
        elif self._list.count() == 0:
            self._render_detail(None)

    def _on_selected(self, item: QListWidgetItem | None, _prev) -> None:
        if item is None:
            self._render_detail(None)
            return
        tid = item.data(Qt.ItemDataRole.UserRole)
        task = next((t for t in self._tasks if t.task_id == tid), None)
        self._render_detail(task)

    def _current_task(self) -> TaskItem | None:
        item = self._list.currentItem()
        if item is None:
            return None
        tid = item.data(Qt.ItemDataRole.UserRole)
        return next((t for t in self._tasks if t.task_id == tid), None)

    @staticmethod
    def _step_total_ms(step: TaskStep) -> float:
        return sum(float(v) for k, _lbl, _c in CLOCK_KEYS if isinstance((v := step.clocks.get(k)), (int, float)))

    def _render_detail(self, task: TaskItem | None) -> None:
        while self._steps_lay.count():
            child = self._steps_lay.takeAt(0)
            if child.widget():
                child.widget().deleteLater()

        self._update_buttons(task)
        if task is None:
            self._detail_title.setText("No tasks yet")
            self._detail_meta.setText("")
            self._notes_lbl.hide()
            return

        self._detail_title.setText(task.title)
        dur = (task.ended_at or task.started_at) - task.started_at
        self._detail_meta.setText(f"{task.mode} · {task.state} · {len(task.steps)} actions · {dur:.1f} s")
        if task.notes:
            self._notes_lbl.setText(" ".join(task.notes))
            self._notes_lbl.show()
        else:
            self._notes_lbl.hide()

        max_ms = max([self._step_total_ms(s) for s in task.steps] or [1.0])
        for i, step in enumerate(task.steps, 1):
            card = QFrame(self._steps_host)
            card.setObjectName("Card")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 8, 10, 8)
            cl.setSpacing(5)

            top = QHBoxLayout()
            lbl = QLabel(f"{i}. {step.line}", card)
            lbl.setWordWrap(True)
            top.addWidget(lbl, 1)
            total = self._step_total_ms(step)
            ms_lbl = QLabel(f"{total:.0f} ms" if total > 0 else step.status, card)
            ms_lbl.setStyleSheet(f"color: {PALETTE['ink3']}; font-size: 11px;")
            top.addWidget(ms_lbl)
            cl.addLayout(top)

            if step.clocks:
                cl.addWidget(ClockBar(step.clocks, max_ms, card))
            self._steps_lay.addWidget(card)
        self._steps_lay.addStretch()

    def _update_buttons(self, task: TaskItem | None) -> None:
        self._replay_btn.setEnabled(task is not None)
        self._copy_btn.setEnabled(task is not None and bool(task.steps))

    def _on_replay(self) -> None:
        task = self._current_task()
        if task is not None:
            self.replay_requested.emit(task.title)

    def _on_copy(self) -> None:
        task = self._current_task()
        if task is None:
            return
        lines = [f"{s.line}\t{self._step_total_ms(s):.0f} ms\t{s.status}" for s in task.steps]
        QGuiApplication.clipboard().setText("\n".join(lines))
