"""Reusable widgets: cards, drop zone, track list and tables, the mastering
panel, plain-language summaries, the advanced settings panel and the player.

Widgets read and change state only through the Session. All styling comes from
theme.qss (via objectName and dynamic properties) and theme.py.
"""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSlider,
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from audio.analysis import FLOOR_DB, SUBTYPES, format_duration
from audio.fixes import Suggestion
from audio.processing import (
    ADJUST_TONE_RANGE,
    ADJUST_VOLUME_RANGE,
    TrackAdjustment,
    CEILING_RANGE,
    GAP_RANGE,
    OUTPUT_SUBTYPE_CHOICES,
    TARGET_LUFS_RANGE,
)
from audio.summary import clipping_warning

from . import theme
from .playback import PlaybackEngine
from .session import Session, Track
from .tooltips import RESULT_COLUMN_TIPS, TIPS, tip
from .visualizers import LoudnessMeter, TruePeakIndicator, deviation_color

ICON_SIZE = QSize(18, 18)


# ---------------------------------------------------------------------------
# Formatting
# ---------------------------------------------------------------------------

def fmt_lufs(value: float | None, unit: bool = True) -> str:
    if value is None or not math.isfinite(value) or value <= FLOOR_DB:
        return "—"
    return f"{value:.1f} LUFS" if unit else f"{value:.1f}"


def fmt_db(value: float | None, unit: str = "dB", signed: bool = False) -> str:
    if value is None or not math.isfinite(value) or value <= FLOOR_DB:
        return "—"
    return f"{value:+.1f} {unit}" if signed else f"{value:.1f} {unit}"


def track_meta_text(track: Track) -> str:
    if track.fmt is None:
        return track.filename
    return f"{track.fmt.bit_depth_label} · {track.fmt.samplerate_label} · {format_duration(track.fmt.duration_s)}"


def loudness_phrase(value: float | None, target: float) -> str:
    """Plain-language position of a loudness reading relative to the target."""
    if value is None or not math.isfinite(value):
        return "Waiting for a measurement"
    standard = "the target"
    off = value - target
    if abs(off) <= 0.5:
        return f"Volume matched to {standard}"
    if abs(off) <= 1.5:
        return f"Close to {standard}"
    return f"Quieter than {standard}" if off < 0 else f"Louder than {standard}"


def set_prop(widget: QWidget, name: str, value) -> None:
    if widget.property(name) != value:
        widget.setProperty(name, value)
        theme.repolish(widget)


def label(text: str = "", role: str | None = None, wrap: bool = False, name: str | None = None) -> QLabel:
    w = QLabel(text)
    if role:
        w.setProperty("role", role)
    if name:
        w.setObjectName(name)
    w.setWordWrap(wrap)
    return w


def button(text: str, variant: str | None = None, icon_name: str | None = None, tip_key: str | None = None,
           icon_color: str = "text_muted") -> QPushButton:
    b = QPushButton(text)
    if variant:
        b.setProperty("variant", variant)
    if icon_name:
        b.setIcon(theme.icon(icon_name, icon_color, active="text"))
        b.setIconSize(ICON_SIZE)
    if tip_key:
        b.setToolTip(tip(tip_key))
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    return b


class _WheelScrollsColumn(QObject):
    """Hands the mouse wheel over a value control to the scroll bar of the column it is in."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Wheel:
            parent = watched.parentWidget()
            while parent is not None and not isinstance(parent, QScrollArea):     # controls can change column
                parent = parent.parentWidget()
            if parent is not None:
                QApplication.sendEvent(parent.verticalScrollBar(), event)
            return True
        return False


def wheel_scrolls_past_controls(owner: QObject, widgets: list[QWidget]) -> None:
    """Scrolling a side column must never change a setting it passes over: spin boxes,
    sliders and drop-downs ignore the wheel there (clicks and the keyboard still work)."""
    guard = _WheelScrollsColumn(owner)
    for widget in widgets:
        for control in widget.findChildren(QWidget):
            if isinstance(control, (QAbstractSpinBox, QAbstractSlider, QComboBox)):
                control.setFocusPolicy(Qt.FocusPolicy.StrongFocus)     # the wheel no longer gives them focus
                control.installEventFilter(guard)


# ---------------------------------------------------------------------------
# Small building blocks
# ---------------------------------------------------------------------------

class InfoDot(QLabel):
    """A small (i) icon that carries an explanatory tooltip."""

    def __init__(self, tip_key: str) -> None:
        super().__init__()
        self.setPixmap(theme.icon("ph.info", "text_faint").pixmap(QSize(14, 14)))
        self.setToolTip(tip(tip_key))
        self.setCursor(Qt.CursorShape.WhatsThisCursor)


class Card(QFrame):
    """Rounded panel with an optional caption header."""

    def __init__(self, title: str = "", tip_key: str | None = None, emphasis: bool = False,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("Card")
        if emphasis:
            self.setProperty("emphasis", True)
        outer = QVBoxLayout(self)
        m = theme.SPACE["md"]
        outer.setContentsMargins(m, m, m, m)
        outer.setSpacing(theme.SPACE["sm"] + 4)
        self.header = QHBoxLayout()
        self.header.setSpacing(theme.SPACE["sm"])
        if title:
            caption = label(title.upper(), "caption")
            self.header.addWidget(caption)
            if tip_key:
                caption.setToolTip(tip(tip_key))
                self.header.addWidget(InfoDot(tip_key))
            self.header.addStretch(1)
            outer.addLayout(self.header)
        self.body = QVBoxLayout()
        self.body.setContentsMargins(0, 0, 0, 0)
        self.body.setSpacing(theme.SPACE["sm"])
        outer.addLayout(self.body, 1)


class Chip(QLabel):
    def __init__(self, text: str = "", kind: str = "neutral") -> None:
        super().__init__(text)
        self.setObjectName("Chip")
        self.setProperty("chip", kind)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

    def set_kind(self, kind: str, text: str) -> None:
        self.setText(text)
        set_prop(self, "chip", kind)


class Notice(QFrame):
    """A tinted box with an icon and a plain-language message."""

    ICONS = {"warn": ("ph.warning-fill", "warn"), "bad": ("ph.x-circle-fill", "bad"), "info": ("ph.info-fill", "accent")}

    def __init__(self, text: str, level: str = "warn") -> None:
        super().__init__()
        self.setObjectName("Notice")
        self.setProperty("level", level)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.setSpacing(10)
        icon_name, color_name = self.ICONS[level]
        glyph = QLabel()
        glyph.setPixmap(theme.icon(icon_name, color_name).pixmap(QSize(16, 16)))
        glyph.setAlignment(Qt.AlignmentFlag.AlignTop)
        text_label = label(text, wrap=True, name="NoticeText")
        text_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(glyph, 0, Qt.AlignmentFlag.AlignTop)
        layout.addWidget(text_label, 1)


class Reassurance(QWidget):
    """'Your original files are never modified', with a lock icon."""

    def __init__(self) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        glyph = QLabel()
        glyph.setPixmap(theme.icon("ph.shield-check", "text_faint").pixmap(QSize(14, 14)))
        text = label("Your original files are never modified", name="Reassurance")
        layout.addWidget(glyph)
        layout.addWidget(text)
        layout.addStretch(1)
        self.setToolTip(tip("originals_safe"))


class SegmentedControl(QFrame):
    changed = Signal(str)

    def __init__(self, options: list[tuple[str, str]], tip_key: str | None = None) -> None:
        super().__init__()
        self.setObjectName("Segmented")
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(3, 3, 3, 3)
        layout.setSpacing(2)
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._buttons: dict[str, QPushButton] = {}
        for key, text in options:
            b = QPushButton(text)
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            if tip_key:
                b.setToolTip(tip(tip_key))
            self._group.addButton(b)
            self._buttons[key] = b
            layout.addWidget(b)
            b.clicked.connect(lambda _=False, k=key: self.changed.emit(k))

    def set_current(self, key: str) -> None:
        if key in self._buttons:
            self._buttons[key].setChecked(True)

    def set_text(self, key: str, text: str) -> None:
        self._buttons[key].setText(text)

    def current(self) -> str:
        return next((k for k, b in self._buttons.items() if b.isChecked()), "")

    def set_enabled_key(self, key: str, enabled: bool) -> None:
        self._buttons[key].setEnabled(enabled)


class SideColumns(QWidget):
    """The controls beside the plots, all in view at once: two columns, or a single one when
    there isn't enough width. A column only scrolls when the window is too short for it."""

    def __init__(self, pinned: QWidget, first: list[QWidget], second: list[QWidget]) -> None:
        super().__init__()
        self.setMinimumWidth(theme.SIDE_PANEL_WIDTH)
        self._second = second
        self._two: bool | None = None
        gap = theme.SPACE["sm"]
        self.scrolls: list[QScrollArea] = []
        self._columns: list[QVBoxLayout] = []
        for widgets in (first, []):                         # resizeEvent places the second group
            body = QWidget()
            body.setObjectName("ScrollBody")
            column = QVBoxLayout(body)
            column.setContentsMargins(0, 0, gap, 0)         # keeps the scroll bar off the cards
            column.setSpacing(gap)
            for widget in widgets:
                column.addWidget(widget)
            column.addStretch(1)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QFrame.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            scroll.setWidget(body)
            self.scrolls.append(scroll)
            self._columns.append(column)
        wheel_scrolls_past_controls(self, first + second)
        left = QVBoxLayout()
        left.setSpacing(gap)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, gap, 0)                # same width as the cards below
        top.addWidget(pinned)
        left.addLayout(top)
        left.addWidget(self.scrolls[0], 1)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(gap)
        layout.addLayout(left, 1)
        layout.addWidget(self.scrolls[1], 1)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        two = self.width() >= theme.TWO_COLUMNS_MIN_WIDTH
        if two == self._two:
            return
        self._two = two
        column = self._columns[1 if two else 0]
        for widget in self._second:
            column.insertWidget(column.count() - 1, widget)
        self.scrolls[1].setVisible(two)


