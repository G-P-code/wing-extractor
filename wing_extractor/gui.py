"""WING Tracks Extractor: logs. Visa audio loģika ir core.py."""
from __future__ import annotations

import json
import os
import plistlib
import subprocess
import sys
import threading
import time
from pathlib import Path

from PyQt6.QtCore import (QAbstractTableModel, QEvent, QModelIndex, QPointF, QProcess, QRectF, QSettings,
                          QStandardPaths, Qt, QThread, QTimer, QUrl, pyqtSignal)
from PyQt6.QtGui import (QBrush, QColor, QDesktopServices, QIcon, QKeySequence, QPainter, QPainterPath,
                         QPalette, QPen)
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox,
                             QComboBox, QFileDialog, QHBoxLayout, QHeaderView, QInputDialog,
                             QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QProgressBar,
                             QPushButton, QSplitter, QStyle, QStyledItemDelegate,
                             QStyleOptionViewItem, QTableView, QToolButton, QVBoxLayout, QWidget)

from . import core

APP_NAME = "WING Tracks Extractor"
CHECKED, UNCHECKED = Qt.CheckState.Checked, Qt.CheckState.Unchecked


def fmt_duration(seconds: float) -> str:
    s = int(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def n_(n: int, one: str, many: str | None = None) -> str:
    """1 track, 2 tracks"""
    return f"{n} {one if n == 1 else (many or one + 's')}"


def fmt_eta(seconds: float) -> str:
    if seconds < 60:
        return "< 1 min"
    return f"~{round(seconds / 60)} min"


def resource(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base / name


def app_bundle() -> Path | None:
    """`.app`, no kuras programma palaista (tikai uzbūvētajai versijai)."""
    if not getattr(sys, "frozen", False):
        return None
    return next((p for p in Path(sys.executable).resolve().parents if p.suffix == ".app"), None)


def portable_dir() -> Path | None:
    """Ja `.app` atrodas uz ārēja diska (USB zibatmiņa), iestatījumi un preseti
    glabājas mapē blakus tai, lai ceļotu līdzi. Uz iekšējā diska – kā parasti.
    WING_EXTRACTOR_PORTABLE_DIR ļauj šo režīmu izmēģināt bez USB."""
    if override := os.environ.get("WING_EXTRACTOR_PORTABLE_DIR"):
        d = Path(override)
    else:
        bundle = app_bundle()
        if not bundle or bundle.parts[1:2] != ("Volumes",):
            return None
        try:
            out = subprocess.run(["/usr/sbin/diskutil", "info", "-plist", str(bundle.parent)],
                                 capture_output=True, timeout=5).stdout
            if plistlib.loads(out).get("Internal", True):
                return None
        except Exception:
            return None
        d = bundle.parent / f"{APP_NAME} Data"
    try:                                        # piem. tikai lasāms DMG → parastais režīms
        d.mkdir(parents=True, exist_ok=True)
        probe = d / ".write-test"
        probe.touch()
        probe.unlink()
    except OSError:
        return None
    return d


# ─── Modeļi ──────────────────────────────────────────────────────────────────

class RecordingsModel(QAbstractTableModel):
    HEADERS = ["Recording", "Date", "Length", "Ch", "Status"]
    checkedChanged = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.recordings: list[core.Recording] = []
        self.checked: set[str] = set()
        self.status: dict[str, str] = {}

    def set_recordings(self, recs: list[core.Recording]):
        self.beginResetModel()
        names = {r.name for r in recs}
        self.recordings = recs
        self.checked &= names
        self.status = {}
        self.endResetModel()
        self.checkedChanged.emit()

    def checked_recordings(self) -> list[core.Recording]:
        return [r for r in self.recordings if r.name in self.checked]

    def set_status(self, row: int, text: str):
        self.status[self.recordings[row].name] = text
        i = self.index(row, 4)
        self.dataChanged.emit(i, i)

    def clear_status(self):
        self.status = {}
        if self.recordings:
            self.dataChanged.emit(self.index(0, 4), self.index(len(self.recordings) - 1, 4))

    def set_checked(self, names: set[str]):
        self.checked = names & {r.name for r in self.recordings}
        if self.recordings:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.recordings) - 1, 0))
        self.checkedChanged.emit()

    def set_all_checked(self, on: bool):
        self.checked = {r.name for r in self.recordings} if on else set()
        if self.recordings:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self.recordings) - 1, 0))
        self.checkedChanged.emit()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.recordings)

    def columnCount(self, parent=QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]

    def flags(self, index):
        f = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if index.column() == 0:
            f |= Qt.ItemFlag.ItemIsUserCheckable
        return f

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        r, c = self.recordings[index.row()], index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            return [r.name, r.modified.strftime("%Y-%m-%d %H:%M"), fmt_duration(r.duration),
                    str(r.channels), self.status.get(r.name, "")][c]
        if role == Qt.ItemDataRole.CheckStateRole and c == 0:
            return CHECKED if r.name in self.checked else UNCHECKED
        if role == Qt.ItemDataRole.TextAlignmentRole and c in (2, 3):
            return Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        if role == Qt.ItemDataRole.ToolTipRole:
            return (f"{r.path}\n{len(r.files)} files · {r.samplerate} Hz · {r.subtype}")

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        if role == Qt.ItemDataRole.CheckStateRole and index.column() == 0:
            name = self.recordings[index.row()].name
            if Qt.CheckState(value) == CHECKED:
                self.checked.add(name)
            else:
                self.checked.discard(name)
            self.dataChanged.emit(index, index)
            self.checkedChanged.emit()
            return True
        return False


