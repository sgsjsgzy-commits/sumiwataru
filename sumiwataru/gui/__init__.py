from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import os
from pathlib import Path
import sys
import threading
from typing import Any, Callable


def ensure_qt_dll_path() -> None:
    """Ensure Qt6 runtime DLLs are discoverable on Windows before importing PyQt6."""
    if sys.platform != "win32":
        return

    candidates: list[Path] = []
    env_qt = os.environ.get("QT6_BIN_DIR", "").strip()
    if env_qt:
        candidates.append(Path(env_qt))

    # Check standard wheel layout first
    for base in (Path(sys.executable).resolve().parent, *map(Path, sys.path)):
        qt_bin = base / "PyQt6" / "Qt6" / "bin"
        if (qt_bin / "Qt6Core.dll").is_file():
            candidates.append(qt_bin)

    # Check common external Qt6 installs (e.g. D:\apps\qt6\bin)
    candidates.extend(
        [
            Path(r"D:\apps\qt6\bin"),
            Path(r"C:\Qt\6.11.0\msvc2022_64\bin"),
            Path(r"C:\Qt\6.8.0\msvc2022_64\bin"),
        ]
    )

    path_entries = [p for p in os.environ.get("PATH", "").split(";") if p]
    # If Qt6Core.dll is already in PATH or next to python.exe, nothing to patch
    exe_dir = Path(sys.executable).resolve().parent
    if (exe_dir / "Qt6Core.dll").is_file():
        return
    for entry in path_entries:
        if (Path(entry) / "Qt6Core.dll").is_file():
            return

    for cand in candidates:
        if (cand / "Qt6Core.dll").is_file():
            cand_str = str(cand)
            if cand_str not in path_entries:
                os.environ["PATH"] = cand_str + ";" + os.environ.get("PATH", "")
            try:
                os.add_dll_directory(cand_str)
            except (AttributeError, OSError):
                pass
            qt_plugins = cand.parent / "plugins"
            if qt_plugins.is_dir() and not os.environ.get("QT_PLUGIN_PATH"):
                os.environ["QT_PLUGIN_PATH"] = str(qt_plugins)
            return


ensure_qt_dll_path()