# ---------------------------------------------------------------------------
# Drop zone
# ---------------------------------------------------------------------------

def wav_paths_from_mime(mime) -> list[str]:
    if not mime.hasUrls():
        return []
    paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile()]
    return [p for p in paths if Path(p).is_dir() or p.lower().endswith(".wav")]


class DropZone(QFrame):
    """Where tracks come in: drag files or folders here, or browse."""

    filesDropped = Signal(list)
    browseRequested = Signal()

    def __init__(self, compact: bool = False) -> None:
        super().__init__()
        self.setObjectName("DropZoneCompact" if compact else "DropZone")
        self.setProperty("active", False)
        self.setAcceptDrops(True)
        if compact:
            layout = QHBoxLayout(self)
            layout.setContentsMargins(12, 10, 12, 10)
            layout.setSpacing(8)
            glyph = QLabel()
            glyph.setPixmap(theme.icon("ph.plus", "text_faint").pixmap(QSize(14, 14)))
            layout.addWidget(glyph)
            layout.addWidget(label("Drop more WAV files here, or", "faint"))
            browse = button("browse", "link", tip_key="add_files")
            browse.clicked.connect(self.browseRequested)
            layout.addWidget(browse)
            layout.addStretch(1)
            return

        layout = QVBoxLayout(self)
        layout.setContentsMargins(48, 48, 48, 48)
        layout.setSpacing(theme.SPACE["md"])
        layout.addStretch(1)
        art = QLabel()
        art.setObjectName("DropIcon")
        art.setAlignment(Qt.AlignmentFlag.AlignCenter)
        art.setPixmap(theme.icon("ph.upload-simple", "accent").pixmap(QSize(32, 32)))
        layout.addWidget(art, 0, Qt.AlignmentFlag.AlignHCenter)
        title = label("Drop your album’s WAV files here", "display")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)
        hint = label("Any mix of bit depths and sample rates works. Each file keeps its own format.", "muted", wrap=True)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(hint)
        choose = button("Choose Files…", icon_name="ph.folder-open", tip_key="add_files")
        choose.clicked.connect(self.browseRequested)
        layout.addSpacing(theme.SPACE["sm"])
        layout.addWidget(choose, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(theme.SPACE["sm"])
        safe = Reassurance()
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(safe)
        row.addStretch(1)
        layout.addLayout(row)
        layout.addStretch(1)

    def dragEnterEvent(self, event) -> None:
        if wav_paths_from_mime(event.mimeData()):
            event.acceptProposedAction()
            set_prop(self, "active", True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event) -> None:
        set_prop(self, "active", False)

    def dropEvent(self, event) -> None:
        set_prop(self, "active", False)
        paths = wav_paths_from_mime(event.mimeData())
        if paths:
            event.acceptProposedAction()
            self.filesDropped.emit(paths)


# ---------------------------------------------------------------------------
# Track list (Simple mode) and track table (Advanced mode)
# ---------------------------------------------------------------------------

def status_chip(track: Track) -> tuple[str, str]:
    if track.status == "processing":
        return "processing", f"Processing {int(track.progress * 100)}%"
    return track.status, track.status_label


class TrackRow(QWidget):
    def __init__(self, track: Track) -> None:
        super().__init__()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        grid = QGridLayout(self)
        grid.setContentsMargins(10, 10, 10, 10)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(2)
        self.number = label("", name="TrackNumber")
        self.number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title = label("", name="TrackTitle")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.meta = label("", name="TrackMeta")
        self.meta.setToolTip(tip("format"))
        self.warning = QLabel()
        self.warning.setPixmap(theme.icon("ph.warning-fill", "warn").pixmap(QSize(14, 14)))
        self.warning.setToolTip(tip("clipping"))
        self.chip = Chip()
        self.summary = label("", wrap=True, name="TrackSummary")
        self.progress = QProgressBar()
        self.progress.setProperty("size", "thin")
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        meta_row = QHBoxLayout()
        meta_row.setSpacing(6)
        meta_row.addWidget(self.meta)
        meta_row.addWidget(self.warning)
        meta_row.addStretch(1)
        grid.addWidget(self.number, 0, 0, 2, 1, Qt.AlignmentFlag.AlignTop)
        grid.addWidget(self.title, 0, 1)
        grid.addWidget(self.chip, 0, 2, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        grid.addLayout(meta_row, 1, 1, 1, 2)
        grid.addWidget(self.summary, 2, 1, 1, 2)
        grid.addWidget(self.progress, 3, 1, 1, 2)
        grid.setColumnStretch(1, 1)
        self.update_from(track)

    def update_from(self, track: Track) -> None:
        self.number.setText(str(track.track_number))
        self.title.setText(track.title or track.filename)
        self.title.setToolTip(track.path)
        self.meta.setText(track_meta_text(track))
        kind, text = status_chip(track)
        self.chip.set_kind(kind, text)
        clipped = track.analysis is not None and track.analysis.clipping.clipped
        self.warning.setVisible(clipped)
        summary = ""
        if track.status == "failed":
            summary = track.error
        elif track.status == "processing":
            summary = track.stage
        elif track.result is not None and track.result.description is not None:
            summary = track.result.description.headline
        self.summary.setText(summary)
        self.summary.setVisible(bool(summary))
        self.progress.setVisible(track.status == "processing")
        self.progress.setValue(int(track.progress * 1000))


class TrackList(QListWidget):
    """Simple-mode list of the album's tracks with a status for each."""

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.session = session
        self.setObjectName("TrackList")
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        self._rows: dict[int, tuple[QListWidgetItem, TrackRow]] = {}
        self._syncing = False
        session.tracksChanged.connect(self.rebuild)
        session.trackChanged.connect(self.update_track)
        session.selectionChanged.connect(self._select)
        self.itemSelectionChanged.connect(self._on_selection)
        remove = QAction("Remove from Album", self)
        remove.setShortcut(QKeySequence.StandardKey.Delete)
        remove.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        remove.triggered.connect(self._remove_selected)
        self.addAction(remove)
        self.rebuild()

    def rebuild(self) -> None:
        self._syncing = True
        self.clear()
        self._rows.clear()
        for track in self.session.tracks:
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, track.uid)
            row = TrackRow(track)
            self.addItem(item)
            self.setItemWidget(item, row)
            self._rows[track.uid] = (item, row)
            self._fit(item, row)
        self._syncing = False
        self._select(self.session.selected_uid)

    def _fit(self, item: QListWidgetItem, row: TrackRow) -> None:
        """Size a row for the list's width, so wrapped summaries are never cut off."""
        width = max(120, self.viewport().width())
        layout = row.layout()
        height = layout.heightForWidth(width) if layout.hasHeightForWidth() else row.sizeHint().height()
        item.setSizeHint(QSize(width, max(height, row.minimumSizeHint().height())))

    def update_track(self, uid: int) -> None:
        entry = self._rows.get(uid)
        track = self.session.track(uid)
        if entry is None or track is None:
            return
        item, row = entry
        row.update_from(track)
        self._fit(item, row)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        for uid in self._rows:
            self.update_track(uid)

    def _select(self, uid: int) -> None:
        entry = self._rows.get(uid)
        self._syncing = True
        if entry is None:
            self.clearSelection()
        else:
            self.setCurrentItem(entry[0])
            self.scrollToItem(entry[0])
        self._syncing = False

    def _on_selection(self) -> None:
        if self._syncing:
            return
        items = self.selectedItems()
        if items:
            self.session.select(items[0].data(Qt.ItemDataRole.UserRole))

    def _remove_selected(self) -> None:
        items = self.selectedItems()
        if items:
            self.session.remove(items[0].data(Qt.ItemDataRole.UserRole))

    def _menu(self, pos) -> None:
        item = self.itemAt(pos)
        if item is None or self.session.busy:
            return
        menu = QMenu(self)
        action = menu.addAction(theme.icon("ph.x", "text_muted"), "Remove from Album")
        action.setToolTip(tip("remove_track"))
        if menu.exec(self.viewport().mapToGlobal(pos)) is action:
            self.session.remove(item.data(Qt.ItemDataRole.UserRole))


def _table_item(text: str, editable: bool = False, align=Qt.AlignmentFlag.AlignLeft) -> QTableWidgetItem:
    item = QTableWidgetItem(text)
    flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
    if editable:
        flags |= Qt.ItemFlag.ItemIsEditable
    item.setFlags(flags)
    item.setTextAlignment(align | Qt.AlignmentFlag.AlignVCenter)
    return item


def _style_table(table: QTableWidget) -> None:
    table.setObjectName("DataTable")
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setAlternatingRowColors(False)
    table.setShowGrid(False)
    table.setWordWrap(False)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(36)
    table.horizontalHeader().setHighlightSections(False)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
    table.setFocusPolicy(Qt.FocusPolicy.StrongFocus)


STATUS_COLORS = {"analyzing": "info", "waiting": "text_muted", "processing": "info", "done": "good",
                 "previewed": "accent", "failed": "bad"}


class TrackTable(QTableWidget):
    """Advanced-mode track table with editable number, title and artist."""

    COLUMNS = (("#", "track_number"), ("Title", "track_title"), ("Artist", "track_artist"),
               ("Bit depth", "format"), ("Rate", "sample_rate"), ("Length", None), ("Status", None))

    def __init__(self, session: Session) -> None:
        super().__init__(0, len(self.COLUMNS))
        self.session = session
        _style_table(self)
        self.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked | QAbstractItemView.EditTrigger.EditKeyPressed
                             | QAbstractItemView.EditTrigger.SelectedClicked)
        for col, (title, key) in enumerate(self.COLUMNS):
            header = QTableWidgetItem(title)
            if key:
                header.setToolTip(tip(key))
            self.setHorizontalHeaderItem(col, header)
        head = self.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        head.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 40), (2, 96), (3, 92), (4, 76), (5, 56), (6, 96)):
            self.setColumnWidth(col, width)
        head.moveSection(6, 2)              # Status next to the title: in view even when the panel is narrow
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._syncing = False
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._menu)
        session.tracksChanged.connect(self.rebuild)
        session.trackChanged.connect(self.update_track)
        session.selectionChanged.connect(self._select)
        self.itemChanged.connect(self._on_edit)
        self.itemSelectionChanged.connect(self._on_selection)
        remove = QAction("Remove from Album", self)
        remove.setShortcut(QKeySequence.StandardKey.Delete)
        remove.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
        remove.triggered.connect(self._remove_selected)
        self.addAction(remove)
        self.rebuild()

    def _row_values(self, track: Track) -> list[str]:
        fmt = track.fmt
        return [
            str(track.track_number),
            track.title,
            track.artist,
            SUBTYPES[fmt.subtype][0] if fmt else "—",
            fmt.samplerate_label if fmt else "—",
            format_duration(fmt.duration_s) if fmt else "—",
            status_chip(track)[1],
        ]

    def rebuild(self) -> None:
        self._syncing = True
        self.setRowCount(len(self.session.tracks))
        for row, track in enumerate(self.session.tracks):
            for col, text in enumerate(self._row_values(track)):
                item = _table_item(text, editable=col in (0, 1, 2),
                                   align=Qt.AlignmentFlag.AlignRight if col == 0 else Qt.AlignmentFlag.AlignLeft)
                item.setData(Qt.ItemDataRole.UserRole, track.uid)
                if col == 1:
                    item.setToolTip(track.path)
                self.setItem(row, col, item)
            self._color_status(row, track)
        self._syncing = False
        self._select(self.session.selected_uid)

    def _color_status(self, row: int, track: Track) -> None:
        item = self.item(row, 6)
        if item is not None:
            item.setForeground(theme.color(STATUS_COLORS[track.status]))
            item.setToolTip(track.error if track.status == "failed" else "")

    def update_track(self, uid: int) -> None:
        row = self.session.index_of(uid)
        track = self.session.track(uid)
        if track is None or row < 0 or row >= self.rowCount():
            return
        self._syncing = True
        for col, text in enumerate(self._row_values(track)):
            item = self.item(row, col)
            if item is not None and item.text() != text and not (self.state() == QAbstractItemView.State.EditingState
                                                                and self.currentRow() == row and self.currentColumn() == col):
                item.setText(text)
        self._color_status(row, track)
        self._syncing = False

    def _on_edit(self, item: QTableWidgetItem) -> None:
        if self._syncing:
            return
        uid = item.data(Qt.ItemDataRole.UserRole)
        col = item.column()
        track = self.session.track(uid)
        if track is None:
            return
        if col == 0:
            text = item.text().strip()
            if text.isdigit() and int(text) > 0:
                self.session.set_track_meta(uid, number=int(text))
            else:
                self._syncing = True
                item.setText(str(track.track_number))
                self._syncing = False
        elif col == 1:
            self.session.set_track_meta(uid, title=item.text() or track.title)
        elif col == 2:
            self.session.set_track_meta(uid, artist=item.text())

    def _select(self, uid: int) -> None:
        row = self.session.index_of(uid)
        self._syncing = True
        if row < 0:
            self.clearSelection()
        elif self.currentRow() != row:
            self.selectRow(row)
        self._syncing = False

    def _on_selection(self) -> None:
        if self._syncing:
            return
        rows = self.selectionModel().selectedRows()
        if rows:
            item = self.item(rows[0].row(), 0)
            if item is not None:
                self.session.select(item.data(Qt.ItemDataRole.UserRole))

    def _remove_selected(self) -> None:
        if self.state() == QAbstractItemView.State.EditingState:
            return
        rows = self.selectionModel().selectedRows()
        if rows:
            self.session.remove(self.item(rows[0].row(), 0).data(Qt.ItemDataRole.UserRole))

    def _menu(self, pos) -> None:
        item = self.itemAt(pos)
        if item is None or self.session.busy:
            return
        menu = QMenu(self)
        action = menu.addAction(theme.icon("ph.x", "text_muted"), "Remove from Album")
        if menu.exec(self.viewport().mapToGlobal(pos)) is action:
            self.session.remove(item.data(Qt.ItemDataRole.UserRole))