class ChannelsModel(QAbstractTableModel):
    """Rāda `count` kanālus no izkārtojuma, sākot ar `offset` (kartes nobīde)."""
    HEADERS = ["#", "Name", "Console", "Stereo", "File"]
    NR, NAME, SOURCE, STEREO, FILE = range(5)
    layoutEdited = pyqtSignal()

    def __init__(self, layout: core.Layout):
        super().__init__()
        self.layout = layout
        self.offset = 0
        self.count = 32
        self._files: dict[int, str] = {}
        self._replan()

    # izkārtojums un skats
    def set_layout(self, layout: core.Layout):
        self.beginResetModel()
        self.layout = layout
        self._replan()
        self.endResetModel()
        self.layoutEdited.emit()

    def set_view(self, offset: int, count: int):
        if (offset, count) == (self.offset, self.count):
            return
        self.beginResetModel()
        self.offset, self.count = offset, count
        self._replan()
        self.endResetModel()

    def tracks(self, channels: int | None = None) -> list[core.Track]:
        return core.plan_tracks(self.layout, channels or self.count, self.offset)

    def _replan(self):
        core.ensure_size(self.layout, self.offset + self.count)
        self._files = {t.columns[0]: t.filename for t in self.tracks()}

    def _changed(self):
        self._replan()
        self.dataChanged.emit(self.index(0, 0), self.index(self.count - 1, len(self.HEADERS) - 1))
        self.layoutEdited.emit()

    def _ch(self, row) -> core.Channel:
        return self.layout[self.offset + row]

    def _is_right(self, row) -> bool:
        return row > 0 and self._ch(row - 1).stereo

    # rediģēšana no ārpuses
    def paste_names(self, row: int, names: list[str]):
        end = min(row + len(names), self.count)
        for i, n in zip(range(row, end), names):
            self._ch(i).name = n
        lo = max(0, row - 1)          # pāris var sākties rindu augstāk
        core.auto_stereo(self.layout, self.offset + lo, self.offset + min(end + 1, self.count))
        self._changed()

    def clear_names(self, rows: list[int]):
        for r in rows:
            self._ch(r).name = ""
        self._changed()

    def set_all_enabled(self, on: bool):
        for r in range(self.count):
            self._ch(r).enabled = on
        self._changed()

    def all_enabled(self) -> bool:
        return all(self._ch(r).enabled for r in range(self.count) if not self._is_right(r))

    # Qt
    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else self.count

    def columnCount(self, parent=QModelIndex()):
        return len(self.HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            return self.HEADERS[section]

    def flags(self, index):
        row, col = index.row(), index.column()
        f = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        right = self._is_right(row)
        if col == self.NR and not right:
            f |= Qt.ItemFlag.ItemIsUserCheckable
        elif col == self.NAME:
            f |= Qt.ItemFlag.ItemIsEditable
        elif col == self.STEREO and not right and row + 1 < self.count:
            f |= Qt.ItemFlag.ItemIsUserCheckable
        return f

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        row, col = index.row(), index.column()
        ch, n, right = self._ch(row), self.offset + row + 1, self._is_right(row)
        active = self._ch(row - 1).enabled if right else ch.enabled
        if role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.EditRole):
            if col == self.NR:
                return f"{n:02d}"
            if col == self.NAME:
                if role == Qt.ItemDataRole.DisplayRole and not ch.name:
                    return ""
                return ch.name
            if col == self.SOURCE:
                return ch.source
            if col == self.STEREO and right:
                return "↳"
            if col == self.FILE:
                return self._files.get(row, "") if active else "—"
        if role == Qt.ItemDataRole.CheckStateRole:
            if col == self.NR and not right:
                return CHECKED if ch.enabled else UNCHECKED
            if col == self.STEREO and not right and row + 1 < self.count:
                return CHECKED if ch.stereo else UNCHECKED
        if role == Qt.ItemDataRole.ForegroundRole and (not active or col in (self.FILE, self.SOURCE) or right):
            return QApplication.palette().color(QPalette.ColorGroup.Disabled,
                                                QPalette.ColorRole.Text)
        if role == Qt.ItemDataRole.ToolTipRole and col == self.SOURCE and ch.source_info:
            return ch.source_info
        if role == Qt.ItemDataRole.ToolTipRole and col == self.NAME:
            return "Type a name, or paste a whole column with ⌘V"
        if role == Qt.ItemDataRole.TextAlignmentRole and col == self.STEREO:
            return Qt.AlignmentFlag.AlignCenter

    def setData(self, index, value, role=Qt.ItemDataRole.EditRole):
        row, col = index.row(), index.column()
        ch = self._ch(row)
        if role == Qt.ItemDataRole.EditRole and col == self.NAME:
            ch.name = str(value).strip()
        elif role == Qt.ItemDataRole.CheckStateRole and col == self.NR:
            ch.enabled = Qt.CheckState(value) == CHECKED
        elif role == Qt.ItemDataRole.CheckStateRole and col == self.STEREO:
            ch.stereo = Qt.CheckState(value) == CHECKED
            if ch.stereo:
                self._ch(row + 1).stereo = False
        else:
            return False
        self._changed()
        return True


class ChannelsView(QTableView):
    """⌘V iekopē nosaukumu kolonnu, ⌫ notīra iezīmētos nosaukumus."""

    def keyPressEvent(self, e):
        model: ChannelsModel = self.model()
        if e.matches(QKeySequence.StandardKey.Paste) and self.state() != QAbstractItemView.State.EditingState:
            names = core.names_from_clipboard(QApplication.clipboard().text())
            if names:
                row = self.currentIndex().row() if self.currentIndex().isValid() else 0
                model.paste_names(row, names)
            return
        if e.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete) and \
                self.state() != QAbstractItemView.State.EditingState:
            model.clear_names(sorted({i.row() for i in self.selectedIndexes()}))
            return
        super().keyPressEvent(e)


