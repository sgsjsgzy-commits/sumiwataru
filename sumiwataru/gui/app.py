from __future__ import annotations

from pathlib import Path
import sys
from typing import Any

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QCloseEvent
from PyQt6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from sumiwataru import __version__
from sumiwataru.config import UserProfile, load_config, load_env_file
from sumiwataru.gui import (
    CardFrame,
    build_stylesheet,
    create_app_icon,
    ensure_cjk_fonts,
    ensure_qt_dll_path,
)
from sumiwataru.gui.views_api import ApiSettingsView
from sumiwataru.gui.views_glossary import GlossaryView
from sumiwataru.gui.views_review import ReviewView, SettingsView
from sumiwataru.gui.views_studio import StudioView


NAV_ITEMS: list[tuple[str, str]] = [
    ("studio", "翻译工作台  Studio"),
    ("api", "API 与模型配置  API"),
    ("glossary", "词表与联网设定  Glossary"),
    ("review", "双语校对与导出  Review"),
    ("settings", "高级设置与智能体  Settings"),
]


class MainWindow(QMainWindow):
    """澄渡 · Sumiwataru Main Desktop Window with 5 Navigation Views, Theme Switch, and Zero-Lag Workers."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        super().__init__()
        ensure_cjk_fonts()
        load_env_file()
        self._config: dict[str, Any] = config if config is not None else load_config()
        self._theme: str = "light"
        self._nav_buttons: list[QPushButton] = []

        self.setWindowTitle("澄渡 · Sumiwataru — 清澄灵气流日语轻小说 EPUB 翻译器")
        self.setWindowIcon(create_app_icon())
        self.resize(1280, 820)
        self.setMinimumSize(1060, 680)

        self._build_ui()
        self._wire_signals()
        self.set_theme("light")
        self._update_api_sidebar_badge(self.api_view.get_current_profile())

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # Left Navigation Sidebar
        sidebar = QFrame()
        sidebar.setObjectName("SidebarRail")
        sidebar.setFixedWidth(236)
        sb_layout = QVBoxLayout(sidebar)
        sb_layout.setContentsMargins(14, 18, 14, 16)
        sb_layout.setSpacing(10)

        # Brand Header
        brand_row = QHBoxLayout()
        brand_row.setSpacing(10)
        logo_lbl = QLabel()
        logo_lbl.setPixmap(create_app_icon().pixmap(38, 38))
        logo_lbl.setFixedSize(40, 40)
        brand_text = QVBoxLayout()
        brand_text.setSpacing(1)
        app_title = QLabel("澄渡 · Sumiwataru")
        app_title.setStyleSheet("font-size: 15px; font-weight: 800;")
        app_sub = QLabel("清澄灵气流轻小说 EPUB 翻译器")
        app_sub.setProperty("role", "muted")
        app_sub.setWordWrap(True)
        brand_text.addWidget(app_title)
        brand_text.addWidget(app_sub)
        brand_row.addWidget(logo_lbl)
        brand_row.addLayout(brand_text, 1)
        sb_layout.addLayout(brand_row)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("max-height: 1px; opacity: 0.4;")
        sb_layout.addWidget(sep)

        # 5 Navigation Buttons
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        for idx, (_key, label) in enumerate(NAV_ITEMS):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setProperty("nav", "true")
            btn.setMinimumHeight(42)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            if idx == 0:
                btn.setChecked(True)
            btn.clicked.connect(lambda _, i=idx: self.switch_page(i))
            self._nav_group.addButton(btn, idx)
            self._nav_buttons.append(btn)
            sb_layout.addWidget(btn)

        sb_layout.addStretch(1)

        # Sidebar Live Status Card
        status_card = CardFrame()
        st_l = QVBoxLayout(status_card)
        st_l.setContentsMargins(12, 10, 12, 10)
        st_l.setSpacing(6)
        st_hdr = QLabel("当前工作状态")
        st_hdr.setProperty("role", "section")
        self.sb_book_lbl = QLabel("书目：尚未载入")
        self.sb_book_lbl.setProperty("role", "muted")
        self.sb_book_lbl.setWordWrap(True)
        self.sb_api_lbl = QLabel("API：待配置")
        self.sb_api_lbl.setProperty("role", "muted")
        self.sb_api_lbl.setWordWrap(True)
        st_l.addWidget(st_hdr)
        st_l.addWidget(self.sb_book_lbl)
        st_l.addWidget(self.sb_api_lbl)
        sb_layout.addWidget(status_card)

        # Theme Toggle Button & Version
        self.btn_theme = QPushButton("切换深色模式 (Dark)")
        self.btn_theme.setMinimumHeight(36)
        self.btn_theme.clicked.connect(self.toggle_theme)
        sb_layout.addWidget(self.btn_theme)

        ver_lbl = QLabel(f"澄渡 · Sumiwataru v{__version__} · PyQt6")
        ver_lbl.setProperty("role", "muted")
        ver_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sb_layout.addWidget(ver_lbl)

        root.addWidget(sidebar)

        # Stacked Pages
        self.stack = QStackedWidget()
        self.api_view = ApiSettingsView(self._config, self)
        self.studio_view = StudioView(
            config=self._config,
            llm_factory=self.api_view.create_llm_client,
            models_getter=self.api_view.get_models_map,
            parent=self,
        )
        self.glossary_view = GlossaryView(
            config=self._config,
            llm_factory=self.api_view.create_llm_client,
            models_getter=self.api_view.get_models_map,
            parent=self,
        )
        self.review_view = ReviewView(self._config, self)
        self.settings_view = SettingsView(self._config, self)

        self.stack.addWidget(self.studio_view)
        self.stack.addWidget(self.api_view)
        self.stack.addWidget(self.glossary_view)
        self.stack.addWidget(self.review_view)
        self.stack.addWidget(self.settings_view)

        root.addWidget(self.stack, 1)

    def _wire_signals(self) -> None:
        self.studio_view.book_loaded.connect(self._on_book_loaded)
        self.studio_view.glossary_dirty.connect(self.glossary_view.refresh_tables)
        self.studio_view.translation_finished.connect(self.review_view.reload_current_chapter)

        self.api_view.profile_changed.connect(self._update_api_sidebar_badge)
        self.api_view.log_message.connect(self.studio_view.append_log)

        self.glossary_view.extract_requested.connect(self._on_extract_from_glossary)
        self.glossary_view.log_message.connect(self.studio_view.append_log)

        self.review_view.log_message.connect(self.studio_view.append_log)

        self.settings_view.config_saved.connect(self._on_config_saved)
        self.settings_view.log_message.connect(self.studio_view.append_log)

    # ------------------------------------------------------------------
    # Navigation & Cross-View Coordination
    # ------------------------------------------------------------------

    def switch_page(self, index: int) -> None:
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            if 0 <= index < len(self._nav_buttons):
                self._nav_buttons[index].setChecked(True)
            if index == 2:
                self.glossary_view.refresh_tables()
            elif index == 3:
                self.review_view.reload_current_chapter()

    def get_current_page_index(self) -> int:
        return self.stack.currentIndex()

    def _on_book_loaded(
        self,
        state: Any,
        chapters: list[Any],
        source_path: Path | None,
        output_path: Path | None,
        title: str,
    ) -> None:
        self.glossary_view.bind_work_state(state, book_title=title)
        self.review_view.bind_book_context(state, chapters, source_path=source_path, output_path=output_path)
        self.settings_view.set_book_paths(source_path, state.work_dir if state else None)
        total_chars = sum(sum(len(p.text) for p in ch.paragraphs) for ch in chapters)
        self.sb_book_lbl.setText(f"《{title}》\n{len(chapters)} 章 · {total_chars:,} 字")

    def _on_extract_from_glossary(self) -> None:
        self.switch_page(0)
        self.studio_view.start_extract_only()

    def _update_api_sidebar_badge(self, prof: UserProfile) -> None:
        draft_m = prof.models.get("draft", "") if isinstance(prof.models, dict) else ""
        key_state = "已填 Key" if prof.api_key else "未填 Key"
        self.sb_api_lbl.setText(f"API：{prof.name}\n主模型：{draft_m or '未选'} ({key_state})")

    def _on_config_saved(self, new_cfg: dict[str, Any]) -> None:
        self._config.update(new_cfg)
        self.studio_view.append_log("info", "全局配置已刷新生效")

    # ------------------------------------------------------------------
    # Theme Switching
    # ------------------------------------------------------------------

    def set_theme(self, theme_name: str) -> None:
        self._theme = "dark" if str(theme_name).lower() == "dark" else "light"
        qss = build_stylesheet(self._theme)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(qss)
        else:
            self.setStyleSheet(qss)

        self.btn_theme.setText(
            "切换浅色模式 (Light)" if self._theme == "dark" else "切换深色模式 (Dark)"
        )
        for view in (
            self.studio_view,
            self.api_view,
            self.glossary_view,
            self.review_view,
            self.settings_view,
        ):
            view.apply_theme(self._theme)

    def toggle_theme(self) -> None:
        self.set_theme("dark" if self._theme == "light" else "light")

    def closeEvent(self, event: QCloseEvent) -> None:  # noqa: N802
        for worker in (
            getattr(self.studio_view, "_run_worker", None),
            getattr(self.studio_view, "_load_worker", None),
            getattr(self.api_view, "_test_worker", None),
            getattr(self.glossary_view, "_lore_worker", None),
            getattr(self.review_view, "_pack_worker", None),
        ):
            if worker is not None and worker.isRunning():
                worker.request_stop()
                worker.wait(1500)
        super().closeEvent(event)


def run_gui(argv: list[str] | None = None) -> int:
    ensure_qt_dll_path()
    app = QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName("Sumiwataru")
    app.setStyle("Fusion")
    ensure_cjk_fonts()
    app.setWindowIcon(create_app_icon())

    win = MainWindow()
    win.show()
    return app.exec()