class ResultsTable(QTableWidget):
    """Before/after measurements for every track (Advanced mode)."""

    COLUMNS = ("#", "Track", "Format", "Loudness before", "Loudness after", "Gain",
               "True peak before", "True peak after", "Limiting", "Clipping", "Result")

    def __init__(self, session: Session) -> None:
        super().__init__(0, len(self.COLUMNS))
        self.session = session
        _style_table(self)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for col, title in enumerate(self.COLUMNS):
            header = QTableWidgetItem(title)
            key = RESULT_COLUMN_TIPS.get(title)
            if key:
                header.setToolTip(tip(key))
            self.setHorizontalHeaderItem(col, header)
        head = self.horizontalHeader()
        head.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        head.setStretchLastSection(True)
        for col, width in enumerate((40, 200, 150, 112, 112, 72, 118, 112, 80, 80)):
            self.setColumnWidth(col, width)
        self._syncing = False
        session.tracksChanged.connect(self.rebuild)
        session.trackChanged.connect(self._update_row)
        session.selectionChanged.connect(self._select)
        session.settingsChanged.connect(self.rebuild)
        self.itemSelectionChanged.connect(self._on_selection)
        self.rebuild()

    def _cells(self, track: Track) -> list[tuple[str, str | None, str]]:
        """(text, colour name, tooltip) for each column."""
        a, r = track.analysis, track.result
        target = self.session.track_target(track)
        fmt = track.fmt
        fmt_text = fmt.summary if fmt else "—"
        if r is not None and r.ok and r.output_subtype and fmt and r.output_subtype != fmt.subtype:
            fmt_text = f"{fmt_text} → {SUBTYPES[r.output_subtype][0]}"
        before_lufs = a.measurements.lufs if a else None
        before_tp = a.measurements.true_peak_db if a else None
        cells = [
            (str(track.track_number), None, ""),
            (track.title, None, track.path),
            (fmt_text, None, ""),
            (fmt_lufs(before_lufs), None, ""),
        ]
        if r is not None and r.ok:
            color = deviation_color(r.after.lufs, target + r.adjustment.volume_db) if math.isfinite(r.after.lufs) else None
            cells += [
                (fmt_lufs(r.after.lufs), color, ""),
                (fmt_db(r.gain_db, signed=True), None, ""),
                (fmt_db(before_tp, "dBTP"), "bad" if before_tp is not None and before_tp > 0 else None, ""),
                (fmt_db(r.after.true_peak_db, "dBTP"), None, ""),
                (f"{r.limiter.max_reduction_db:.1f} dB" if r.limiter.max_reduction_db >= 0.1 else "None",
                 "warn" if r.limiter.max_reduction_db >= 6 else None, ""),
            ]
        else:
            cells += [("—", None, ""), ("—", None, ""),
                      (fmt_db(before_tp, "dBTP"), "bad" if before_tp is not None and before_tp > 0 else None, ""),
                      ("—", None, ""), ("—", None, "")]
        clipped = a is not None and a.clipping.clipped
        cells.append(("Yes" if clipped else ("No" if a else "—"), "bad" if clipped else None,
                      clipping_warning(a.clipping, a.fmt) or "" if a else ""))
        if track.status == "failed":
            cells.append((track.error, "bad", track.error))
        elif r is not None and r.description is not None:
            text = r.description.headline + (" (preview)" if r.dry_run else "")
            cells.append((text, None, "\n".join(r.description.details + r.description.warnings)))
        else:
            cells.append((track.status_label, None, ""))
        return cells

    def rebuild(self) -> None:
        self._syncing = True
        self.setRowCount(len(self.session.tracks))
        for row, track in enumerate(self.session.tracks):
            self._fill(row, track)
        self._syncing = False
        self._select(self.session.selected_uid)

    def _fill(self, row: int, track: Track) -> None:
        for col, (text, color_name, tooltip) in enumerate(self._cells(track)):
            numeric = col in (0, 3, 4, 5, 6, 7, 8)
            item = _table_item(text, align=Qt.AlignmentFlag.AlignRight if numeric else Qt.AlignmentFlag.AlignLeft)
            item.setData(Qt.ItemDataRole.UserRole, track.uid)
            item.setForeground(theme.color(color_name or ("text" if col in (1, 4) else "text_muted")))
            if numeric:
                item.setFont(theme.font("body", tabular=True))
            if tooltip:
                item.setToolTip(tooltip)
            self.setItem(row, col, item)

    def _update_row(self, uid: int) -> None:
        row = self.session.index_of(uid)
        track = self.session.track(uid)
        if track is not None and 0 <= row < self.rowCount():
            self._syncing = True
            self._fill(row, track)
            self._syncing = False

    def _select(self, uid: int) -> None:
        row = self.session.index_of(uid)
        self._syncing = True
        if row < 0:
            self.clearSelection()
        elif self.currentRow() != row:
            self.selectRow(row)
        self._syncing = False

    def _on_selection(self) -> None:
        if self._syncing:
            return
        rows = self.selectionModel().selectedRows()
        if rows:
            item = self.item(rows[0].row(), 0)
            if item is not None:
                self.session.select(item.data(Qt.ItemDataRole.UserRole))