from PyQt6.QtCore import QObject, QPointF, Qt, QThread, QTimer, pyqtSignal  # noqa: E402
from PyQt6.QtGui import (  # noqa: E402
    QColor,
    QFont,
    QFontDatabase,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PyQt6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QSizePolicy, QVBoxLayout, QWidget  # noqa: E402


_FONTS_INITIALIZED = False


def ensure_cjk_fonts() -> None:
    """Register Windows CJK system fonts when running headless/offscreen so Chinese/Japanese never turn into tofu boxes."""
    global _FONTS_INITIALIZED
    if _FONTS_INITIALIZED:
        return
    app = QApplication.instance()
    if app is None:
        return
    _FONTS_INITIALIZED = True

    families = set(QFontDatabase.families())
    if "Microsoft YaHei UI" not in families and sys.platform == "win32":
        fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        for font_file in ("msyh.ttc", "msyhbd.ttc", "YuGothM.ttc", "YuGothR.ttc", "simhei.ttf", "segoeui.ttf"):
            fp = fonts_dir / font_file
            if fp.is_file():
                QFontDatabase.addApplicationFont(str(fp))
        families = set(QFontDatabase.families())

    for preferred in ("Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Noto Sans SC", "SimHei"):
        if preferred in families:
            font = QFont(preferred, 10)
            app.setFont(font)
            break


LIGHT_THEME: dict[str, str] = {
    "name": "light",
    "bg_window": "#F4F6FA",
    "bg_sidebar": "#FFFFFF",
    "bg_card": "#FFFFFF",
    "bg_subtle": "#F8FAFC",
    "bg_input": "#FFFFFF",
    "bg_hover": "#EFF6FF",
    "bg_selected": "#E0EAFF",
    "border": "#E2E8F0",
    "border_strong": "#CBD5E1",
    "text_primary": "#0F172A",
    "text_secondary": "#475569",
    "text_muted": "#64748B",
    "accent": "#2563EB",
    "accent_hover": "#1D4ED8",
    "accent_pressed": "#1E40AF",
    "accent_soft": "#DBEAFE",
    "accent_text": "#1D4ED8",
    "teal": "#0D9488",
    "teal_soft": "#CCFBF1",
    "teal_text": "#0F766E",
    "success": "#16A34A",
    "success_soft": "#DCFCE7",
    "success_text": "#15803D",
    "warning": "#D97706",
    "warning_soft": "#FEF3C7",
    "warning_text": "#B45309",
    "danger": "#DC2626",
    "danger_soft": "#FEE2E2",
    "danger_text": "#B91C1C",
    "purple": "#7C3AED",
    "purple_soft": "#EDE9FE",
    "purple_text": "#6D28D9",
    "log_bg": "#0F172A",
    "log_fg": "#E2E8F0",
}

DARK_THEME: dict[str, str] = {
    "name": "dark",
    "bg_window": "#0B1120",
    "bg_sidebar": "#111827",
    "bg_card": "#162032",
    "bg_subtle": "#1E293B",
    "bg_input": "#0F172A",
    "bg_hover": "#1E3A5F",
    "bg_selected": "#1E3A8A",
    "border": "#263348",
    "border_strong": "#334155",
    "text_primary": "#F1F5F9",
    "text_secondary": "#CBD5E1",
    "text_muted": "#94A3B8",
    "accent": "#3B82F6",
    "accent_hover": "#60A5FA",
    "accent_pressed": "#2563EB",
    "accent_soft": "#1E3A8A",
    "accent_text": "#93C5FD",
    "teal": "#14B8A6",
    "teal_soft": "#134E4A",
    "teal_text": "#5EEAD4",
    "success": "#22C55E",
    "success_soft": "#14532D",
    "success_text": "#86EFAC",
    "warning": "#F59E0B",
    "warning_soft": "#78350F",
    "warning_text": "#FCD34D",
    "danger": "#EF4444",
    "danger_soft": "#7F1D1D",
    "danger_text": "#FCA5A5",
    "purple": "#A78BFA",
    "purple_soft": "#4C1D95",
    "purple_text": "#DDD6FE",
    "log_bg": "#090D16",
    "log_fg": "#CBD5E1",
}


def get_palette(theme_name: str) -> dict[str, str]:
    return DARK_THEME if str(theme_name).lower() == "dark" else LIGHT_THEME


def build_stylesheet(theme_name: str = "light") -> str:
    """Build crisp Chinese-friendly QSS stylesheet for Light or Dark mode."""
    p = get_palette(theme_name)
    return f"""
    QMainWindow, QWidget {{
        background-color: {p['bg_window']};
        color: {p['text_primary']};
        font-family: "Microsoft YaHei UI", "PingFang SC", "Noto Sans SC", "Segoe UI", sans-serif;
        font-size: 13px;
    }}

    QScrollArea {{
        border: none;
        background-color: transparent;
    }}
    QScrollArea > QWidget > QWidget {{
        background-color: transparent;
    }}

    QFrame#SidebarRail {{
        background-color: {p['bg_sidebar']};
        border-right: 1px solid {p['border']};
    }}

    QFrame[card="true"] {{
        background-color: {p['bg_card']};
        border: 1px solid {p['border']};
        border-radius: 10px;
    }}

    QFrame[dropzone="true"] {{
        background-color: {p['bg_subtle']};
        border: 2px dashed {p['border_strong']};
        border-radius: 10px;
    }}
    QFrame[dropzone="true"][dragactive="true"] {{
        background-color: {p['bg_hover']};
        border: 2px dashed {p['accent']};
    }}

    QLabel {{
        background-color: transparent;
        color: {p['text_primary']};
    }}
    QLabel[role="title"] {{
        font-size: 18px;
        font-weight: 700;
        color: {p['text_primary']};
    }}
    QLabel[role="section"] {{
        font-size: 14px;
        font-weight: 700;
        color: {p['text_primary']};
    }}
    QLabel[role="muted"] {{
        font-size: 12px;
        color: {p['text_muted']};
    }}
    QLabel[role="metric-value"] {{
        font-size: 16px;
        font-weight: 700;
        color: {p['accent_text']};
    }}
    QLabel[role="metric-label"] {{
        font-size: 11px;
        color: {p['text_muted']};
    }}

    QPushButton {{
        background-color: {p['bg_card']};
        color: {p['text_primary']};
        border: 1px solid {p['border_strong']};
        border-radius: 7px;
        padding: 5px 10px;
        min-height: 22px;
        font-weight: 500;
    }}
    QPushButton:hover {{
        background-color: {p['bg_hover']};
        border-color: {p['accent']};
    }}
    QPushButton:pressed {{
        background-color: {p['bg_selected']};
    }}
    QPushButton:disabled {{
        color: {p['text_muted']};
        background-color: {p['bg_subtle']};
        border-color: {p['border']};
    }}

    QPushButton[variant="primary"] {{
        background-color: {p['accent']};
        color: #FFFFFF;
        border: 1px solid {p['accent']};
        font-weight: 600;
    }}
    QPushButton[variant="primary"]:hover {{
        background-color: {p['accent_hover']};
        border-color: {p['accent_hover']};
    }}
    QPushButton[variant="primary"]:pressed {{
        background-color: {p['accent_pressed']};
    }}
    QPushButton[variant="primary"]:disabled {{
        background-color: {p['border_strong']};
        border-color: {p['border_strong']};
        color: {p['bg_card']};
    }}

    QPushButton[variant="success"] {{
        background-color: {p['teal']};
        color: #FFFFFF;
        border: 1px solid {p['teal']};
        font-weight: 600;
    }}
    QPushButton[variant="success"]:hover {{
        background-color: {p['success']};
        border-color: {p['success']};
    }}

    QPushButton[variant="danger"] {{
        background-color: {p['danger_soft']};
        color: {p['danger_text']};
        border: 1px solid {p['danger']};
        font-weight: 600;
    }}
    QPushButton[variant="danger"]:hover {{
        background-color: {p['danger']};
        color: #FFFFFF;
    }}

    QPushButton[variant="ghost"] {{
        background-color: transparent;
        border: 1px solid transparent;
        color: {p['text_secondary']};
    }}
    QPushButton[variant="ghost"]:hover {{
        background-color: {p['bg_hover']};
        color: {p['text_primary']};
    }}

    QPushButton[nav="true"] {{
        text-align: left;
        padding: 10px 12px;
        border-radius: 8px;
        border: 1px solid transparent;
        background-color: transparent;
        color: {p['text_secondary']};
        font-size: 13px;
        font-weight: 500;
    }}
    QPushButton[nav="true"]:hover {{
        background-color: {p['bg_hover']};
        color: {p['text_primary']};
    }}
    QPushButton[nav="true"]:checked {{
        background-color: {p['accent_soft']};
        color: {p['accent_text']};
        border: 1px solid {p['accent']};
        font-weight: 700;
    }}

    QPushButton[chip="true"] {{
        padding: 5px 14px;
        border-radius: 14px;
        font-size: 12px;
        background-color: {p['bg_subtle']};
        border: 1px solid {p['border']};
        color: {p['text_secondary']};
    }}
    QPushButton[chip="true"]:hover {{
        border-color: {p['accent']};
        color: {p['accent_text']};
    }}
    QPushButton[chip="true"]:checked {{
        background-color: {p['accent_soft']};
        border-color: {p['accent']};
        color: {p['accent_text']};
        font-weight: 600;
    }}

    QLineEdit, QSpinBox, QDoubleSpinBox, QComboBox {{
        background-color: {p['bg_input']};
        color: {p['text_primary']};
        border: 1px solid {p['border_strong']};
        border-radius: 7px;
        padding: 5px 10px;
        min-height: 22px;
        selection-background-color: {p['accent']};
        selection-color: #FFFFFF;
    }}
    QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus,
    QPlainTextEdit:focus, QTextEdit:focus {{
        border: 1px solid {p['accent']};
    }}

    QComboBox QAbstractItemView {{
        background-color: {p['bg_card']};
        color: {p['text_primary']};
        border: 1px solid {p['border_strong']};
        selection-background-color: {p['accent_soft']};
        selection-color: {p['accent_text']};
    }}

    QPlainTextEdit, QTextEdit {{
        background-color: {p['bg_input']};
        color: {p['text_primary']};
        border: 1px solid {p['border_strong']};
        border-radius: 7px;
        padding: 6px;
        selection-background-color: {p['accent']};
        selection-color: #FFFFFF;
    }}
    QPlainTextEdit[role="log"] {{
        background-color: {p['log_bg']};
        color: {p['log_fg']};
        font-family: "Cascadia Mono", "Consolas", "Microsoft YaHei UI", monospace;
        font-size: 12px;
        border: 1px solid {p['border']};
    }}

    QCheckBox {{
        spacing: 8px;
        color: {p['text_primary']};
        background-color: transparent;
    }}
    QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border-radius: 4px;
        border: 1px solid {p['border_strong']};
        background-color: {p['bg_input']};
    }}
    QCheckBox::indicator:checked {{
        background-color: {p['accent']};
        border-color: {p['accent']};
    }}

    QSlider::groove:horizontal {{
        height: 6px;
        background: {p['border']};
        border-radius: 3px;
    }}
    QSlider::sub-page:horizontal {{
        background: {p['accent']};
        border-radius: 3px;
    }}
    QSlider::handle:horizontal {{
        background: {p['accent']};
        border: 2px solid #FFFFFF;
        width: 16px;
        height: 16px;
        margin: -6px 0;
        border-radius: 9px;
    }}

    QProgressBar {{
        background-color: {p['bg_subtle']};
        border: 1px solid {p['border']};
        border-radius: 6px;
        text-align: center;
        color: {p['text_primary']};
        font-weight: 600;
        min-height: 18px;
    }}
    QProgressBar::chunk {{
        background-color: {p['accent']};
        border-radius: 5px;
    }}

    QTabWidget::pane {{
        border: 1px solid {p['border']};
        border-radius: 8px;
        background-color: {p['bg_card']};
        top: -1px;
    }}
    QTabBar::tab {{
        background-color: {p['bg_subtle']};
        color: {p['text_secondary']};
        border: 1px solid {p['border']};
        border-bottom: none;
        border-top-left-radius: 7px;
        border-top-right-radius: 7px;
        padding: 8px 16px;
        margin-right: 4px;
        font-weight: 500;
    }}
    QTabBar::tab:selected {{
        background-color: {p['bg_card']};
        color: {p['accent_text']};
        font-weight: 700;
    }}

    QTableWidget, QTreeWidget {{
        background-color: {p['bg_card']};
        alternate-background-color: {p['bg_subtle']};
        color: {p['text_primary']};
        border: 1px solid {p['border']};
        border-radius: 8px;
        gridline-color: {p['border']};
        selection-background-color: {p['accent_soft']};
        selection-color: {p['text_primary']};
    }}
    QHeaderView::section {{
        background-color: {p['bg_subtle']};
        color: {p['text_secondary']};
        border: none;
        border-bottom: 1px solid {p['border']};
        border-right: 1px solid {p['border']};
        padding: 7px 10px;
        font-weight: 600;
    }}

    QSplitter::handle {{
        background-color: {p['border']};
    }}

    QScrollBar:vertical {{
        background: transparent;
        width: 9px;
        margin: 2px;
    }}
    QScrollBar::handle:vertical {{
        background: {p['border_strong']};
        border-radius: 4px;
        min-height: 24px;
    }}
    QScrollBar:horizontal {{
        background: transparent;
        height: 9px;
        margin: 2px;
    }}
    QScrollBar::handle:horizontal {{
        background: {p['border_strong']};
        border-radius: 4px;
        min-width: 24px;
    }}
    """


def create_app_icon() -> QIcon:
    """Create a crisp vector 澄渡 · Sumiwataru bookmark emblem icon without external assets."""
    pixmap = QPixmap(128, 128)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    grad = QLinearGradient(QPointF(0, 0), QPointF(128, 128))
    grad.setColorAt(0.0, QColor("#2563EB"))
    grad.setColorAt(1.0, QColor("#0D9488"))
    painter.setBrush(grad)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(8, 8, 112, 112, 26, 26)

    # Draw open book outline
    painter.setPen(QPen(QColor("#FFFFFF"), 5.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    book = QPainterPath()
    book.moveTo(28, 36)
    book.lineTo(64, 44)
    book.lineTo(100, 36)
    book.lineTo(100, 88)
    book.lineTo(64, 96)
    book.lineTo(28, 88)
    book.closeSubpath()
    painter.drawPath(book)
    painter.drawLine(64, 44, 64, 96)

    # Bookmark ribbon (栞)
    ribbon = QPainterPath()
    ribbon.moveTo(74, 24)
    ribbon.lineTo(90, 24)
    ribbon.lineTo(90, 72)
    ribbon.lineTo(82, 63)
    ribbon.lineTo(74, 72)
    ribbon.closeSubpath()
    painter.fillPath(ribbon, QColor("#FDE68A"))

    painter.end()
    return QIcon(pixmap)


class CardFrame(QFrame):
    """Elevated container card with rounded borders."""

    def __init__(self, parent: QWidget | None = None, padding: int = 14) -> None:
        super().__init__(parent)
        self.setProperty("card", "true")
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self._padding = padding


class PillBadge(QLabel):
    """Compact colored status badge for source/status indicators."""

    def __init__(self, text: str = "", tone: str = "neutral", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._tone = tone
        self._theme = "light"
        self.setContentsMargins(8, 2, 8, 2)
        self.apply_tone(tone, self._theme)

    def apply_tone(self, tone: str, theme_name: str = "light") -> None:
        self._tone = tone
        self._theme = theme_name
        p = get_palette(theme_name)
        tone_map = {
            "info": (p["accent_soft"], p["accent_text"]),
            "success": (p["success_soft"], p["success_text"]),
            "teal": (p["teal_soft"], p["teal_text"]),
            "warning": (p["warning_soft"], p["warning_text"]),
            "danger": (p["danger_soft"], p["danger_text"]),
            "purple": (p["purple_soft"], p["purple_text"]),
            "neutral": (p["bg_subtle"], p["text_secondary"]),
        }
        bg, fg = tone_map.get(tone, tone_map["neutral"])
        self.setStyleSheet(
            f"background-color: {bg}; color: {fg}; border-radius: 10px; "
            f"padding: 2px 9px; font-size: 11px; font-weight: 600;"
        )


def make_section_header(title: str, subtitle: str = "") -> QWidget:
    """Create a clean section header with optional wrapping muted subtitle."""
    box = QWidget()
    layout = QVBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 2)
    layout.setSpacing(2)
    lbl = QLabel(title)
    lbl.setProperty("role", "section")
    layout.addWidget(lbl)
    if subtitle:
        sub = QLabel(subtitle)
        sub.setProperty("role", "muted")
        sub.setWordWrap(True)
        layout.addWidget(sub)
    return box


@dataclass
class WorkerContext:
    """Control & telemetry context passed to background WorkerThread callables."""

    stop_event: threading.Event
    pause_event: threading.Event
    emit_progress: Callable[[Any], None]


class WorkerThread(QThread):
    """Reusable non-blocking QThread runner for API tests, lore lookup, EPUB I/O, and translation."""

    progress_signal = pyqtSignal(object)
    finished_result = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        fn: Callable[[WorkerContext], Any],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._fn = fn
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()

    def request_stop(self) -> None:
        self.stop_event.set()
        self.pause_event.clear()

    def request_pause(self) -> None:
        self.pause_event.set()

    def request_resume(self) -> None:
        self.pause_event.clear()

    def run(self) -> None:
        ctx = WorkerContext(
            stop_event=self.stop_event,
            pause_event=self.pause_event,
            emit_progress=lambda payload: self.progress_signal.emit(payload),
        )
        try:
            result = self._fn(ctx)
        except Exception as exc:  # noqa: BLE001
            self.failed.emit(str(exc))
            return
        self.finished_result.emit(result)


class CoalescedDispatcher(QObject):
    """Ring-buffer + 80ms QTimer coalescer so 16 concurrent workers never stall Qt UI painting."""

    flushed = pyqtSignal(list)

    def __init__(
        self,
        interval_ms: int = 80,
        max_buffer: int = 512,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._buffer: deque[Any] = deque(maxlen=max(32, int(max_buffer)))
        self._timer = QTimer(self)
        self._timer.setInterval(max(20, int(interval_ms)))
        self._timer.timeout.connect(self.flush_now)

    def start(self) -> None:
        if not self._timer.isActive():
            self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self.flush_now()

    def push(self, item: Any) -> None:
        """Thread-safe push from any worker thread."""
        with self._lock:
            self._buffer.append(item)

    def flush_now(self) -> None:
        with self._lock:
            if not self._buffer:
                return
            batch = list(self._buffer)
            self._buffer.clear()
        self.flushed.emit(batch)


def __getattr__(name: str) -> Any:
    if name in {"MainWindow", "run_gui"}:
        from sumiwataru.gui import app as _app

        return getattr(_app, name)
    raise AttributeError(f"module 'sumiwataru.gui' has no attribute {name!r}")


__all__ = [
    "CardFrame",
    "CoalescedDispatcher",
    "DARK_THEME",
    "LIGHT_THEME",
    "MainWindow",
    "PillBadge",
    "WorkerContext",
    "WorkerThread",
    "build_stylesheet",
    "create_app_icon",
    "ensure_cjk_fonts",
    "ensure_qt_dll_path",
    "get_palette",
    "make_section_header",
    "run_gui",
]