class CheckDelegate(QStyledItemDelegate):
    """Pašzīmēta izvēles rūtiņa šūnā.

    macOS stils zīmē tabulas rūtiņas ārpus šūnas robežām (ritinot paliek svītras),
    un tumšajā režīmā neatzīmētās rūtiņas nav redzamas. Šeit rūtiņa paliek šūnā.
    """
    BOX, GAP = 14, 8

    def _box_rect(self, option, index) -> QRectF:
        r = option.rect
        has_text = bool(index.data(Qt.ItemDataRole.DisplayRole))
        x = r.left() + 6 if has_text else r.center().x() - self.BOX / 2
        return QRectF(x, r.center().y() - self.BOX / 2 + 0.5, self.BOX, self.BOX)

    def paint(self, painter, option, index):
        state = index.data(Qt.ItemDataRole.CheckStateRole)
        checkable = bool(index.flags() & Qt.ItemFlag.ItemIsUserCheckable)
        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        opt.features &= ~QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator
        style = opt.widget.style() if opt.widget else QApplication.style()

        if state is None or not checkable:
            align = index.data(Qt.ItemDataRole.TextAlignmentRole)
            centered = align is not None and \
                Qt.AlignmentFlag(align) & Qt.AlignmentFlag.AlignHCenter
            if opt.text and not centered:
                # Teksts tajā pašā vietā kā rindās ar rūtiņu, nevis zem rūtiņas.
                text, opt.text = opt.text, ""
                style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
                opt.text = text
                opt.rect = option.rect.adjusted(6 + self.BOX + self.GAP - 4, 0, 0, 0)
                opt.backgroundBrush = QBrush()
                opt.state &= ~QStyle.StateFlag.State_Selected
                sel = option.state & QStyle.StateFlag.State_Selected
                if sel:
                    opt.palette.setColor(QPalette.ColorRole.Text,
                                         option.palette.color(QPalette.ColorRole.HighlightedText))
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
            return
        text, opt.text = opt.text, ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)
        box = self._box_rect(option, index)
        if text:
            opt.text = text
            opt.rect = option.rect.adjusted(int(box.right() - option.rect.left()) + self.GAP - 4, 0, 0, 0)
            opt.backgroundBrush = QBrush()
            opt.state &= ~QStyle.StateFlag.State_Selected
            sel = option.state & QStyle.StateFlag.State_Selected
            role = QPalette.ColorRole.HighlightedText if sel else QPalette.ColorRole.Text
            opt.palette.setColor(QPalette.ColorRole.Text, option.palette.color(role))
            style.drawControl(QStyle.ControlElement.CE_ItemViewItem, opt, painter, opt.widget)

        pal = option.palette
        painter.save()
        painter.setClipRect(option.rect)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if Qt.CheckState(state) == CHECKED:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(pal.color(QPalette.ColorRole.Accent))
            painter.drawRoundedRect(box, 3.5, 3.5)
            path = QPainterPath(QPointF(box.left() + 3.3, box.center().y() + 0.2))
            path.lineTo(box.left() + 6, box.bottom() - 3.6)
            path.lineTo(box.right() - 3.2, box.top() + 3.8)
            painter.setPen(QPen(QColor("white"), 1.8, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(path)
        else:
            c = QColor(pal.color(QPalette.ColorRole.Text))
            c.setAlphaF(0.45)
            painter.setPen(QPen(c, 1.2))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(box.adjusted(0.6, 0.6, -0.6, -0.6), 3.5, 3.5)
        painter.restore()

    def editorEvent(self, event, model, option, index):
        if not index.flags() & Qt.ItemFlag.ItemIsUserCheckable:
            return False
        t = event.type()
        if t == QEvent.Type.MouseButtonDblClick:
            return True                      # neļauj dubultklikšķim pārslēgt divreiz
        toggle = (t == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton
                  and option.rect.contains(event.position().toPoint())) or \
                 (t == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Select))
        if not toggle:
            return False
        on = index.data(Qt.ItemDataRole.CheckStateRole) == CHECKED
        return model.setData(index, UNCHECKED if on else CHECKED, Qt.ItemDataRole.CheckStateRole)


# ─── Fona darbi ──────────────────────────────────────────────────────────────

class ScanThread(QThread):
    done = pyqtSignal(object, object, object, object)   # root, recordings, errors, suggestion

    def __init__(self, root: Path, out_root: Path | None):
        super().__init__()
        self.root = root
        self.out_root = out_root

    def run(self):
        suggestion = (None, [])
        try:
            recs, errs = core.scan(self.root)
            if self.out_root and recs:
                suggestion = core.suggest_offset(recs, self.out_root)
        except Exception as e:
            recs, errs = [], [(str(self.root), str(e))]
        self.done.emit(self.root, recs, errs, suggestion)


class ExtractThread(QThread):
    recStarted = pyqtSignal(int)
    progress = pyqtSignal(int)                       # kopā apstrādātie kadri
    recFinished = pyqtSignal(int, object)            # row, list[TrackResult]
    recFailed = pyqtSignal(int, str)
    finishedAll = pyqtSignal(bool)                   # cancelled

    def __init__(self, jobs, out_root: Path, drop_silent: bool, offset: int):
        super().__init__()
        self.jobs = jobs                             # [(row, Recording, [Track])]
        self.out_root = out_root
        self.offset = offset
        self.drop_silent = drop_silent
        self.cancel = threading.Event()

    def run(self):
        base = 0
        for row, rec, tracks in self.jobs:
            if self.cancel.is_set():
                break
            self.recStarted.emit(row)
            try:
                res = core.extract(rec, tracks, self.out_root, offset=self.offset, cancel=self.cancel,
                                   drop_silent=self.drop_silent,
                                   on_progress=lambda n, b=base: self.progress.emit(b + n))
                self.recFinished.emit(row, res)
            except core.Cancelled:
                break
            except Exception as e:
                self.recFailed.emit(row, str(e))
            base += rec.frames
        self.finishedAll.emit(self.cancel.is_set())


# ─── Logs ────────────────────────────────────────────────────────────────────

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.portable = portable_dir()
        self.setWindowTitle(f"{APP_NAME} — portable" if self.portable else APP_NAME)
        self.setAcceptDrops(True)
        if self.portable:
            self.settings = QSettings(str(self.portable / "settings.ini"), QSettings.Format.IniFormat)
            self.presets_dir = self.portable / "presets"
        else:
            self.settings = QSettings("WINGExtractor", "WINGExtractor2")
            self.presets_dir = Path(QStandardPaths.writableLocation(
                QStandardPaths.StandardLocation.AppDataLocation)) / "presets"
        self.scan_thread: ScanThread | None = None
        self.extract_thread: ExtractThread | None = None
        self.known_volumes: list[tuple[Path, int]] = []   # (X_LIVE ceļš, ierīce)
        self.names_source = ""                             # importētais .txt/.snap
        self.scan_new_source = False
        self.last_out_dir: Path | None = None

        layout = core.new_layout()
        saved = self.settings.value("layout", "")
        if saved:
            try:
                layout = core.layout_from_dict(json.loads(saved))
            except Exception:
                pass

        self.recModel = RecordingsModel()
        self.chModel = ChannelsModel(layout)
        self._build_ui()
        self._restore()

        self.recModel.checkedChanged.connect(self._on_checked_changed)
        self.chModel.layoutEdited.connect(self._update_extract_button)
        self.chModel.layoutEdited.connect(self._update_source_column)
        self._update_source_column()

        self.volumeTimer = QTimer(self, interval=2000, timeout=self._poll_volumes)
        self.volumeTimer.start()
        self._poll_volumes()
        if self.sourceCombo.currentData():
            self.rescan()

    # ── UI ───────────────────────────────────────────────────────────────────

    def _build_ui(self):
        root = QWidget()
        v = QVBoxLayout(root)
        v.setContentsMargins(14, 12, 14, 12)
        v.setSpacing(10)

        # avots
        top = QHBoxLayout()
        top.addWidget(QLabel("Source:"))
        self.sourceCombo = QComboBox(minimumWidth=260)
        self.sourceCombo.activated.connect(lambda _: self.rescan(new_source=True))
        self.sourceCombo.currentIndexChanged.connect(lambda _: self._update_eject())
        top.addWidget(self.sourceCombo, 1)
        btn = QPushButton("…", toolTip="Choose folder", maximumWidth=40)
        btn.clicked.connect(self.choose_source)
        top.addWidget(btn)
        self.rescanBtn = QPushButton("↻", toolTip="Rescan", maximumWidth=40)
        self.rescanBtn.clicked.connect(self.rescan)
        top.addWidget(self.rescanBtn)
        self.ejectBtn = QPushButton("⏏", toolTip="Eject card", maximumWidth=40, enabled=False)
        self.ejectBtn.clicked.connect(self.eject)
        top.addWidget(self.ejectBtn)
        self.cardLabel = QLabel()
        top.addSpacing(8)
        top.addWidget(self.cardLabel)
        v.addLayout(top)

        # ieraksti | kanāli
        split = self.splitter = QSplitter()
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        hdr = QHBoxLayout()
        hdr.addWidget(self._section_label("RECORDINGS"))
        hdr.addSpacing(10)
        self.allRecsBox = QCheckBox("All")
        self.allRecsBox.clicked.connect(lambda on: self.recModel.set_all_checked(on))
        hdr.addWidget(self.allRecsBox)
        hdr.addStretch()
        lv.addLayout(hdr)
        self.recView = QTableView()
        self.recView.setModel(self.recModel)
        self._style_table(self.recView)
        rh = self.recView.horizontalHeader()
        rh.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        rh.setStretchLastSection(True)
        self.recView.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.recView.clicked.connect(self._toggle_rec_on_click)
        self.checkDelegate = CheckDelegate(self)
        self.recView.setItemDelegateForColumn(0, self.checkDelegate)
        self.recPlaceholder = QLabel("Insert the WING SD card\nor drop an X_LIVE folder here",
                                     alignment=Qt.AlignmentFlag.AlignCenter)
        self.recPlaceholder.setEnabled(False)
        lv.addWidget(self.recView)
        lv.addWidget(self.recPlaceholder)
        split.addWidget(left)

        right = QWidget()
        rv = QVBoxLayout(right)
        rv.setContentsMargins(0, 0, 0, 0)
        hdr = QHBoxLayout()
        hdr.addWidget(self._section_label("CHANNELS"))
        hdr.addSpacing(8)
        self.cardGroup = QButtonGroup(self)
        self.card1Btn = QPushButton(checkable=True, checked=True)
        self.card2Btn = QPushButton(checkable=True)
        for i, b in enumerate((self.card1Btn, self.card2Btn)):
            b.setToolTip("Which channel numbers (and names) the recording's tracks map to")
            self.cardGroup.addButton(b, i)
            hdr.addWidget(b)
        self._style_card_buttons()
        self.cardGroup.idClicked.connect(lambda _: self._update_channel_view())
        hdr.addStretch()
        hdr.addWidget(QLabel("Names:"))
        self.presetCombo = QComboBox(minimumWidth=140, maximumWidth=300)
        self.presetCombo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.presetCombo.activated.connect(self._load_selected_preset)
        hdr.addWidget(self.presetCombo)
        self.presetMenuBtn = QToolButton(text="⋯", popupMode=QToolButton.ToolButtonPopupMode.InstantPopup)
        self.presetMenu = QMenu(self)
        self.presetMenu.aboutToShow.connect(self._fill_preset_menu)
        self.presetMenuBtn.setMenu(self.presetMenu)
        hdr.addWidget(self.presetMenuBtn)
        rv.addLayout(hdr)
        self.chView = ChannelsView()
        self.chView.setModel(self.chModel)
        self._style_table(self.chView)
        self.chView.setEditTriggers(QAbstractItemView.EditTrigger.DoubleClicked |
                                    QAbstractItemView.EditTrigger.EditKeyPressed |
                                    QAbstractItemView.EditTrigger.AnyKeyPressed)
        self.chView.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        h = self.chView.horizontalHeader()
        h.setSectionResizeMode(ChannelsModel.NAME, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(ChannelsModel.FILE, QHeaderView.ResizeMode.Stretch)
        self.chView.setColumnWidth(ChannelsModel.NR, 64)
        self.chView.setColumnWidth(ChannelsModel.STEREO, 60)
        self.chView.setColumnWidth(ChannelsModel.SOURCE, 80)
        h.sectionClicked.connect(self._channel_header_clicked)
        for c in (ChannelsModel.NR, ChannelsModel.STEREO):
            self.chView.setItemDelegateForColumn(c, self.checkDelegate)
        rv.addWidget(self.chView)
        hint = QLabel("Double-click to rename · ⌘V pastes a column · X.L + X.R → stereo")
        hint.setEnabled(False)
        hint.setWordWrap(True)
        rv.addWidget(hint)
        split.addWidget(right)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        split.setSizes([420, 560])
        v.addWidget(split, 1)

        # mērķis
        out = QHBoxLayout()
        out.addWidget(QLabel("Destination:"))
        self.outEdit = QLineEdit(placeholderText="Folder for the extracted tracks")
        self.outEdit.textChanged.connect(self._update_extract_button)
        out.addWidget(self.outEdit, 1)
        btn = QPushButton("…", maximumWidth=40)
        btn.clicked.connect(self.choose_output)
        out.addWidget(btn)
        self.dropSilentBox = QCheckBox("Skip silent tracks")
        self.dropSilentBox.setToolTip(
            f"Tracks with only silence or input noise are not saved\n"
            f"(average level below {core.SILENCE_RMS_DB:.0f} dBFS and peak below "
            f"{core.SILENCE_PEAK_DB:.0f} dBFS)")
        out.addWidget(self.dropSilentBox)
        v.addLayout(out)

        # progress
        bottom = QHBoxLayout()
        col = QVBoxLayout()
        col.setSpacing(2)
        self.progress = QProgressBar(textVisible=False, maximumHeight=8)
        self.statusLabel = QLabel()
        col.addWidget(self.progress)
        col.addWidget(self.statusLabel)
        bottom.addLayout(col, 1)
        self.openBtn = QPushButton("Show in Finder", visible=False)
        self.openBtn.clicked.connect(self._open_output)
        self.cancelBtn = QPushButton("Cancel", visible=False)
        self.cancelBtn.clicked.connect(self.cancel_extract)
        self.extractBtn = QPushButton("Extract", default=True, minimumWidth=150)
        self.extractBtn.clicked.connect(self.start_extract)
        for b in (self.openBtn, self.cancelBtn, self.extractBtn):
            bottom.addWidget(b)
        v.addLayout(bottom)

        self.setCentralWidget(root)
        icon = resource("live_rec_icon.png")
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))
        self.resize(980, 620)

    def _style_card_buttons(self):
        """macOS izvēlēto pārslēdzamo pogu iekrāso tikai aktīvā logā; neaktīvā
        logā vai atslēgtai pogai abas izskatās vienādi. Tāpēc savs stils, kurā
        izvēlētā poga vienmēr ir iekrāsota."""
        pal = QApplication.palette()
        accent = pal.color(QPalette.ColorRole.Accent)
        text = pal.color(QPalette.ColorRole.Text)
        line = QColor(text)
        line.setAlphaF(0.25)
        bg = QColor(text)
        bg.setAlphaF(0.08)
        rgba = lambda c: f"rgba({c.red()},{c.green()},{c.blue()},{c.alphaF():.2f})"
        css = f"""
            QPushButton {{ padding: 3px 12px; border-radius: 5px;
                          border: 1px solid {rgba(line)}; background: {rgba(bg)};
                          color: {text.name()}; }}
            QPushButton:checked {{ background: {accent.name()}; border-color: {accent.name()};
                                  color: white; font-weight: bold; }}
            QPushButton:disabled {{ color: {rgba(line)}; }}
            QPushButton:checked:disabled {{ color: rgba(255,255,255,0.7); }}
        """
        for b in (self.card1Btn, self.card2Btn):
            b.setStyleSheet(css)

    def changeEvent(self, e):
        if e.type() == QEvent.Type.ApplicationPaletteChange and hasattr(self, "card1Btn"):
            self._style_card_buttons()          # gaišais/tumšais režīms
        super().changeEvent(e)

    @staticmethod
    def _section_label(text):
        lbl = QLabel(text)
        f = lbl.font()
        f.setBold(True)
        f.setPointSizeF(f.pointSizeF() * 0.85)
        lbl.setFont(f)
        lbl.setEnabled(False)
        return lbl

    @staticmethod
    def _style_table(view: QTableView):
        view.verticalHeader().hide()
        view.verticalHeader().setDefaultSectionSize(24)
        view.setAlternatingRowColors(True)
        view.setShowGrid(False)
        view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        view.setWordWrap(False)
        view.horizontalHeader().setHighlightSections(False)
        view.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft)

    # ── iestatījumi ──────────────────────────────────────────────────────────

    def _restore(self):
        s = self.settings
        out = s.value("output", "")
        # USB versija ceļo starp datoriem: cita datora mērķa mapi neatjaunojam
        if out and (not self.portable or Path(out).is_dir()):
            self.outEdit.setText(out)
        self.dropSilentBox.setChecked(s.value("drop_silent", False, type=bool))
        (self.card2Btn if s.value("card", 0, type=int) == 1 else self.card1Btn).setChecked(True)
        src = s.value("source", "")
        if src and Path(src).is_dir():
            self._add_source(Path(src))
        if geo := s.value("geometry"):
            self.restoreGeometry(geo)
        if st := s.value("splitter"):
            self.splitter.restoreState(st)
        self.names_source = s.value("names_source", "")
        preset = s.value("preset", "")
        self._refresh_presets(preset, imported=not preset)
        self._update_channel_view()
        self._update_placeholder()

    def _save(self):
        s = self.settings
        s.setValue("output", self.outEdit.text())
        s.setValue("drop_silent", self.dropSilentBox.isChecked())
        s.setValue("card", self.cardGroup.checkedId())
        s.setValue("source", str(self.sourceCombo.currentData() or ""))
        s.setValue("geometry", self.saveGeometry())
        s.setValue("splitter", self.splitter.saveState())
        s.setValue("layout", json.dumps(core.layout_to_dict(self.chModel.layout)))
        s.setValue("preset", self._current_preset())
        s.setValue("names_source", self.names_source)

    # ── avots un skenēšana ───────────────────────────────────────────────────

    def _add_source(self, path: Path, select=True):
        path = Path(path)
        i = self.sourceCombo.findData(path)
        if i < 0:
            label = f"{path.parent.name} › {path.name}" if path.parent.name else str(path)
            self.sourceCombo.addItem(label, path)
            self.sourceCombo.setItemData(self.sourceCombo.count() - 1, str(path),
                                         Qt.ItemDataRole.ToolTipRole)
            i = self.sourceCombo.count() - 1
        if select:
            self.sourceCombo.setCurrentIndex(i)

    def _poll_volumes(self):
        """Seko kartēm /Volumes. Abas kartes parasti sauc "NO NAME", tāpēc kartes
        nomaiņu atpazīst arī pēc ierīces numura, ne tikai pēc ceļa."""
        if self._running() or self.scan_thread:
            return                                  # apstrādās nākamajā reizē
        volumes = []
        for r in core.find_xlive_roots():
            try:
                volumes.append((r, r.stat().st_dev))
            except OSError:
                pass
        if volumes == self.known_volumes:
            return
        old, now = dict(self.known_volumes), dict(volumes)
        self.known_volumes = volumes
        current = self.sourceCombo.currentData()
        gone = [p for p in old if p not in now]
        added = [p for p in now if old.get(p) != now[p]]     # jauna vai nomainīta karte
        for p in gone:
            i = self.sourceCombo.findData(p)
            if i >= 0:
                self.sourceCombo.removeItem(i)
        if added:
            self._add_source(added[0])
            self.rescan(new_source=True)
        elif current in gone:
            self.recModel.set_recordings([])
            self._update_placeholder()
            self.openBtn.hide()
            self.statusLabel.setText("Card removed · insert the next card")
        self.cardLabel.setText("● SD card" if volumes else "")
        self.cardLabel.setStyleSheet("color: #2e9e5b;" if volumes else "")
        self._update_eject()

    @staticmethod
    def _volume_of(path) -> Path | None:
        try:
            parts = Path(path).relative_to("/Volumes").parts
        except (TypeError, ValueError):
            return None
        return Path("/Volumes", parts[0]) if parts else None

    def _update_eject(self):
        self.ejectBtn.setEnabled(not self._running() and
                                 self._volume_of(self.sourceCombo.currentData()) is not None)

    def eject(self):
        vol = self._volume_of(self.sourceCombo.currentData())
        if not vol or self._running():
            return
        self.ejectBtn.setEnabled(False)
        self.statusLabel.setText(f"Ejecting {vol.name}…")
        proc = QProcess(self)
        proc.finished.connect(lambda code, _status: self._ejected(vol, code, proc))
        proc.start("/usr/sbin/diskutil", ["eject", str(vol)])

    def _ejected(self, vol: Path, code: int, proc: QProcess):
        if code != 0:
            err = (bytes(proc.readAllStandardError()) or bytes(proc.readAllStandardOutput())).decode().strip()
            self.statusLabel.setText(f"Could not eject {vol.name}")
            self.statusLabel.setToolTip(err)
            self._update_eject()
        else:
            self._poll_volumes()
        proc.deleteLater()

    def choose_source(self):
        start = str(self.sourceCombo.currentData() or Path.home())
        d = QFileDialog.getExistingDirectory(self, "X_LIVE folder or a recording folder", start)
        if d:
            self.set_source(Path(d))

    def set_source(self, path: Path):
        if (path / "X_LIVE").is_dir():
            path = path / "X_LIVE"
        self._add_source(path)
        self.rescan(new_source=True)

    def rescan(self, new_source: bool = False):
        root = self.sourceCombo.currentData()
        if not root or self.scan_thread or self._running():
            return
        self.scan_new_source = new_source
        self.statusLabel.setText("Scanning…")
        self.progress.setRange(0, 0)
        self.rescanBtn.setEnabled(False)
        out = self.outEdit.text().strip()
        self.scan_thread = ScanThread(Path(root), Path(out).expanduser() if out else None)
        self.scan_thread.done.connect(self._scan_done)
        self.scan_thread.start()

    def _scan_done(self, root, recs, errors, suggestion):
        self.scan_thread.wait()
        self.scan_thread = None
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.rescanBtn.setEnabled(True)
        if root != self.sourceCombo.currentData():
            self.rescan(new_source=True)
            return
        self.recModel.set_recordings(recs)
        msg = n_(len(recs), "recording") if recs else "No recordings"

        # Diapazons: ja mērķī jau ir šo ierakstu otra puse (cita karte), izvēlas
        # trūkstošo; ja tā pati karte jau izvilkta, paliek tās diapazons.
        # Jaunam avotam bez norādēm sāk ar 1–32.
        offset, other_half = suggestion
        if offset is not None:
            (self.card2Btn if offset else self.card1Btn).setChecked(True)
        elif self.scan_new_source:
            self.card1Btn.setChecked(True)
        if other_half:
            self.recModel.set_checked({r.name for r in other_half})
            rng = f"{offset + 1}–{offset + core.CARD_OFFSET}"
            who = other_half[0].name if len(other_half) == 1 else n_(len(other_half), "recording")
            msg += f" · {who} still needs {rng} → selected"
        self._update_channel_view()
        if errors:
            msg += f" · {len(errors)} unreadable"
            self.statusLabel.setToolTip("\n".join(f"{n}: {e}" for n, e in errors))
        else:
            self.statusLabel.setToolTip("")
        self.statusLabel.setText(msg)
        self.openBtn.hide()
        self._update_placeholder()

    def _update_placeholder(self):
        empty = not self.recModel.recordings
        self.recView.setVisible(not empty)
        self.recPlaceholder.setVisible(empty)

    def _toggle_rec_on_click(self, index):
        if index.column() != 0:      # klikšķis jebkur rindā pārslēdz atzīmi
            i = self.recModel.index(index.row(), 0)
            on = i.data(Qt.ItemDataRole.CheckStateRole) == CHECKED
            self.recModel.setData(i, UNCHECKED if on else CHECKED, Qt.ItemDataRole.CheckStateRole)

    def _on_checked_changed(self):
        n, total = len(self.recModel.checked), len(self.recModel.recordings)
        self.allRecsBox.setCheckState(CHECKED if total and n == total else
                                      UNCHECKED if n == 0 else Qt.CheckState.PartiallyChecked)
        self._update_channel_view()

    # ── kanāli ───────────────────────────────────────────────────────────────

    def _channel_count(self) -> int:
        recs = self.recModel.checked_recordings() or self.recModel.recordings
        return max((r.channels for r in recs), default=32)

    def _update_channel_view(self):
        count = self._channel_count()      # vienā mapē nekad nav vairāk par 32
        self.card1Btn.setText(f"1–{count}")
        self.card2Btn.setText(f"{core.CARD_OFFSET + 1}–{core.CARD_OFFSET + count}")
        offset = core.CARD_OFFSET if self.card2Btn.isChecked() else 0
        self.chModel.set_view(offset, count)
        self._update_extract_button()

    def _update_source_column(self):
        """Kolonna "Console" ir redzama tikai pēc .snap importa (vai šāda preseta)."""
        has = any(c.source for c in self.chModel.layout)
        self.chView.setColumnHidden(ChannelsModel.SOURCE, not has)

    def _channel_header_clicked(self, section):
        if section == ChannelsModel.NR:
            self.chModel.set_all_enabled(not self.chModel.all_enabled())

    # ── preseti ──────────────────────────────────────────────────────────────

    # Sarakstā "Names": "—", importētais fails (ja tāds ir) un saglabātie preseti.
    # Importētais fails tiek rādīts, lai būtu redzams, no kurienes nāk nosaukumi.

    def _refresh_presets(self, select: str = "", imported: bool = False):
        c = self.presetCombo
        c.clear()
        c.addItem("—", None)
        if self.names_source:
            c.addItem(f"⤓ {Path(self.names_source).name}", ("import", self.names_source))
            c.setItemData(1, self.names_source, Qt.ItemDataRole.ToolTipRole)
        if self.presets_dir.is_dir():
            for p in sorted(self.presets_dir.glob("*.json"), key=lambda p: p.stem.lower()):
                c.addItem(p.stem, ("preset", p.stem))
        if imported and self.names_source:
            c.setCurrentIndex(1)
        else:
            i = next((k for k in range(c.count()) if c.itemData(k) == ("preset", select)), 0)
            c.setCurrentIndex(i if select else 0)
        c.setToolTip(self.names_source if imported else "")

    def _current_preset(self) -> str:
        data = self.presetCombo.currentData()
        return data[1] if data and data[0] == "preset" else ""

    def _set_names_source(self, path: str = ""):
        """Atceras importēto failu (vai to aizmirst) un atjauno sarakstu."""
        self.names_source = path
        self._refresh_presets(imported=bool(path))

    def _load_selected_preset(self):
        name = self._current_preset()
        if name:
            self._load_preset_file(self.presets_dir / f"{name}.json")
            if self.names_source:
                self.names_source = ""
                self._refresh_presets(name)

    def _load_preset_file(self, path: Path):
        try:
            self.chModel.set_layout(core.layout_from_dict(json.loads(path.read_text("utf-8"))))
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Could not read preset:\n{e}")

    def _fill_preset_menu(self):
        m = self.presetMenu
        m.clear()
        cur = self._current_preset()
        m.addAction("Save as New…", self._save_preset_as)
        if cur:
            m.addAction(f"Update “{cur}”", lambda: self._write_preset(cur))
            m.addAction(f"Delete “{cur}”", self._delete_preset)
        m.addSeparator()
        m.addAction("Import Names from .txt…", self._import_txt)
        m.addAction("Import Names from WING .snap…", self._import_snap)
        m.addAction("Clear All Names", self._clear_layout)

    def _write_preset(self, name: str):
        self.presets_dir.mkdir(parents=True, exist_ok=True)
        data = json.dumps(core.layout_to_dict(self.chModel.layout), ensure_ascii=False, indent=1)
        (self.presets_dir / f"{name}.json").write_text(data, "utf-8")
        self.names_source = ""
        self._refresh_presets(name)

    def _save_preset_as(self):
        name, ok = QInputDialog.getText(self, "Save Preset", "Name:",
                                        text=self._current_preset())
        name = core.sanitize(name.strip()) if ok and name.strip() else ""
        if not name:
            return
        if (self.presets_dir / f"{name}.json").exists() and QMessageBox.question(
                self, APP_NAME, f"Preset “{name}” already exists. Replace it?") != QMessageBox.StandardButton.Yes:
            return
        self._write_preset(name)

    def _delete_preset(self):
        name = self._current_preset()
        if name and QMessageBox.question(self, APP_NAME, f"Delete preset “{name}”?") == \
                QMessageBox.StandardButton.Yes:
            (self.presets_dir / f"{name}.json").unlink(missing_ok=True)
            self._refresh_presets()

    def _import_txt(self, path: str | None = None):
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "Track Names File", str(Path.home()),
                                                  "Text (*.txt)")
        if path:
            names = core.names_from_txt(Path(path).read_text("utf-8", errors="replace"))
            layout = core.new_layout(max(core.MAX_CHANNELS, len(names)))
            for ch, n in zip(layout, names):
                ch.name = n
            core.auto_stereo(layout)
            self.chModel.set_layout(layout)
            self._set_names_source(str(path))

    def _import_snap(self, path: str | None = None):
        if not path:
            path, _ = QFileDialog.getOpenFileName(self, "WING Snapshot", str(Path.home()),
                                                  "WING snapshot (*.snap)")
        if not path:
            return
        try:
            layout = core.layout_from_snap(Path(path))
        except Exception as e:
            QMessageBox.warning(self, APP_NAME, f"Could not read the snapshot:\n{e}")
            return
        self.chModel.set_layout(layout)
        self._set_names_source(str(path))
        self.statusLabel.setText(f"Names from {Path(path).name} · check them before extracting")

    def _clear_layout(self):
        self.chModel.set_layout(core.new_layout())
        self._set_names_source("")

    # ── izvilkšana ───────────────────────────────────────────────────────────

    def _running(self) -> bool:
        return bool(self.extract_thread and self.extract_thread.isRunning())

    def choose_output(self):
        d = QFileDialog.getExistingDirectory(self, "Destination Folder", self.outEdit.text() or str(Path.home()))
        if d:
            self.outEdit.setText(d)

    def _jobs(self):
        rows = {r.name: i for i, r in enumerate(self.recModel.recordings)}
        return [(rows[r.name], r, self.chModel.tracks(r.channels))
                for r in self.recModel.checked_recordings()]

    def _update_extract_button(self):
        if self._running():
            return
        recs = self.recModel.checked_recordings()
        n_tracks = len(self.chModel.tracks())
        if not recs:
            self.extractBtn.setText("Extract")
        elif len(recs) == 1:
            self.extractBtn.setText(f"Extract {n_(n_tracks, 'track')}")
        else:
            self.extractBtn.setText(f"Extract {n_(len(recs), 'recording')}")
        self.extractBtn.setEnabled(bool(recs) and n_tracks > 0 and bool(self.outEdit.text().strip()))

    def start_extract(self):
        out_root = Path(self.outEdit.text().strip()).expanduser()
        jobs = [j for j in self._jobs() if j[2]]
        if not jobs:
            return
        existing = [p for _, rec, tracks in jobs for p in core.output_paths(rec, tracks, out_root)
                    if p.exists()]
        if existing:
            shown = "\n".join(f"{p.parent.name}/{p.name}" for p in existing[:8])
            more = f"\n… and {len(existing) - 8} more" if len(existing) > 8 else ""
            if QMessageBox.question(self, APP_NAME,
                                    f"These files already exist and will be replaced ({len(existing)}):\n\n"
                                    f"{shown}{more}\n\nContinue?") != QMessageBox.StandardButton.Yes:
                return
        need, free = core.space_needed([(rec, tracks) for _, rec, tracks in jobs], out_root)
        if need > free:
            gb = lambda b: f"{b / 1e9:.1f} GB"
            text = (f"Not enough free space in the destination.\n\n"
                    f"Needed: {gb(need)}\nFree: {gb(free)}")
            if self.dropSilentBox.isChecked():
                # klusie treki tiek dzēsti tikai beigās, tāpēc arī tiem vispirms vajag vietu
                text += "\n\nSilent tracks are removed only after each recording is written, so they need space too."
            box = QMessageBox(QMessageBox.Icon.Warning, APP_NAME, text, parent=self)
            box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
            anyway = box.addButton("Extract Anyway", QMessageBox.ButtonRole.DestructiveRole)
            box.exec()
            if box.clickedButton() is not anyway:
                return
        try:
            out_root.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.warning(self, APP_NAME, f"Cannot create the destination folder:\n{e}")
            return

        self._save()
        self.recModel.clear_status()
        for row, _, _ in jobs:
            self.recModel.set_status(row, "waiting")
        self.total_frames = sum(rec.frames for _, rec, _ in jobs)
        self.n_jobs, self.job_no = len(jobs), 0
        self.results: list[core.TrackResult] = []
        self.failed = 0
        self.current_row = -1
        self.started = time.monotonic()
        self.last_out_dir = out_root if len(jobs) > 1 else core.output_dir(jobs[0][1], out_root)

        t = self.extract_thread = ExtractThread(jobs, out_root, self.dropSilentBox.isChecked(),
                                                   self.chModel.offset)
        t.recStarted.connect(self._rec_started)
        t.progress.connect(self._progress)
        t.recFinished.connect(self._rec_finished)
        t.recFailed.connect(self._rec_failed)
        t.finishedAll.connect(self._all_finished)
        self._set_busy(True)
        t.start()

    def _set_busy(self, busy: bool):
        for w in (self.sourceCombo, self.rescanBtn, self.ejectBtn, self.recView, self.allRecsBox, self.chView,
                  self.card1Btn, self.card2Btn, self.presetCombo, self.presetMenuBtn,
                  self.outEdit, self.dropSilentBox):
            w.setEnabled(not busy)
        self._update_eject()
        self.extractBtn.setVisible(not busy)
        self.cancelBtn.setVisible(busy)
        self.cancelBtn.setEnabled(True)
        self.openBtn.setVisible(False)

    def _rec_started(self, row):
        # kadri, kas apstrādāti iepriekšējos ierakstos (progress nāk kā kopsumma)
        self.rec_base = sum(r.frames for _, r, _ in self.extract_thread.jobs[:self.job_no])
        self.current_row = row
        self.job_no += 1
        self.recModel.set_status(row, "0 %")

    def _progress(self, frames_done):
        frac = frames_done / max(self.total_frames, 1)
        self.progress.setValue(int(frac * 100))
        rec = self.recModel.recordings[self.current_row]
        pct = int(100 * (frames_done - self.rec_base) / max(rec.frames, 1))
        self.recModel.set_status(self.current_row, f"{min(pct, 100)} %")
        elapsed = time.monotonic() - self.started
        eta = fmt_eta(elapsed / frac - elapsed) if frac > 0.02 else "…"
        self.statusLabel.setText(f"{self.job_no}/{self.n_jobs} · {rec.name} · {eta} left")

    def _rec_finished(self, row, results):
        self.results += results
        self.recModel.set_status(row, f"✓ {n_(sum(r.kept for r in results), 'track')}")

    def _rec_failed(self, row, msg):
        self.failed += 1
        self.recModel.set_status(row, "✗ error")
        self.statusLabel.setToolTip(msg)

    def _all_finished(self, cancelled):
        self.extract_thread.wait()
        if cancelled and 0 <= self.current_row:
            self.recModel.set_status(self.current_row, "cancelled")
        for row, _, _ in self.extract_thread.jobs:
            if self.recModel.status.get(self.recModel.recordings[row].name) == "waiting":
                self.recModel.set_status(row, "")
        self.extract_thread = None
        self._set_busy(False)
        kept = sum(r.kept for r in self.results)
        silent = [r for r in self.results if r.silent]
        dropped = sum(not r.kept for r in self.results)
        took = fmt_duration(time.monotonic() - self.started)
        if cancelled:
            self.progress.setValue(0)
            msg = "Cancelled. Finished recordings were kept."
        else:
            self.progress.setValue(100)
            msg = f"Done · {n_(kept, 'track')} · {took}"
            if dropped:
                msg += f" · {dropped} silent skipped"
            elif silent:
                msg += f" · {len(silent)} silent"
            if self.failed:
                msg += f" · {self.failed} failed"
            if self.ejectBtn.isEnabled():
                msg += " · ⏏ eject, then insert the next card"
        self.statusLabel.setText(msg)
        if silent:
            self.statusLabel.setToolTip("Silent tracks (average / peak):\n" + "\n".join(
                f"{r.path.parent.name}/{r.track.filename}   {r.rms_db:.0f} / {r.peak_db:.0f} dBFS"
                for r in silent))
        self.openBtn.setVisible(kept > 0)
        self._update_extract_button()

    def cancel_extract(self):
        if self._running():
            self.extract_thread.cancel.set()
            self.cancelBtn.setEnabled(False)
            self.statusLabel.setText("Cancelling…")

    def _open_output(self):
        if self.last_out_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.last_out_dir)))

    # ── drag & drop, aizvēršana ──────────────────────────────────────────────

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        if self._running():
            return
        for url in e.mimeData().urls():
            p = Path(url.toLocalFile())
            if p.is_dir():
                self.set_source(p)
            elif p.suffix.lower() == ".txt":
                self._import_txt(str(p))
            elif p.suffix.lower() == ".snap":
                self._import_snap(str(p))
            elif p.suffix.lower() == ".json":
                self._load_preset_file(p)

    def closeEvent(self, e):
        if self._running():
            if QMessageBox.question(self, APP_NAME, "Extraction is still running. Cancel it and quit?") != \
                    QMessageBox.StandardButton.Yes:
                e.ignore()
                return
            self.extract_thread.cancel.set()
            self.extract_thread.wait()
        if self.scan_thread:
            self.scan_thread.wait()
        self._save()
        e.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("WINGExtractor")
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