# ---------------------------------------------------------------------------
# Mastering panel and summaries
# ---------------------------------------------------------------------------

class MasterPanel(Card):
    """The one primary action, its secondary preview link, progress and outcome."""

    openOutputRequested = Signal()

    def __init__(self, session: Session) -> None:
        super().__init__(emphasis=True)
        self.session = session
        self.master = button("Master My Album", "primary", tip_key="master")
        self.master.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.master.clicked.connect(lambda: session.start(dry_run=False))
        self.explain = label("", "faint", wrap=True)
        self.explain.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview = button("Preview Results First", "link", tip_key="preview")
        self.preview.clicked.connect(lambda: session.start(dry_run=True))

        self.progress = QProgressBar()
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.stage = label("", "faint", wrap=True)
        self.cancel = button("Cancel", "ghost", "ph.x", "cancel")
        self.cancel.clicked.connect(session.cancel)
        busy_row = QHBoxLayout()
        busy_row.setSpacing(8)
        busy_row.addWidget(self.stage, 1)
        busy_row.addWidget(self.cancel)
        self.busy_box = QWidget()
        busy = QVBoxLayout(self.busy_box)
        busy.setContentsMargins(0, 4, 0, 0)
        busy.setSpacing(8)
        busy.addWidget(self.progress)
        busy.addLayout(busy_row)

        self.outcome = label("", "body", wrap=True)
        self.outcome_icon = QLabel()
        outcome_row = QHBoxLayout()
        outcome_row.setSpacing(8)
        outcome_row.addWidget(self.outcome_icon, 0, Qt.AlignmentFlag.AlignTop)
        outcome_row.addWidget(self.outcome, 1)
        self.open_output = button("Open Output Folder", icon_name="ph.folder-open", tip_key="open_output")
        self.open_output.clicked.connect(self.openOutputRequested)
        self.outcome_box = QWidget()
        outcome = QVBoxLayout(self.outcome_box)
        outcome.setContentsMargins(0, 4, 0, 0)
        outcome.setSpacing(8)
        outcome.addLayout(outcome_row)
        outcome.addWidget(self.open_output)
        self.stale = Notice("You changed a setting after mastering. Master again to apply it.", "info")

        self.body.setSpacing(10)
        self.body.addWidget(self.master)
        self.body.addWidget(self.explain)
        self.body.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignHCenter)
        self.body.addWidget(self.busy_box)
        self.body.addWidget(self.outcome_box)
        self.body.addWidget(self.stale)
        self.body.addWidget(Reassurance())

        session.busyChanged.connect(self.refresh)
        session.tracksChanged.connect(self.refresh)
        session.trackChanged.connect(lambda _uid: self.refresh())
        session.settingsChanged.connect(self.refresh)
        session.batchProgress.connect(self._on_progress)
        session.batchFinished.connect(self._on_finished)
        self.refresh()

    def refresh(self) -> None:
        s = self.session
        busy = s.busy
        self.master.setEnabled(s.can_master)
        self.preview.setEnabled(s.can_master)
        self.preview.setVisible(not busy)
        self.busy_box.setVisible(busy)
        target = s.settings.target_lufs
        if not s.tracks:
            self.explain.setText("Add your songs to get started.")
        elif s.analyzing:
            self.explain.setText("Analyzing your files…")
        else:
            pending = s.pending_suggestions()
            noun = "suggestion" if pending == 1 else "suggestions"
            self.explain.setText(
                ("Brings your loudest song" if s.settings.keep_differences else "Brings every song")
                + f" to {target:g} LUFS"
                + (", as loud as your album gets without losing punch." if s.settings.auto_target else ".")
                + (" The level differences between songs are kept." if s.settings.keep_differences else "")
                + f" Peaks stay under {s.settings.ceiling_dbtp:g} dBTP."
                + (f" {pending} {noun} to review." if pending else ""))
        self.explain.setVisible(not busy)
        show_outcome = bool(s.last_summary) and not busy and s.last_run_dry is not None and bool(s.tracks)
        if show_outcome:
            nothing_saved = " Nothing was saved yet." if s.last_run_dry and s.last_run_ok else ""
            self.outcome.setText(s.last_summary + nothing_saved)
            glyph, color_name = ("ph.check-circle-fill", "good") if s.last_run_ok else ("ph.warning-fill", "warn")
            self.outcome_icon.setPixmap(theme.icon(glyph, color_name).pixmap(QSize(18, 18)))
        self.outcome_box.setVisible(show_outcome)
        self.open_output.setVisible(show_outcome and not s.last_run_dry and bool(s.output_dirs))
        self.stale.setVisible(s.results_stale and not busy)

    def _on_progress(self, fraction: float, stage: str) -> None:
        self.progress.setValue(int(fraction * 1000))
        self.stage.setText(stage)

    def _on_finished(self, _dry_run: bool, _cancelled: bool, _summary: str) -> None:
        self.progress.setValue(0)
        self.refresh()


class ReferencePicker(QComboBox):
    """The song whose tone the album is matched to: none, a track of the album, or any other file."""

    CHOOSE = "choose"

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.session = session
        self._shown: tuple | None = None
        self.setToolTip(tip("eq_reference"))
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(12)
        self.activated.connect(self._on_activated)
        for signal in (session.settingsChanged, session.tracksChanged, session.trackChanged):
            signal.connect(self.refresh)
        self.refresh()

    def refresh(self, *_args) -> None:
        s = self.session
        items = [("None", None)] + [(f"{t.track_number}. {t.title}", t.path) for t in s.tracks]
        current = 0
        if s.settings.eq_match:
            track = s.reference_track()
            if track is not None:
                current = s.index_of(track.uid) + 1
        other = s.reference_file
        if other is not None:
            items.append((other.title, other.path))
            if s.settings.eq_match and s.settings.eq_reference == other.path and s.reference_track() is None:
                current = len(items) - 1
        if s.reference_loading:
            items.append((f"Reading “{Path(s.reference_loading).stem}”…", s.reference_loading))
            current = len(items) - 1
        items.append(("Choose a file…", self.CHOOSE))
        if (items, current) == self._shown:         # progress updates arrive many times per second
            return
        self._shown = (items, current)
        self.clear()
        for text, data in items:
            self.addItem(text, data)
        self.insertSeparator(len(items) - 1)
        self.setCurrentIndex(current)

    def _on_activated(self, index: int) -> None:
        chosen = self.itemData(index)
        if chosen == self.CHOOSE:
            chosen = self._ask_file()
            self._shown = None              # the list shows "Choose a file…": put the real choice back
            if chosen:
                self.session.use_reference_file(chosen)
        elif chosen is None:
            self.session.reference_loading = ""
            self.session.update_settings(eq_match=False)
        elif chosen != self.session.reference_loading:
            self.session.reference_loading = ""
            self.session.update_settings(eq_match=True, eq_reference=chosen)
        self.refresh()

    def _ask_file(self) -> str:
        other = self.session.reference_file
        folder = str(Path(other.path).parent) if other is not None else self.session.app_settings.last_folder
        path, _ = QFileDialog.getOpenFileName(
            self, "Choose a Reference Track", folder,
            "Audio files (*.wav *.flac *.mp3 *.ogg *.aif *.aiff);;All files (*)")
        return path


class SuggestionBox(QFrame):
    """One suggested fix: its title and choice, and when open, what is wrong and what accepting it does."""

    toggled = Signal(str)       # fix kind
    chosen = Signal()

    def __init__(self, session: Session, engine: PlaybackEngine, uid: int, suggestion: Suggestion,
                 choice: str | None) -> None:
        super().__init__()
        self.setObjectName("Suggestion")
        self.setProperty("choice", choice or "open")
        self.session, self.engine = session, engine
        self.uid, self.suggestion = uid, suggestion
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 4, 6, 4)
        layout.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(6)
        self.title = QToolButton()
        self.title.setObjectName("SuggestionTitle")
        self.title.setText(suggestion.title)
        self.title.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.title.setIconSize(QSize(12, 12))
        self.title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.title.setCursor(Qt.CursorShape.PointingHandCursor)
        self.title.setToolTip(tip("fix_details"))
        self.title.clicked.connect(lambda: self.toggled.emit(suggestion.kind))
        head.addWidget(self.title, 1)
        if choice:
            head.addWidget(Chip("Will be applied", "after") if choice == "accepted" else Chip("Ignored"))
            undo = button("Undo", "ghost", tip_key="fix_undo")
            undo.clicked.connect(lambda: self._choose(None))
            head.addWidget(undo)
        else:
            apply = button("Apply", tip_key="fix_apply")
            apply.clicked.connect(lambda: self._choose("accepted"))
            head.addWidget(apply)
        layout.addLayout(head)

        self.details = QWidget()
        details = QVBoxLayout(self.details)
        details.setContentsMargins(4, 0, 4, 2)
        details.setSpacing(6)
        details.addWidget(label(suggestion.problem, wrap=True, name="NoticeText"))
        details.addWidget(label(suggestion.action, "faint", wrap=True))
        row = QHBoxLayout()
        row.setSpacing(8)
        self.listen = button("Listen", "ghost", "ph.headphones", "fix_listen")
        self.listen.clicked.connect(self._toggle_audition)
        self.listen.setVisible(choice != "ignored")
        row.addWidget(self.listen)
        row.addStretch(1)
        if not choice:
            ignore = button("Ignore", "ghost", tip_key="fix_ignore")
            ignore.clicked.connect(lambda: self._choose("ignored"))
            row.addWidget(ignore)
        details.addLayout(row)
        self.compare = SegmentedControl([("original", "Without fix"), ("mastered", "With fix")], "fix_compare")
        self.compare.changed.connect(engine.set_version)
        details.addWidget(self.compare, 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(self.details)
        self.set_open(False)
        self.sync()

    def set_open(self, opened: bool) -> None:
        self.title.setIcon(theme.icon("ph.caret-down-bold" if opened else "ph.caret-right-bold", "text_muted"))
        self.details.setVisible(opened)

    def _choose(self, choice: str | None) -> None:
        self.engine.stop_audition()
        self.chosen.emit()
        self.session.choose_fix(self.uid, self.suggestion.kind, choice)

    def is_active(self) -> bool:
        a = self.engine.audition
        return a is not None and (a.uid, a.kind) == (self.uid, self.suggestion.kind)

    def _toggle_audition(self) -> None:
        if self.is_active():
            self.engine.stop_audition()
        else:
            self.engine.start_audition(self.suggestion.kind, self.suggestion.listen_at_s)

    def sync(self) -> None:
        active = self.is_active()
        playable = self.engine.ready and self.engine.track is not None and self.engine.track.uid == self.uid
        self.listen.setEnabled(active or playable)
        self.listen.setText("Listen" if not active else "Stop" if self.engine.audition_ready else "Preparing…")
        self.listen.setIcon(theme.icon("ph.stop-fill" if active else "ph.headphones", "text_muted", active="text"))
        self.compare.setVisible(active and self.engine.audition_ready)
        self.compare.set_current(self.engine.version)


class SuggestionsCard(Card):
    """Suggested fixes for the selected track. Nothing is applied unless the user accepts it.

    One suggestion is open at a time: the first undecided one, or the one the user picked.
    """

    NONE_OPEN = ""

    def __init__(self, session: Session, engine: PlaybackEngine, in_advanced: bool = False) -> None:
        super().__init__("Suggestions", "suggestions")
        self.session, self.engine = session, engine
        self._shown: tuple | None = None
        self._open: str | None = None           # fix kind, NONE_OPEN, or None for the first undecided one
        self._open_uid = -1
        self.boxes: list[SuggestionBox] = []
        self.reference = ReferencePicker(session)
        reference_row = QHBoxLayout()
        reference_row.setSpacing(theme.SPACE["sm"])
        reference_row.addWidget(label("Reference", "muted"))
        reference_row.addWidget(self.reference, 1)
        reference_row.addWidget(InfoDot("eq_reference"))
        self.body.addLayout(reference_row)
        self.loudness_row = QWidget()
        loudness_row = QHBoxLayout(self.loudness_row)
        loudness_row.setContentsMargins(0, 0, 0, 0)
        self.reference_loudness = label("", "muted", wrap=True)
        self.aim = button("", "link", tip_key="reference_loudness")
        self.aim.clicked.connect(self._on_aim)
        loudness_row.addWidget(self.reference_loudness, 1)
        loudness_row.addWidget(self.aim)
        self.body.addWidget(self.loudness_row)
        self._in_advanced = in_advanced     # adds a setting, and leaves room for the adjustments below
        self.strength = QSlider(Qt.Orientation.Horizontal)
        self.strength.setRange(0, 100)
        self.strength.setToolTip(tip("eq_strength"))
        self.strength.valueChanged.connect(lambda v: session.update_settings(eq_strength=v / 100.0))
        self.strength_value = label("", "muted")
        self.strength_value.setMinimumWidth(40)
        self.strength_row = QWidget()
        strength_row = QHBoxLayout(self.strength_row)
        strength_row.setContentsMargins(0, 0, 0, 0)
        strength_row.addWidget(label("Match strength", "muted"))
        strength_row.addWidget(self.strength, 1)
        strength_row.addWidget(self.strength_value)
        self.body.addWidget(self.strength_row)
        self.content = QVBoxLayout()
        self.content.setSpacing(6)
        self.body.addLayout(self.content)
        for signal in (session.selectionChanged, session.trackChanged, session.settingsChanged,
                       session.tracksChanged, session.busyChanged):
            signal.connect(self.refresh)
        engine.sourceChanged.connect(self._sync_boxes)
        engine.auditionChanged.connect(self._sync_boxes)
        self.refresh()

    def _on_toggled(self, kind: str) -> None:
        box = next(b for b in self.boxes if b.suggestion.kind == kind)
        self._open = self.NONE_OPEN if not box.details.isHidden() else kind
        self._sync_open()

    def _on_chosen(self) -> None:
        self._open = None           # move on to the next undecided suggestion

    def _sync_open(self) -> None:
        choices = self.session.track(self._open_uid).fix_choices if self.boxes else {}
        opened = self._open
        if opened is None and self._leaves_room():
            opened = self.NONE_OPEN
        elif opened is None:
            opened = next((b.suggestion.kind for b in self.boxes if b.suggestion.kind not in choices), self.NONE_OPEN)
        for box in self.boxes:
            box.set_open(box.suggestion.kind == opened)

    def _aimed(self) -> bool:
        s = self.session.settings
        return not s.auto_target and abs(s.target_lufs - (self.session.reference_target() or 0.0)) < 0.05

    def _on_aim(self) -> None:
        if self._aimed():
            self.session.update_settings(auto_target=True)
        else:
            self.session.update_settings(target_lufs=self.session.reference_target())

    def _sync_reference_loudness(self) -> None:
        """Offer the loudness of the reference as the target, saying so when it costs some punch."""
        level, target, clean = self.session.reference_lufs(), self.session.reference_target(), self.session.clean_target()
        self.loudness_row.setVisible(level is not None and clean is not None)
        if self.loudness_row.isHidden():
            return
        text = f"It plays at {level:.1f} LUFS."
        if target > clean + 0.5:
            text += f" Your songs reach {clean:g} without losing punch."
        self.reference_loudness.setText(text)
        self.aim.setText("Back to automatic" if self._aimed() else f"Aim for {target:g}")

    def _leaves_room(self) -> bool:
        """In Advanced mode, the adjustments appear below once the track is mastered."""
        return self._in_advanced and self.session.can_adjust(self.session.selected())

    def _sync_boxes(self) -> None:
        for box in self.boxes:
            box.sync()

    def refresh(self, *_args) -> None:
        s = self.session
        self.setEnabled(not s.busy)
        self._sync_reference_loudness()
        self.strength_row.setVisible(self._in_advanced and s.settings.eq_match)
        self.strength.blockSignals(True)
        self.strength.setValue(int(round(s.settings.eq_strength * 100)))
        self.strength.blockSignals(False)
        self.strength_value.setText(f"{self.strength.value()}%")
        track = s.selected()
        if track is None or not track.usable:
            suggestions, warnings, choices = [], [], {}
            empty = ("Add your songs to see what could be improved." if track is None else
                     "Analyzing this track…" if track.status == "analyzing" else "This file can’t be mastered.")
        else:
            suggestions, warnings, choices = s.suggestions(track), s.mix_warnings(track), track.fix_choices
            empty = "Nothing to fix in this track."
        # Progress updates arrive many times per second: rebuild only when the content changes.
        shown = (s.selected_uid, tuple(suggestions), tuple(warnings), tuple(sorted(choices.items())), empty, self._leaves_room())
        if shown == self._shown:
            return
        self._shown = shown
        if s.selected_uid != self._open_uid:
            self._open, self._open_uid = None, s.selected_uid
        while self.content.count():
            widget = self.content.takeAt(0).widget()
            widget.hide()              # deleteLater only runs on the next event loop pass
            widget.deleteLater()
        self.boxes = [SuggestionBox(s, self.engine, s.selected_uid, x, choices.get(x.kind)) for x in suggestions]
        for box in self.boxes:
            box.toggled.connect(self._on_toggled)
            box.chosen.connect(self._on_chosen)
            self.content.addWidget(box)
        self._sync_open()
        if not suggestions:
            self.content.addWidget(label(empty, "faint", wrap=True))
        for text in warnings:
            self.content.addWidget(Notice(text, "warn"))


class AdjustCard(Card):
    """Changes made by ear on one mastered track: heard first, then saved over its mastered file."""

    STEP_DB = 0.5
    RENDER_DELAY_MS = 250           # after the last movement of a slider
    ROWS = (("volume_db", "Volume", ADJUST_VOLUME_RANGE), ("bass_db", "Bass", ADJUST_TONE_RANGE),
            ("treble_db", "Treble", ADJUST_TONE_RANGE))

    def __init__(self, session: Session, engine: PlaybackEngine, player_in_view: bool = False) -> None:
        super().__init__("Adjust this track", "adjust")
        self._player_in_view = player_in_view       # it already has a switch between the versions
        self.session, self.engine = session, engine
        self.reset = button("Reset", "link", tip_key="adjust_reset")
        self.reset.clicked.connect(self._on_reset)
        self.header.addWidget(self.reset)
        self.hint = label("", "faint", wrap=True)
        self.body.addWidget(self.hint)
        self.controls = QWidget()
        column = QVBoxLayout(self.controls)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(4)
        grid = QGridLayout()
        grid.setHorizontalSpacing(theme.SPACE["sm"])
        grid.setVerticalSpacing(4)
        self.sliders: dict[str, QSlider] = {}
        self.values: dict[str, QLabel] = {}
        for row, (name, text, (low, high)) in enumerate(self.ROWS):
            slider = QSlider(Qt.Orientation.Horizontal)
            slider.setRange(round(low / self.STEP_DB), round(high / self.STEP_DB))
            slider.setToolTip(tip(f"adjust_{name.removesuffix('_db')}"))
            slider.valueChanged.connect(lambda steps, n=name: self._on_moved(n, steps * self.STEP_DB))
            value = label("", "muted")
            value.setMinimumWidth(56)
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            grid.addWidget(label(text, "muted"), row, 0)
            grid.addWidget(slider, row, 1)
            grid.addWidget(value, row, 2)
            self.sliders[name], self.values[name] = slider, value
        column.addLayout(grid)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.listen = button("Listen", "ghost", "ph.headphones", "adjust_listen")
        self.listen.clicked.connect(self._toggle_audition)
        self.compare = SegmentedControl([("original", "Current"), ("mastered", "Adjusted")], "adjust_compare")
        self.compare.changed.connect(engine.set_version)
        self.apply = button("Apply", tip_key="adjust_apply")
        self.apply.clicked.connect(session.apply_adjustments)
        actions.addWidget(self.listen)
        actions.addStretch(1)
        actions.addWidget(self.apply)
        column.addLayout(actions)
        column.addWidget(self.compare, 0, Qt.AlignmentFlag.AlignHCenter)
        self.body.addWidget(self.controls)
        self._render = QTimer(self)
        self._render.setSingleShot(True)
        self._render.setInterval(self.RENDER_DELAY_MS)
        self._render.timeout.connect(engine.render_adjustment)
        for signal in (session.selectionChanged, session.trackChanged, session.tracksChanged, session.busyChanged,
                       session.adjustmentChanged):
            signal.connect(self.refresh)
        engine.sourceChanged.connect(self._sync_audition)
        engine.auditionChanged.connect(self._sync_audition)
        self.refresh()

    def _on_moved(self, name: str, value: float) -> None:
        self.session.set_adjustment(self.session.selected_uid, **{name: value})
        if self.engine.adjusting:
            self.engine.preview_adjustment(self.session.selected().adjustment)
            self._render.start()

    def _on_reset(self) -> None:
        for slider in self.sliders.values():
            slider.setValue(0)

    def _toggle_audition(self) -> None:
        track = self.session.selected()
        if self.engine.adjusting:
            self.engine.stop_audition()
        elif track is not None and self.session.can_adjust(track):
            self.engine.start_adjustment(track.recipe, track.adjustment)

    def refresh(self, *_args) -> None:
        s = self.session
        track = s.selected()
        adjustable = s.can_adjust(track)
        self.controls.setVisible(adjustable)
        self.hint.setVisible(not adjustable)
        self.hint.setText("Once your album is mastered, you can fine-tune the songs that stand out here.")
        self.setEnabled(not s.busy)
        adjustment = track.adjustment if track is not None else TrackAdjustment()
        self.reset.setVisible(adjustable and adjustment != TrackAdjustment())
        for name, slider in self.sliders.items():
            value = getattr(adjustment, name)
            slider.blockSignals(True)
            slider.setValue(round(value / self.STEP_DB))
            slider.blockSignals(False)
            self.values[name].setText(f"{value:+.1f} dB" if value else "0 dB")
        unsaved = len(s.unsaved_adjustments())
        self.apply.setEnabled(unsaved > 0)
        self.apply.setText(f"Apply to {unsaved} tracks" if unsaved > 1 else "Apply")
        self._sync_audition()

    def _sync_audition(self) -> None:
        active = self.engine.adjusting
        track = self.session.selected()
        playable = self.engine.has_mastered() and self.engine.track is track
        self.listen.setEnabled(active or playable)
        self.listen.setText("Listen" if not active else "Stop" if self.engine.audition_ready else "Preparing…")
        self.listen.setIcon(theme.icon("ph.stop-fill" if active else "ph.headphones", "text_muted", active="text"))
        self.compare.setVisible(active and self.engine.audition_ready and not self._player_in_view)
        self.compare.set_current(self.engine.version)


class SummaryCard(Card):
    """'What changed' for the selected track, in plain language."""

    def __init__(self, session: Session) -> None:
        super().__init__("What changed")
        self.session = session
        self.headline = label("", "heading", wrap=True)
        self.content = QVBoxLayout()
        self.content.setSpacing(8)
        self.body.addWidget(self.headline)
        self.body.addLayout(self.content)
        session.selectionChanged.connect(lambda _uid: self.refresh())
        session.trackChanged.connect(self._on_track_changed)
        session.settingsChanged.connect(self.refresh)
        self.refresh()

    def _on_track_changed(self, uid: int) -> None:
        if uid == self.session.selected_uid:
            self.refresh()

    def _clear(self) -> None:
        while self.content.count():
            item = self.content.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()          # deleteLater only runs on the next event loop pass
                widget.deleteLater()

    def _bullet(self, text: str) -> None:
        row = QHBoxLayout()
        row.setSpacing(8)
        dot = QLabel()
        dot.setPixmap(theme.icon("ph.check", "accent").pixmap(QSize(14, 14)))
        row.addWidget(dot, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(label(text, wrap=True, name="BulletText"), 1)
        holder = QWidget()
        holder.setLayout(row)
        row.setContentsMargins(0, 0, 0, 0)
        self.content.addWidget(holder)

    def refresh(self) -> None:
        self._clear()
        track = self.session.selected()
        if track is None:
            self.headline.setText("Select a track to see what mastering changes.")
            return
        if track.status == "analyzing":
            self.headline.setText("Analyzing this track…")
            return
        if track.status == "failed":
            self.headline.setText("This file can’t be mastered.")
            self.content.addWidget(Notice(track.error, "bad"))
            return
        result = track.result
        if track.status == "processing":
            self.headline.setText(track.stage or "Processing…")
            return
        if result is not None and result.description is not None:
            d = result.description
            self.headline.setText(d.headline)
            for line in d.details:
                self._bullet(line)
            for line in d.warnings:
                self.content.addWidget(Notice(line, "warn"))
            if result.dry_run:
                self.content.addWidget(Notice("This is a preview: no file was saved yet.", "info"))
            return
        a = track.analysis
        target = self.session.track_target(track)
        lufs = a.measurements.lufs
        if math.isfinite(lufs):
            gap = target - lufs
            if abs(gap) < 0.5:
                self.headline.setText("Already at the right volume.")
            else:
                self.headline.setText("Mastering will raise its volume." if gap > 0 else "Mastering will lower its volume.")
            self._bullet(f"It currently plays at {lufs:.1f} LUFS. {loudness_phrase(lufs, target)} ({target:g} LUFS).")
        else:
            self.headline.setText("This track is silent or too short to measure.")
        if a.measurements.true_peak_db > 0:
            self._bullet(f"Its peaks reach {a.measurements.true_peak_db:+.1f} dBTP, above the digital maximum. "
                         "The limiter will bring them to a safe level.")
        warning = clipping_warning(a.clipping, a.fmt)
        if warning:
            self.content.addWidget(Notice(warning, "warn"))


class LoudnessCard(Card):
    """Big loudness readout, a plain-language verdict, and the meter."""

    def __init__(self, session: Session) -> None:
        super().__init__("Loudness", "loudness_meter")
        self.session = session
        self.value = label("—", "metric")
        self.value.setFont(theme.font("metric", tabular=True))
        self.unit = label("LUFS", "unit")
        self.verdict = label("", "muted", wrap=True)
        self.compare = label("", "faint", wrap=True)
        top = QHBoxLayout()
        top.setSpacing(8)
        top.addWidget(self.value, 0, Qt.AlignmentFlag.AlignBottom)
        top.addWidget(self.unit, 0, Qt.AlignmentFlag.AlignBottom)
        top.addSpacing(8)
        text = QVBoxLayout()
        text.setSpacing(2)
        text.addWidget(self.verdict)
        text.addWidget(self.compare)
        top.addLayout(text, 1)
        self.meter = LoudnessMeter()
        self.meter.setToolTip(tip("loudness_meter"))
        self.body.addLayout(top)
        self.body.addWidget(self.meter)
        session.selectionChanged.connect(lambda _uid: self.refresh())
        session.trackChanged.connect(lambda uid: uid == session.selected_uid and self.refresh())
        session.settingsChanged.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        track = self.session.selected()
        target = self.session.track_target(track) if track else self.session.settings.target_lufs
        before = track.analysis.measurements.lufs if track and track.analysis else None
        after = track.result.after.lufs if track and track.result and track.result.ok else None
        shown = after if after is not None else before
        self.value.setText(fmt_lufs(shown, unit=False))
        self.verdict.setText(loudness_phrase(shown, target) if track else "No track selected")
        if after is not None and track.result.adjustment.volume_db:
            volume = track.result.adjustment.volume_db
            self.verdict.setText(f"{abs(volume):g} dB {'louder' if volume > 0 else 'quieter'} than the target, by your choice")
        if after is not None:
            self.compare.setText(f"Original {fmt_lufs(before)}  →  Mastered {fmt_lufs(after)}")
        elif before is not None:
            self.compare.setText(f"Original, before mastering · target {target:g} LUFS")
        else:
            self.compare.setText("")
        self.meter.set_values(before, after, target)


class TruePeakCard(Card):
    def __init__(self, session: Session) -> None:
        super().__init__("True peak", "true_peak_meter")
        self.session = session
        self.indicator = TruePeakIndicator()
        self.indicator.setToolTip(tip("true_peak"))
        self.body.addWidget(self.indicator)
        session.selectionChanged.connect(lambda _uid: self.refresh())
        session.trackChanged.connect(lambda uid: uid == session.selected_uid and self.refresh())
        session.settingsChanged.connect(self.refresh)
        self.refresh()

    def refresh(self) -> None:
        track = self.session.selected()
        before = track.analysis.measurements.true_peak_db if track and track.analysis else None
        after = track.result.after.true_peak_db if track and track.result and track.result.ok else None
        self.indicator.set_values(before, after, self.session.settings.ceiling_dbtp)


class TrackHeader(QWidget):
    """Title line of the selected track: number, title and format chips."""

    def __init__(self, session: Session) -> None:
        super().__init__()
        self.session = session
        layout = QHBoxLayout(self)
        layout.setContentsMargins(4, 0, 4, 0)
        layout.setSpacing(12)
        self.number = label("", name="TrackNumber")
        self.number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.title = label("", "title")
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.format = Chip("", "neutral")
        self.format.setToolTip(tip("format"))
        self.status = Chip()
        layout.addWidget(self.number)
        layout.addWidget(self.title, 1)
        layout.addWidget(self.format)
        layout.addWidget(self.status)
        session.selectionChanged.connect(lambda _uid: self.refresh())
        session.trackChanged.connect(lambda uid: uid == session.selected_uid and self.refresh())
        self.refresh()

    def refresh(self) -> None:
        track = self.session.selected()
        self.setVisible(track is not None)
        if track is None:
            return
        self.number.setText(str(track.track_number))
        self.title.setText(track.title or track.filename)
        self.title.setToolTip(track.path)
        self.format.setText(track.fmt.summary if track.fmt else "Reading format…")
        kind, text = status_chip(track)
        self.status.set_kind(kind, text)


# ---------------------------------------------------------------------------
# Advanced settings
# ---------------------------------------------------------------------------

BIT_DEPTH_LABELS = {"PCM_16": "16-bit (CD)", "PCM_24": "24-bit", "PCM_32": "32-bit", "FLOAT": "32-bit float"}


class SettingsCard(Card):
    """Every optional setting, compact enough to stay in view beside the rest."""

    savePresetRequested = Signal()
    loadPresetRequested = Signal()

    def __init__(self, session: Session) -> None:
        super().__init__("Settings")
        self.session = session
        self._syncing = False
        reset = button("Reset", "link", tip_key="reset_settings")
        reset.clicked.connect(session.reset_settings)
        self.header.addWidget(reset)

        self.target = self._spin(TARGET_LUFS_RANGE, 0.5, " LUFS", "target_lufs", "target_lufs")
        self.ceiling = self._spin(CEILING_RANGE, 0.1, " dBTP", "ceiling", "ceiling_dbtp")
        levels = QGridLayout()
        levels.setHorizontalSpacing(theme.SPACE["sm"])
        levels.setVerticalSpacing(theme.SPACE["xs"])
        self.auto = QCheckBox("Auto loudness")
        self.auto.setToolTip(tip("auto_target"))
        self.auto.toggled.connect(lambda on: self._set(auto_target=on))
        ceiling_caption = label("Peak ceiling", "muted")
        ceiling_caption.setToolTip(tip("ceiling"))
        for column, (caption, field) in enumerate(((self.auto, self.target), (ceiling_caption, self.ceiling))):
            levels.addWidget(caption, 0, column)
            levels.addWidget(field, 1, column)
            levels.setColumnStretch(column, 1)
        self.body.addLayout(levels)
        self.keep_differences = QCheckBox("Keep level differences between songs")
        self.keep_differences.setToolTip(tip("keep_differences"))
        self.keep_differences.toggled.connect(lambda on: self._set(keep_differences=on))
        self.body.addWidget(self.keep_differences)

        self.spacing = QCheckBox("Even out gaps")
        self.spacing.setToolTip(tip("even_spacing"))
        self.spacing.toggled.connect(lambda on: self._set(even_spacing=on))
        self.gap = self._spin(GAP_RANGE, 0.1, " s", "gap", "gap_s")
        self._row(self.spacing, self.gap)

        # Output
        self.force_depth = QCheckBox("Same bit depth")
        self.force_depth.setToolTip(tip("bit_depth_override"))
        self.force_depth.toggled.connect(self._on_depth)
        self.depth = QComboBox()
        for subtype in OUTPUT_SUBTYPE_CHOICES:
            self.depth.addItem(BIT_DEPTH_LABELS[subtype], subtype)
        self.depth.setToolTip(tip("bit_depth_override"))
        self.depth.currentIndexChanged.connect(self._on_depth)
        self._row(self.force_depth, self.depth)
        self.report = QCheckBox("Save a PDF report with the songs")
        self.report.setToolTip(tip("save_report"))
        self.report.toggled.connect(lambda on: self._syncing or session.set_save_report(on))
        self.beside = QRadioButton("Save in a “mastered” folder")
        self.custom = QRadioButton("Save in a folder I choose")
        for radio in (self.beside, self.custom):
            radio.setToolTip(tip("output_folder"))
        self.beside.toggled.connect(lambda on: on and self._set(output_dir=None))
        self.custom.toggled.connect(self._on_custom_folder)
        self.choose_folder = button("Choose…", "ghost", tip_key="output_folder")
        self.choose_folder.clicked.connect(self._choose_folder)
        self.body.addWidget(self.beside)
        folder_row = QHBoxLayout()
        folder_row.addWidget(self.custom, 1)
        folder_row.addWidget(self.choose_folder)
        self.body.addLayout(folder_row)
        self.folder_label = label("", "faint")
        self.folder_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.body.addWidget(self.folder_label)
        self.body.addWidget(self.report)

        # Album details
        self.album = QLineEdit()
        self.album.setPlaceholderText("Album title")
        self.album.editingFinished.connect(lambda: self._set(album=self.album.text().strip()))
        self.album_artist = QLineEdit()
        self.album_artist.setPlaceholderText("Album artist")
        self.album_artist.editingFinished.connect(lambda: self._set(album_artist=self.album_artist.text().strip()))
        for field in (self.album, self.album_artist):
            field.setToolTip(tip("album_details"))
        self._row(self.album, self.album_artist)

        # Presets
        save = button("Save Preset…", tip_key="save_preset")
        load = button("Load Preset…", tip_key="load_preset")
        save.clicked.connect(self.savePresetRequested)
        load.clicked.connect(self.loadPresetRequested)
        self._row(save, load)

        session.settingsChanged.connect(self.refresh)
        session.busyChanged.connect(lambda busy: self.setEnabled(not busy))
        self.refresh()

    def _spin(self, limits: tuple[float, float], step: float, suffix: str, tip_key: str, setting: str) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(*limits)
        spin.setSingleStep(step)
        spin.setDecimals(1)
        spin.setSuffix(suffix)
        spin.setToolTip(tip(tip_key))
        spin.valueChanged.connect(lambda v: self._set(**{setting: float(v)}))
        return spin

    def _row(self, left: QWidget, right: QWidget) -> None:
        """Two controls sharing the width equally."""
        row = QHBoxLayout()
        row.setSpacing(theme.SPACE["sm"])
        row.addWidget(left, 1)
        row.addWidget(right, 1)
        self.body.addLayout(row)

    def _set(self, **changes) -> None:
        if not self._syncing:
            self.session.update_settings(**changes)

    def _on_depth(self, *_args) -> None:
        self.depth.setEnabled(self.force_depth.isChecked())
        self._set(output_subtype=self.depth.currentData() if self.force_depth.isChecked() else None)

    def _on_custom_folder(self, on: bool) -> None:
        self.choose_folder.setEnabled(on)
        if on and not self._syncing and not self.session.settings.output_dir:
            self._choose_folder()

    def _choose_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Choose Output Folder", self.session.settings.output_dir or "")
        if folder:
            self._set(output_dir=folder)
        elif not self.session.settings.output_dir:
            self.beside.setChecked(True)

    def refresh(self) -> None:
        s = self.session.settings
        self._syncing = True
        self.auto.setChecked(s.auto_target)
        self.target.setValue(s.target_lufs)
        self.target.setEnabled(not s.auto_target)
        self.keep_differences.setChecked(s.keep_differences)
        self.ceiling.setValue(s.ceiling_dbtp)
        self.spacing.setChecked(s.even_spacing)
        self.report.setChecked(self.session.app_settings.save_report)
        self.gap.setValue(s.gap_s)
        self.gap.setEnabled(s.even_spacing)
        self.force_depth.setChecked(s.output_subtype is not None)
        if s.output_subtype:
            self.depth.setCurrentIndex(max(0, self.depth.findData(s.output_subtype)))
        self.depth.setEnabled(s.output_subtype is not None)
        self.custom.setChecked(bool(s.output_dir))
        self.beside.setChecked(not s.output_dir)
        self.choose_folder.setEnabled(bool(s.output_dir))
        self.folder_label.setText(s.output_dir or "")
        self.folder_label.setVisible(bool(s.output_dir))
        self.folder_label.setToolTip(s.output_dir or "")
        if not self.album.hasFocus():
            self.album.setText(s.album)
        if not self.album_artist.hasFocus():
            self.album_artist.setText(s.album_artist)
        self._syncing = False


# ---------------------------------------------------------------------------
# Player
# ---------------------------------------------------------------------------

class PlayerCard(Card):
    """Transport controls with a seamless Original / Mastered switch, in a bar under the plots."""

    def __init__(self, engine: PlaybackEngine, session: Session) -> None:
        super().__init__()
        self.engine = engine
        self.session = session
        self.play = button("", "round", tip_key="play")
        self.play.setIconSize(QSize(18, 18))
        self.play.clicked.connect(engine.toggle)
        self.stop = button("", "icon", "ph.stop-fill", "stop")
        self.stop.clicked.connect(engine.stop)
        self.time = label("0:00 / 0:00", "muted")
        self.time.setFont(theme.font("small", tabular=True))
        self.ab = SegmentedControl([("original", "Original"), ("mastered", "Mastered")], "ab_toggle")
        self.ab.changed.connect(engine.set_version)
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(self.play)
        top.addWidget(self.stop)
        top.addWidget(self.time)
        # A click anywhere on the bar jumps there (see theme.AppStyle), then dragging continues.
        self.position = QSlider(Qt.Orientation.Horizontal)
        self.position.setRange(0, 1000)
        self.position.setToolTip(tip("seek"))
        self.position.sliderPressed.connect(self._seek_from_slider)
        self.position.sliderMoved.connect(lambda _value: self._seek_from_slider())
        self.match = QCheckBox("Compare at equal volume")
        self.match.setChecked(engine.level_match)
        self.match.setToolTip(tip("level_match"))
        self.match.toggled.connect(engine.set_level_match)
        self.match.toggled.connect(lambda _on: self._update_hint())
        speaker = QLabel()
        speaker.setPixmap(theme.icon("ph.speaker-high", "text_faint").pixmap(QSize(16, 16)))
        self.volume = QSlider(Qt.Orientation.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(int(engine.volume * 100))
        self.volume.setFixedWidth(80)
        self.volume.setToolTip(tip("volume"))
        self.volume.valueChanged.connect(lambda v: engine.set_volume(v / 100.0))
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addWidget(self.ab)
        bottom.addStretch(1)
        bottom.addWidget(self.match)
        self.position.setMinimumWidth(120)
        top.addWidget(self.position, 1)
        top.addWidget(speaker)
        top.addWidget(self.volume)
        # Explains why the versions can sound alike once their volume is matched.
        self.hint = label("", "faint", wrap=True)
        self.hint.hide()
        self.body.addLayout(top)
        self.body.addLayout(bottom)
        self.body.addWidget(self.hint)
        engine.stateChanged.connect(self._on_state)
        engine.sourceChanged.connect(self._on_source)
        engine.durationChanged.connect(lambda _d: self.update_position())
        self._on_state(False)
        self._on_source()

    def _on_state(self, playing: bool) -> None:
        self.play.setIcon(theme.icon("ph.pause-fill" if playing else "ph.play-fill", "accent_text"))
        self.update_position()

    def _on_source(self) -> None:
        ready = self.engine.ready
        for w in (self.play, self.stop, self.position):
            w.setEnabled(ready)
        adjusting = self.engine.adjusting and self.engine.audition_ready
        self.ab.set_text("original", "Current" if adjusting else "Original")
        self.ab.set_text("mastered", "Adjusted" if adjusting else "With fix" if self.engine.audition_ready else "Mastered")
        self.match.setEnabled(not adjusting)
        self.ab.set_enabled_key("mastered", self.engine.has_mastered())
        self.ab.set_current(self.engine.version)
        self.ab.setToolTip(tip("ab_toggle" if self.engine.has_mastered() else "ab_unavailable"))
        self._update_hint()
        self.update_position()

    def _update_hint(self) -> None:
        difference = self.engine.matched_difference_db
        key = None
        if self.engine.level_match and difference is not None and not self.engine.audition_ready:
            key = "level_match_identical" if difference < -40 else "level_match_subtle" if difference < -20 else None
        self.hint.setText(TIPS[key][1] if key else "")
        self.hint.setVisible(key is not None)

    def _seek_from_slider(self) -> None:
        duration = self.engine.duration()
        if duration > 0:
            self.engine.seek(self.position.value() / 1000.0 * duration)

    def update_position(self) -> None:
        duration = self.engine.duration()
        position = self.engine.position()
        self.time.setText(f"{format_duration(position)} / {format_duration(duration)}")
        if not self.position.isSliderDown() and duration > 0:
            self.position.setValue(int(min(1.0, position / duration) * 1000))
