from __future__ import annotations

from dataclasses import asdict, is_dataclass
import os
from pathlib import Path
import re
import time
from typing import Any, Callable

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QDragEnterEvent, QDropEvent
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from sumiwataru.config import STYLE_PRESETS
from sumiwataru.epub_io import (
    BookMetadata,
    ChapterDoc,
    get_book_metadata,
    get_spine_html_paths,
    parse_chapter,
    parse_txt_book,
    unpack_epub,
)
from sumiwataru.gui import (
    CardFrame,
    CoalescedDispatcher,
    PillBadge,
    WorkerContext,
    WorkerThread,
    make_section_header,
)
from sumiwataru.state import WorkState


def parse_chapter_range_text(expr: str, max_index: int) -> set[int]:
    """Parse 1-based chapter range text like '1-3, 5, 8-10' into a set of indices."""
    selected: set[int] = set()
    for token in re.split(r"[,，\s]+", (expr or "").strip()):
        if not token:
            continue
        if "-" in token:
            parts = token.split("-", 1)
            try:
                start = int(parts[0].strip())
                end = int(parts[1].strip())
            except ValueError:
                continue
            if start > end:
                start, end = end, start
            for idx in range(max(1, start), min(max_index, end) + 1):
                selected.add(idx)
        else:
            try:
                val = int(token)
            except ValueError:
                continue
            if 1 <= val <= max_index:
                selected.add(val)
    return selected


def _slugify_book_name(path: Path) -> str:
    stem = re.sub(r'[<>:"/\\|?*]+', "_", path.stem).strip(" .")
    return stem or "book"


class _BookDropZone(QFrame):
    """Drag-and-drop card accepting .epub and .txt novel files."""

    file_dropped = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setProperty("dropzone", "true")
        self.setProperty("dragactive", "false")
        self.setAcceptDrops(True)

    def _set_drag_active(self, active: bool) -> None:
        self.setProperty("dragactive", "true" if active else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        mime = event.mimeData()
        if mime and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile() and url.toLocalFile().lower().endswith((".epub", ".txt")):
                    self._set_drag_active(True)
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dragLeaveEvent(self, event: Any) -> None:  # noqa: N802
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        self._set_drag_active(False)
        mime = event.mimeData()
        if mime and mime.hasUrls():
            for url in mime.urls():
                if url.isLocalFile():
                    local_path = url.toLocalFile()
                    if local_path.lower().endswith((".epub", ".txt")):
                        self.file_dropped.emit(local_path)
                        event.acceptProposedAction()
                        return
        event.ignore()


class StudioView(QWidget):
    """Main Translation Studio: EPUB/TXT Drop, Chapter Checklist, Parameters, Telemetry, Live Stream."""

    book_loaded = pyqtSignal(object, list, object, object, str)  # state, chapters, src_path, out_path, title
    glossary_dirty = pyqtSignal()
    translation_finished = pyqtSignal()
    log_message = pyqtSignal(str, str)

    def __init__(
        self,
        config: dict[str, Any],
        llm_factory: Callable[[], Any],
        models_getter: Callable[[], dict[str, str]],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._llm_factory = llm_factory
        self._models_getter = models_getter
        self._theme = "light"

        self._source_path: Path | None = None
        self._work_dir: Path | None = None
        self._output_path: Path | None = None
        self._metadata = BookMetadata()
        self._chapters: list[ChapterDoc] = []
        self._state: WorkState | None = None
        self._total_jp_chars: int = 0

        self._load_worker: WorkerThread | None = None
        self._run_worker: WorkerThread | None = None
        self._run_start_ts: float = 0.0
        self._last_chars_done: int = 0
        self._last_chars_ts: float = 0.0
        self._ema_cps: float = 0.0
        self._bilingual_feed_lines: list[str] = []
        self._log_lines: list[str] = []
        self._populating_chapters = False

        # Coalesced ~80ms event dispatcher for zero-lag high-concurrency UI updates
        self._dispatcher = CoalescedDispatcher(interval_ms=80, max_buffer=512, parent=self)
        self._dispatcher.flushed.connect(self._on_coalesced_events)

        self._build_ui()

    # ------------------------------------------------------------------
    # UI Construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        container = QWidget()
        scroll.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(18, 12, 18, 14)
        root.setSpacing(8)

        # Top Header
        hdr = QHBoxLayout()
        hdr_col = QVBoxLayout()
        hdr_col.setSpacing(2)
        title_lbl = QLabel("翻译工作台 (Studio)")
        title_lbl.setProperty("role", "title")
        sub_lbl = QLabel("拖入日语 EPUB 或 TXT 整本小说，并发抽词 + 官方百科优先定名 + 极速高质量输出中文横排成品")
        sub_lbl.setProperty("role", "muted")
        sub_lbl.setWordWrap(True)
        hdr_col.addWidget(title_lbl)
        hdr_col.addWidget(sub_lbl)
        hdr.addLayout(hdr_col, 1)

        self.run_state_badge = PillBadge("空闲待命", "neutral")
        self.run_state_badge.setMinimumHeight(28)
        hdr.addWidget(self.run_state_badge)
        root.addLayout(hdr)

        # Book Drop & Metadata Card
        book_card = CardFrame()
        book_l = QVBoxLayout(book_card)
        book_l.setContentsMargins(12, 10, 12, 10)
        book_l.setSpacing(7)

        self.drop_zone = _BookDropZone()
        self.drop_zone.file_dropped.connect(self.load_book_path)
        dz_layout = QHBoxLayout(self.drop_zone)
        dz_layout.setContentsMargins(12, 8, 12, 8)
        dz_layout.setSpacing(10)

        dz_text_col = QVBoxLayout()
        dz_text_col.setSpacing(4)
        self.book_title_lbl = QLabel("将日语 EPUB / TXT 文件拖拽到此处，或点击右侧按钮选择")
        self.book_title_lbl.setProperty("role", "section")
        self.book_title_lbl.setWordWrap(True)
        self.book_meta_lbl = QLabel("支持纵排日文 EPUB（自动去假名注音 & 转中文横排）以及整本日文 TXT 自动分章")
        self.book_meta_lbl.setProperty("role", "muted")
        self.book_meta_lbl.setWordWrap(True)
        dz_text_col.addWidget(self.book_title_lbl)
        dz_text_col.addWidget(self.book_meta_lbl)
        dz_layout.addLayout(dz_text_col, 1)

        self.btn_pick_file = QPushButton("选择 EPUB / TXT")
        self.btn_pick_file.setProperty("variant", "primary")
        self.btn_pick_file.setMinimumHeight(34)
        self.btn_pick_file.clicked.connect(self._on_browse_input)
        dz_layout.addWidget(self.btn_pick_file)
        book_l.addWidget(self.drop_zone)

        path_grid = QGridLayout()
        path_grid.setHorizontalSpacing(10)
        path_grid.setVerticalSpacing(8)

        path_grid.addWidget(QLabel("输出文件:"), 0, 0)
        self.output_edit = QLineEdit()
        self.output_edit.setPlaceholderText("加载源文件后自动生成，如 book_zh.epub")
        self.output_edit.setMinimumHeight(30)
        self.btn_pick_output = QPushButton("浏览...")
        self.btn_pick_output.setMinimumHeight(30)
        self.btn_pick_output.clicked.connect(self._on_browse_output)
        path_grid.addWidget(self.output_edit, 0, 1)
        path_grid.addWidget(self.btn_pick_output, 0, 2)

        path_grid.addWidget(QLabel("工作目录:"), 1, 0)
        self.workdir_edit = QLineEdit()
        self.workdir_edit.setPlaceholderText("断点缓存与词表目录，如 work/<书名>")
        self.workdir_edit.setMinimumHeight(30)
        wd_btns = QHBoxLayout()
        wd_btns.setSpacing(6)
        self.btn_pick_workdir = QPushButton("选择...")
        self.btn_pick_workdir.setMinimumHeight(30)
        self.btn_pick_workdir.clicked.connect(self._on_browse_workdir)
        self.btn_open_workdir = QPushButton("打开目录")
        self.btn_open_workdir.setMinimumHeight(30)
        self.btn_open_workdir.clicked.connect(self._on_open_workdir)
        wd_btns.addWidget(self.btn_pick_workdir)
        wd_btns.addWidget(self.btn_open_workdir)
        path_grid.addWidget(self.workdir_edit, 1, 1)
        path_grid.addLayout(wd_btns, 1, 2)
        book_l.addLayout(path_grid)

        root.addWidget(book_card)

        # Middle Splitter: Left = Chapter Checklist + Parameters | Right = Telemetry + Live Feed
        mid_split = QSplitter(Qt.Orientation.Horizontal)
        mid_split.setChildrenCollapsible(False)

        # Left Panel: Chapters + Settings
        left_panel = QWidget()
        left_panel.setMinimumWidth(360)
        left_l = QVBoxLayout(left_panel)
        left_l.setContentsMargins(0, 0, 6, 0)
        left_l.setSpacing(8)

        # Chapter Checklist Card
        chap_card = CardFrame()
        chap_l = QVBoxLayout(chap_card)
        chap_l.setContentsMargins(12, 8, 12, 8)
        chap_l.setSpacing(6)
        chap_l.addWidget(make_section_header("章节清单与断点状态", "支持全书 / 范围 / 单章勾选"))

        mode_row = QHBoxLayout()
        mode_row.setSpacing(6)
        self._chap_mode_group = QButtonGroup(self)
        self._chap_mode_group.setExclusive(True)
        self.btn_sel_all = QPushButton("全选")
        self.btn_sel_range = QPushButton("范围")
        self.btn_sel_custom = QPushButton("自选")
        for idx_btn, (btn, checked) in enumerate([
            (self.btn_sel_all, True),
            (self.btn_sel_range, False),
            (self.btn_sel_custom, False),
        ]):
            btn.setCheckable(True)
            btn.setChecked(checked)
            btn.setProperty("chip", "true")
            btn.setMinimumHeight(28)
            self._chap_mode_group.addButton(btn, idx_btn)
            mode_row.addWidget(btn)
        self.btn_sel_all.clicked.connect(self._select_all_chapters)
        self.btn_sel_range.clicked.connect(lambda: self.range_edit.setFocus())
        self.btn_sel_none = QPushButton("清空")
        self.btn_sel_none.setMinimumHeight(28)
        self.btn_sel_none.clicked.connect(self._deselect_all_chapters)
        mode_row.addWidget(self.btn_sel_none)

        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText("1-5, 8")
        self.range_edit.setMinimumHeight(28)
        self.range_edit.setMaximumWidth(86)
        self.btn_apply_range = QPushButton("应用")
        self.btn_apply_range.setMinimumHeight(28)
        self.btn_apply_range.clicked.connect(self._apply_range_selection)
        mode_row.addWidget(self.range_edit)
        mode_row.addWidget(self.btn_apply_range)
        mode_row.addStretch(1)
        chap_l.addLayout(mode_row)

        self.chapter_table = QTableWidget(0, 4)
        self.chapter_table.setHorizontalHeaderLabels(["选", "章节", "字数", "断点状态"])
        self.chapter_table.verticalHeader().setVisible(False)
        self.chapter_table.verticalHeader().setDefaultSectionSize(32)
        self.chapter_table.setAlternatingRowColors(True)
        self.chapter_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.chapter_table.setMinimumHeight(140)
        self.chapter_table.setMaximumHeight(180)
        ch_hdr = self.chapter_table.horizontalHeader()
        ch_hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        ch_hdr.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        ch_hdr.setSectionResizeMode(2, QHeaderView.ResizeMode.Fixed)
        ch_hdr.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        self.chapter_table.setColumnWidth(0, 42)
        self.chapter_table.setColumnWidth(2, 72)
        self.chapter_table.setColumnWidth(3, 110)
        self.chapter_table.itemChanged.connect(self._on_chapter_checkbox_changed)
        chap_l.addWidget(self.chapter_table)

        self.chap_summary_lbl = QLabel("已选 0 章 · 0 日文字")
        self.chap_summary_lbl.setProperty("role", "muted")
        chap_l.addWidget(self.chap_summary_lbl)
        left_l.addWidget(chap_card)

        # Translation Options Card
        opts_card = CardFrame()
        opts_l = QVBoxLayout(opts_card)
        opts_l.setContentsMargins(12, 8, 12, 8)
        opts_l.setSpacing(6)
        opts_l.addWidget(make_section_header("翻译策略与文风参数"))

        opt_grid = QGridLayout()
        opt_grid.setHorizontalSpacing(10)
        opt_grid.setVerticalSpacing(6)

        opt_grid.addWidget(QLabel("翻译模式:"), 0, 0)
        self.mode_combo = QComboBox()
        self.mode_combo.setMinimumHeight(32)
        self.mode_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.mode_combo.setMinimumContentsLength(12)
        self.mode_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.mode_combo.addItem("极速高质 Turbo（并发抽词 + 官方联网 + 融合精译）", "turbo")
        self.mode_combo.addItem("三阶精译 Precision（初译 → 润色 → 忠实审校）", "precision")
        self.mode_combo.addItem("单阶极速 Fast（单通道融合直出 + 排版）", "fast")
        cur_mode = str(self._config.get("pipeline", {}).get("mode", "turbo"))
        self.mode_combo.setCurrentIndex(max(0, self.mode_combo.findData(cur_mode)))
        opt_grid.addWidget(self.mode_combo, 0, 1)

        opt_grid.addWidget(QLabel("文风预设:"), 1, 0)
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumHeight(32)
        self.preset_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.preset_combo.setMinimumContentsLength(12)
        self.preset_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        for pid, pinfo in STYLE_PRESETS.items():
            self.preset_combo.addItem(str(pinfo.get("name") or pid), pid)
        cur_preset = str(self._config.get("style", {}).get("active_preset", "lucid_grace"))
        self.preset_combo.setCurrentIndex(max(0, self.preset_combo.findData(cur_preset)))
        opt_grid.addWidget(self.preset_combo, 1, 1)

        opt_grid.addWidget(QLabel("终审策略:"), 2, 0)
        self.critic_combo = QComboBox()
        self.critic_combo.setMinimumHeight(32)
        self.critic_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.critic_combo.setMinimumContentsLength(12)
        self.critic_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.critic_combo.addItem("智能质检门控 Targeted（精准修翻译腔/假朋友）", "targeted")
        self.critic_combo.addItem("全段终审复核 All（最高质量，耗时略增）", "all")
        self.critic_combo.addItem("关闭终审 Off（极速直出）", "off")
        cur_critic = str(self._config.get("pipeline", {}).get("critic_mode", "targeted"))
        if not self._config.get("pipeline", {}).get("enable_critic", True):
            cur_critic = "off"
        self.critic_combo.setCurrentIndex(max(0, self.critic_combo.findData(cur_critic)))
        opt_grid.addWidget(self.critic_combo, 2, 1)

        opt_grid.addWidget(QLabel("并发线程:"), 3, 0)
        conc_row = QHBoxLayout()
        conc_row.setSpacing(10)
        self.conc_slider = QSlider(Qt.Orientation.Horizontal)
        self.conc_slider.setRange(1, 16)
        init_conc = int(self._config.get("pipeline", {}).get("concurrency", 6))
        self.conc_slider.setValue(max(1, min(16, init_conc)))
        self.conc_spin = QSpinBox()
        self.conc_spin.setRange(1, 16)
        self.conc_spin.setValue(self.conc_slider.value())
        self.conc_spin.setSuffix(" 并发")
        self.conc_spin.setMinimumHeight(30)
        self.conc_slider.valueChanged.connect(self.conc_spin.setValue)
        self.conc_spin.valueChanged.connect(self.conc_slider.setValue)
        conc_row.addWidget(self.conc_slider, 1)
        conc_row.addWidget(self.conc_spin)
        opt_grid.addLayout(conc_row, 3, 1)
        opts_l.addLayout(opt_grid)

        toggles_grid = QGridLayout()
        toggles_grid.setSpacing(6)
        epub_cfg = self._config.get("epub") or {}
        pipe_cfg = self._config.get("pipeline") or {}
        self.chk_bilingual = QCheckBox("双语对照排版（保留原文）")
        self.chk_bilingual.setChecked(bool(epub_cfg.get("bilingual", False)))
        self.chk_horizontal = QCheckBox("日版竖排自动转中文横排")
        self.chk_horizontal.setChecked(bool(epub_cfg.get("force_horizontal", True)))
        self.chk_web_lore = QCheckBox("优先联网检索官方人名/物品设定")
        self.chk_web_lore.setChecked(bool(pipe_cfg.get("enable_web_lore_search", True)))
        self.chk_strip_ruby = QCheckBox("剥离假名注音 (<ruby>/<rt>)")
        self.chk_strip_ruby.setChecked(bool(epub_cfg.get("strip_furigana", True)))
        self.chk_chapter_summary = QCheckBox("跨章连贯摘要")
        self.chk_chapter_summary.setChecked(bool(pipe_cfg.get("enable_chapter_summary", True)))
        self.chk_parallel_continuity = QCheckBox("多章并行连贯（携全书骨架提速）")
        self.chk_parallel_continuity.setChecked(bool(pipe_cfg.get("parallel_chapter_continuity", False)))
        toggles_grid.addWidget(self.chk_bilingual, 0, 0)
        toggles_grid.addWidget(self.chk_horizontal, 0, 1)
        toggles_grid.addWidget(self.chk_web_lore, 1, 0)
        toggles_grid.addWidget(self.chk_strip_ruby, 1, 1)
        toggles_grid.addWidget(self.chk_chapter_summary, 2, 0)
        toggles_grid.addWidget(self.chk_parallel_continuity, 2, 1)
        opts_l.addLayout(toggles_grid)

        opts_l.addWidget(QLabel("自定义附加文风 / 译法要求（可选）:"))
        self.custom_notes_edit = QPlainTextEdit()
        self.custom_notes_edit.setPlaceholderText("例如：全书保持清澄灵气的短句节奏；技能名保留中二仪式感；人物自称统一贴合性格...")
        self.custom_notes_edit.setPlainText(str(self._config.get("style", {}).get("custom_principles", "") or ""))
        self.custom_notes_edit.setMaximumHeight(46)
        opts_l.addWidget(self.custom_notes_edit)

        left_l.addWidget(opts_card)
        mid_split.addWidget(left_panel)

        # Right Panel: Control Bar + Telemetry + Live Bilingual Preview
        right_panel = QWidget()
        right_panel.setMinimumWidth(360)
        right_l = QVBoxLayout(right_panel)
        right_l.setContentsMargins(6, 0, 0, 0)
        right_l.setSpacing(10)

        # Control & Telemetry Card
        exec_card = CardFrame()
        exec_l = QVBoxLayout(exec_card)
        exec_l.setContentsMargins(12, 10, 12, 10)
        exec_l.setSpacing(9)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.btn_start = QPushButton("开始翻译")
        self.btn_start.setProperty("variant", "primary")
        self.btn_start.setMinimumHeight(34)
        self.btn_start.clicked.connect(lambda: self._start_pipeline(extract_only=False))

        self.btn_extract_only = QPushButton("仅抽词")
        self.btn_extract_only.setMinimumHeight(34)
        self.btn_extract_only.clicked.connect(self.start_extract_only)

        self.btn_pause = QPushButton("暂停")
        self.btn_pause.setMinimumHeight(34)
        self.btn_pause.setEnabled(False)
        self.btn_pause.clicked.connect(self._on_pause_clicked)

        self.btn_resume = QPushButton("继续")
        self.btn_resume.setProperty("variant", "success")
        self.btn_resume.setMinimumHeight(34)
        self.btn_resume.setEnabled(False)
        self.btn_resume.clicked.connect(self._on_resume_clicked)

        self.btn_stop = QPushButton("停止")
        self.btn_stop.setProperty("variant", "danger")
        self.btn_stop.setMinimumHeight(34)
        self.btn_stop.setEnabled(False)
        self.btn_stop.clicked.connect(self._on_stop_clicked)

        for b in (self.btn_start, self.btn_extract_only, self.btn_pause, self.btn_resume, self.btn_stop):
            b.setMinimumWidth(0)
            btn_row.addWidget(b, 1)
        exec_l.addLayout(btn_row)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p% · 等待任务开始")
        exec_l.addWidget(self.progress_bar)

        # 4 Telemetry Cards (2x2 or compact 4-col grid with zero overflow)
        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(6)
        self.lbl_speed, box_speed = self._make_metric_box("0.0 字/秒", "实时速率")
        self.lbl_eta, box_eta = self._make_metric_box("--:--", "预计 ETA")
        self.lbl_threads, box_threads = self._make_metric_box("0 / 6", "并发线程")
        self.lbl_tokens, box_tokens = self._make_metric_box("0", "Token 消耗")
        for b in (box_speed, box_eta, box_threads, box_tokens):
            b.setMinimumWidth(0)
            metrics_row.addWidget(b, 1)
        exec_l.addLayout(metrics_row)

        self.stage_status_lbl = QLabel("就绪：载入书目并配置 API 后即可开始整本翻译")
        self.stage_status_lbl.setProperty("role", "muted")
        self.stage_status_lbl.setWordWrap(True)
        exec_l.addWidget(self.stage_status_lbl)
        right_l.addWidget(exec_card)

        # Live Bilingual Stream Card
        feed_card = CardFrame()
        feed_l = QVBoxLayout(feed_card)
        feed_l.setContentsMargins(12, 10, 12, 10)
        feed_l.setSpacing(8)
        feed_hdr = QHBoxLayout()
        feed_hdr.addWidget(make_section_header("实时双语译文预览流", "80ms 合并节流刷新，高并发绝不卡顿"), 1)
        self.btn_clear_feed = QPushButton("清空")
        self.btn_clear_feed.setMinimumHeight(28)
        self.btn_clear_feed.clicked.connect(self._clear_bilingual_feed)
        feed_hdr.addWidget(self.btn_clear_feed)
        feed_l.addLayout(feed_hdr)

        self.bilingual_feed = QTextEdit()
        self.bilingual_feed.setReadOnly(True)
        self.bilingual_feed.setMinimumHeight(240)
        self.bilingual_feed.setPlaceholderText("翻译进行时，此处将实时滚动展示刚出炉的日文原文与中文译文对照片段...")
        feed_l.addWidget(self.bilingual_feed, 1)
        right_l.addWidget(feed_card, 1)

        mid_split.addWidget(right_panel)
        mid_split.setSizes([470, 520])
        root.addWidget(mid_split, 1)

        # Collapsible Log Panel
        log_card = CardFrame()
        log_l = QVBoxLayout(log_card)
        log_l.setContentsMargins(14, 10, 14, 10)
        log_l.setSpacing(6)
        log_bar = QHBoxLayout()
        self.btn_toggle_log = QPushButton("▾ 运行日志 (已收起，点击展开)")
        self.btn_toggle_log.setProperty("variant", "ghost")
        self.btn_toggle_log.setCheckable(True)
        self.btn_toggle_log.setChecked(False)
        self.btn_toggle_log.toggled.connect(self._on_toggle_log_panel)
        log_bar.addWidget(self.btn_toggle_log)
        log_bar.addStretch(1)
        log_l.addLayout(log_bar)

        self.log_viewer = QPlainTextEdit()
        self.log_viewer.setProperty("role", "log")
        self.log_viewer.setReadOnly(True)
        self.log_viewer.setMaximumHeight(160)
        self.log_viewer.setVisible(False)
        log_l.addWidget(self.log_viewer)
        root.addWidget(log_card)

    def _make_metric_box(self, initial: str, caption: str) -> tuple[QLabel, QFrame]:
        box = QFrame()
        box.setProperty("card", "true")
        l = QVBoxLayout(box)
        l.setContentsMargins(10, 8, 10, 8)
        l.setSpacing(2)
        val_lbl = QLabel(initial)
        val_lbl.setProperty("role", "metric-value")
        val_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        cap_lbl = QLabel(caption)
        cap_lbl.setProperty("role", "metric-label")
        cap_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        l.addWidget(val_lbl)
        l.addWidget(cap_lbl)
        return val_lbl, box

    # ------------------------------------------------------------------
    # Book Loading (Async QThread)
    # ------------------------------------------------------------------

    def _on_browse_input(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "选择日语轻小说 EPUB 或 TXT 文件",
            str(Path.cwd()),
            "轻小说文件 (*.epub *.txt);;EPUB (*.epub);;TXT (*.txt)",
        )
        if path_str:
            self.load_book_path(path_str)

    def _on_browse_output(self) -> None:
        cur = self.output_edit.text().strip() or str(Path.cwd() / "output_zh.epub")
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "选择输出文件路径",
            cur,
            "EPUB (*.epub);;TXT (*.txt)",
        )
        if path_str:
            self.output_edit.setText(path_str)
            self._output_path = Path(path_str)

    def _on_browse_workdir(self) -> None:
        dir_str = QFileDialog.getExistingDirectory(self, "选择工作目录", str(Path.cwd()))
        if dir_str:
            candidate = WorkState(dir_str)
            if self._source_path and self._chapters:
                try:
                    candidate.bind_source(self._source_path, self.chk_strip_ruby.isChecked())
                except (OSError, ValueError) as exc:
                    QMessageBox.warning(self, "工作目录与原书不匹配", str(exc))
                    return
            self.workdir_edit.setText(dir_str)
            self._work_dir = Path(dir_str)
            if self._chapters:
                self._state = candidate
                self._populate_chapter_table()
                self.book_loaded.emit(
                    self._state,
                    self._chapters,
                    self._source_path,
                    self._output_path,
                    self._metadata.title or (self._source_path.stem if self._source_path else ""),
                )

    def _on_open_workdir(self) -> None:
        wd = Path(self.workdir_edit.text().strip()) if self.workdir_edit.text().strip() else self._work_dir
        if wd and wd.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(wd)))

    def load_book_path(self, path_str: str) -> None:
        src_path = Path(path_str)
        if not src_path.is_file():
            QMessageBox.warning(self, "文件不存在", f"找不到文件：{src_path}")
            return
        if self._load_worker is not None and self._load_worker.isRunning():
            return

        self._source_path = src_path
        slug = _slugify_book_name(src_path)
        work_dir = src_path.parent / "work" / slug
        ext = ".txt" if src_path.suffix.lower() == ".txt" else ".epub"
        out_path = src_path.parent / f"{src_path.stem}_zh{ext}"

        self._work_dir = work_dir
        self._output_path = out_path
        self.workdir_edit.setText(str(work_dir))
        self.output_edit.setText(str(out_path))

        strip_ruby = self.chk_strip_ruby.isChecked()
        self.book_title_lbl.setText(f"正在解析 {src_path.name} ...")
        self.book_meta_lbl.setText("正在后台读取章节与字数统计，请稍候...")
        self.btn_pick_file.setEnabled(False)

        def task(_ctx: WorkerContext) -> dict[str, Any]:
            state = WorkState(work_dir)
            state.bind_source(src_path, strip_ruby)
            chapters: list[ChapterDoc] = []
            if src_path.suffix.lower() == ".txt":
                chapters = [c for c in parse_txt_book(src_path, work_dir=work_dir) if c.paragraphs]
                for i, c in enumerate(chapters, 1):
                    c.index = i
                meta = BookMetadata(title=src_path.stem, author="未知作者", language="ja")
            else:
                extract_dir = work_dir / "epub_preview"
                unpack_epub(src_path, extract_dir)
                opf_path, spine_items = get_spine_html_paths(extract_dir)
                meta = get_book_metadata(opf_path, extract_dir)
                for _seq, (href, abs_path) in enumerate(spine_items, 1):
                    ch = parse_chapter(len(chapters) + 1, href, abs_path, strip_furigana=strip_ruby)
                    if ch.paragraphs:
                        chapters.append(ch)
            state.set_chapter_order([c.href for c in chapters])
            if meta.title:
                state.set_book_meta(title=meta.title, author=meta.author, language=meta.language)
            total_chars = sum(sum(len(p.text) for p in ch.paragraphs) for ch in chapters)
            return {
                "state": state,
                "meta": meta,
                "chapters": chapters,
                "total_chars": total_chars,
            }

        worker = WorkerThread(task, self)
        worker.finished_result.connect(self._on_book_loaded)
        worker.failed.connect(self._on_book_load_failed)
        self._load_worker = worker
        worker.start()

    def _on_book_loaded(self, data: dict[str, Any]) -> None:
        self.btn_pick_file.setEnabled(True)
        self._state = data["state"]
        self._metadata = data["meta"]
        self._chapters = data["chapters"]
        self._total_jp_chars = int(data["total_chars"])

        title = self._metadata.title or (self._source_path.stem if self._source_path else "未命名书目")
        author = self._metadata.author or "未知作者"
        lang = self._metadata.language or "ja"
        self.book_title_lbl.setText(f"《{title}》  ({self._source_path.name if self._source_path else ''})")
        self.book_meta_lbl.setText(
            f"作者：{author} · 语言：{lang} · 共 {len(self._chapters)} 章 · 日文总字数：{self._total_jp_chars:,} 字"
        )
        self._populate_chapter_table()
        self.append_log("info", f"已载入《{title}》，共 {len(self._chapters)} 章 / {self._total_jp_chars:,} 字")
        self.book_loaded.emit(self._state, self._chapters, self._source_path, self._output_path, title)

    def _on_book_load_failed(self, err: str) -> None:
        self.btn_pick_file.setEnabled(True)
        self.book_title_lbl.setText("书目解析失败，请重新选择文件")
        self.book_meta_lbl.setText(err)
        self.append_log("error", f"载入书目失败: {err}")
        QMessageBox.warning(self, "解析失败", err)

    # ------------------------------------------------------------------
    # Chapter Checklist
    # ------------------------------------------------------------------

    def _populate_chapter_table(self) -> None:
        self._populating_chapters = True
        try:
            self.chapter_table.setRowCount(len(self._chapters))
            for r, ch in enumerate(self._chapters):
                self.chapter_table.setRowHeight(r, 32)
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                chk_item.setCheckState(Qt.CheckState.Checked)
                chk_item.setData(Qt.ItemDataRole.UserRole, ch.index)
                self.chapter_table.setItem(r, 0, chk_item)

                title = ch.title or ch.href
                name_item = QTableWidgetItem(f"[{ch.index}] {title}")
                name_item.setFlags(name_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                name_item.setToolTip(ch.href)
                self.chapter_table.setItem(r, 1, name_item)

                ch_chars = sum(len(p.text) for p in ch.paragraphs)
                cnt_item = QTableWidgetItem(f"{ch_chars:,} 字")
                cnt_item.setFlags(cnt_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                cnt_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.chapter_table.setItem(r, 2, cnt_item)

                status_text = self._compute_chapter_checkpoint_status(ch)
                st_item = QTableWidgetItem(status_text)
                st_item.setFlags(st_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.chapter_table.setItem(r, 3, st_item)
        finally:
            self._populating_chapters = False
        self._update_selected_summary()

    def _compute_chapter_checkpoint_status(self, ch: ChapterDoc) -> str:
        if not ch.paragraphs:
            return "无正文"
        if self._state is None:
            return "未开始"
        cache = self._state.load_chapter_cache(ch.href)
        done = sum(1 for p in ch.paragraphs if (cache.get(p.pid) or {}).get("final"))
        total = len(ch.paragraphs)
        if done == 0:
            return "未开始"
        if done >= total:
            return f"已完成 ({done}/{total})"
        return f"断点 {done}/{total}"

    def _refresh_checkpoint_column(self) -> None:
        self._populating_chapters = True
        try:
            for r, ch in enumerate(self._chapters):
                if r < self.chapter_table.rowCount() and self.chapter_table.item(r, 3):
                    self.chapter_table.item(r, 3).setText(self._compute_chapter_checkpoint_status(ch))
        finally:
            self._populating_chapters = False

    def _select_all_chapters(self) -> None:
        self._populating_chapters = True
        try:
            for r in range(self.chapter_table.rowCount()):
                item = self.chapter_table.item(r, 0)
                if item:
                    item.setCheckState(Qt.CheckState.Checked)
        finally:
            self._populating_chapters = False
        self._update_selected_summary()

    def _deselect_all_chapters(self) -> None:
        self._populating_chapters = True
        try:
            for r in range(self.chapter_table.rowCount()):
                item = self.chapter_table.item(r, 0)
                if item:
                    item.setCheckState(Qt.CheckState.Unchecked)
        finally:
            self._populating_chapters = False
        self.btn_sel_custom.setChecked(True)
        self._update_selected_summary()

    def _apply_range_selection(self) -> None:
        if not self._chapters:
            return
        indices = parse_chapter_range_text(self.range_edit.text(), len(self._chapters))
        if not indices:
            QMessageBox.information(self, "范围格式提示", "请输入有效的章节序号范围，如：1-5 或 1, 3, 6-8")
            return
        self.btn_sel_range.setChecked(True)
        self._populating_chapters = True
        try:
            for r, ch in enumerate(self._chapters):
                item = self.chapter_table.item(r, 0)
                if item:
                    item.setCheckState(
                        Qt.CheckState.Checked if ch.index in indices else Qt.CheckState.Unchecked
                    )
        finally:
            self._populating_chapters = False
        self._update_selected_summary()

    def _on_chapter_checkbox_changed(self, item: QTableWidgetItem) -> None:
        if self._populating_chapters or item.column() != 0:
            return
        self.btn_sel_custom.setChecked(True)
        self._update_selected_summary()

    def _selected_chapter_indices(self) -> list[int]:
        indices: list[int] = []
        for r in range(self.chapter_table.rowCount()):
            item = self.chapter_table.item(r, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                idx = item.data(Qt.ItemDataRole.UserRole)
                if idx is not None:
                    indices.append(int(idx))
        return indices

    def _update_selected_summary(self) -> None:
        sel = set(self._selected_chapter_indices())
        chars = sum(
            sum(len(p.text) for p in ch.paragraphs)
            for ch in self._chapters
            if ch.index in sel
        )
        self.chap_summary_lbl.setText(f"已选 {len(sel)}/{len(self._chapters)} 章 · {chars:,} 日文字")

    # ------------------------------------------------------------------
    # Translation Pipeline Execution + 80ms Coalesced Telemetry
    # ------------------------------------------------------------------

    def start_extract_only(self) -> None:
        self._start_pipeline(extract_only=True)

    def _collect_run_config(self) -> dict[str, Any]:
        critic_mode = str(self.critic_combo.currentData() or "targeted")
        cfg = {
            **self._config,
            "pipeline": {
                **(self._config.get("pipeline") or {}),
                "mode": str(self.mode_combo.currentData() or "turbo"),
                "concurrency": int(self.conc_spin.value()),
                "enable_web_lore_search": self.chk_web_lore.isChecked(),
                "enable_chapter_summary": self.chk_chapter_summary.isChecked(),
                "parallel_chapter_continuity": self.chk_parallel_continuity.isChecked(),
                "critic_mode": critic_mode,
                "enable_critic": critic_mode != "off",
            },
            "epub": {
                **(self._config.get("epub") or {}),
                "bilingual": self.chk_bilingual.isChecked(),
                "force_horizontal": self.chk_horizontal.isChecked(),
                "strip_furigana": self.chk_strip_ruby.isChecked(),
            },
            "style": {
                **(self._config.get("style") or {}),
                "active_preset": str(self.preset_combo.currentData() or "lucid_grace"),
                "custom_principles": self.custom_notes_edit.toPlainText().strip(),
            },
        }
        return cfg

    def _start_pipeline(self, extract_only: bool = False) -> None:
        if self._source_path is None or not self._chapters:
            QMessageBox.information(self, "提示", "请先拖入或选择要翻译的 EPUB / TXT 文件。")
            return
        if self._run_worker is not None and self._run_worker.isRunning():
            return

        selected_indices = self._selected_chapter_indices()
        if not selected_indices:
            QMessageBox.information(self, "提示", "请至少勾选一个章节。")
            return

        work_dir = Path(self.workdir_edit.text().strip()) if self.workdir_edit.text().strip() else self._work_dir
        out_path = Path(self.output_edit.text().strip()) if self.output_edit.text().strip() else self._output_path
        if work_dir is None:
            work_dir = self._source_path.parent / "work" / _slugify_book_name(self._source_path)
        self._work_dir = work_dir
        self._output_path = out_path

        run_cfg = self._collect_run_config()
        models = self._models_getter()
        src_path = self._source_path
        chapters_sel = selected_indices
        mode_str = run_cfg["pipeline"]["mode"]
        concurrency = run_cfg["pipeline"]["concurrency"]

        self._run_start_ts = time.perf_counter()
        self._last_chars_done = 0
        self._last_chars_ts = self._run_start_ts
        self._ema_cps = 0.0

        self._set_running_ui(True, extract_only=extract_only)
        self.lbl_threads.setText(f"0 / {concurrency}")
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("0% · 正在初始化并发流水线...")
        self.stage_status_lbl.setText(
            "正在抽取全书角色与术语表..." if extract_only else f"已启动 [{mode_str}] 模式（{concurrency} 并发）..."
        )
        self._dispatcher.start()

        def task(ctx: WorkerContext) -> dict[str, Any]:
            from sumiwataru.pipeline import TranslationRunner

            llm = self._llm_factory()
            try:
                def on_event(ev: Any) -> None:
                    self._dispatcher.push(ev)

                runner = TranslationRunner(
                    cfg=run_cfg,
                    llm=llm,
                    models=models,
                    progress_cb=on_event,
                    stop_event=ctx.stop_event,
                    pause_event=ctx.pause_event,
                )
                result_obj = runner.run(
                    input_path=src_path,
                    output_path=out_path,
                    work_dir=work_dir,
                    selected_chapters=chapters_sel,
                    extract_only=extract_only,
                )
                return result_obj.to_dict() if hasattr(result_obj, "to_dict") else dict(result_obj)
            finally:
                if hasattr(llm, "close"):
                    llm.close()

        worker = WorkerThread(task, self)
        worker.finished_result.connect(lambda res: self._on_run_finished(res, extract_only=extract_only))
        worker.failed.connect(self._on_run_failed)
        self._run_worker = worker
        worker.start()

    def _set_running_ui(self, running: bool, extract_only: bool = False) -> None:
        self.btn_start.setEnabled(not running)
        self.btn_extract_only.setEnabled(not running)
        self.btn_pick_file.setEnabled(not running)
        self.btn_pause.setEnabled(running)
        self.btn_resume.setEnabled(False)
        self.btn_stop.setEnabled(running)
        if running:
            self.run_state_badge.setText("抽词中..." if extract_only else "翻译运行中")
            self.run_state_badge.apply_tone("info", self._theme)

    def _on_pause_clicked(self) -> None:
        if self._run_worker is not None and self._run_worker.isRunning():
            self._run_worker.request_pause()
            self.btn_pause.setEnabled(False)
            self.btn_resume.setEnabled(True)
            self.run_state_badge.setText("已暂停")
            self.run_state_badge.apply_tone("warning", self._theme)
            self.append_log("warning", "任务已暂停（等待当前正在请求的片段完成后挂起）")

    def _on_resume_clicked(self) -> None:
        if self._run_worker is not None and self._run_worker.isRunning():
            self._run_worker.request_resume()
            self.btn_pause.setEnabled(True)
            self.btn_resume.setEnabled(False)
            self.run_state_badge.setText("翻译运行中")
            self.run_state_badge.apply_tone("info", self._theme)
            self.append_log("info", "已恢复并发翻译")

    def _on_stop_clicked(self) -> None:
        if self._run_worker is not None and self._run_worker.isRunning():
            self._run_worker.request_stop()
            self.btn_stop.setEnabled(False)
            self.run_state_badge.setText("正在停止...")
            self.run_state_badge.apply_tone("warning", self._theme)
            self.append_log("warning", "已发出停止信号，断点进度已安全落盘")

    def _on_coalesced_events(self, batch: list[Any]) -> None:
        """Apply a coalesced batch of TranslationEvent items at <= 12.5 Hz (80ms)."""
        if not batch:
            return

        latest_telemetry: dict[str, Any] | None = None
        new_samples: list[tuple[str, str, str]] = []
        new_logs: list[tuple[str, str]] = []
        glossary_changed = False

        for ev in batch:
            d = asdict(ev) if is_dataclass(ev) else (ev if isinstance(ev, dict) else vars(ev))
            kind = str(d.get("kind") or "info")
            msg = str(d.get("message") or "")
            if msg:
                new_logs.append((kind, msg))
            if kind in ("glossary", "lore", "extract"):
                glossary_changed = True
            if d.get("total_chunks") or d.get("total_chars") or d.get("completed_chunks"):
                latest_telemetry = d
            s_jp = str(d.get("sample_jp") or "").strip()
            s_zh = str(d.get("sample_zh") or "").strip()
            if s_jp or s_zh:
                ch_href = str(d.get("chapter_href") or "")
                new_samples.append((ch_href, s_jp, s_zh))

        if latest_telemetry is not None:
            done_chunks = int(latest_telemetry.get("completed_chunks") or 0)
            total_chunks = int(latest_telemetry.get("total_chunks") or 0)
            chars_done = int(latest_telemetry.get("chars_done") or 0)
            total_chars = int(latest_telemetry.get("total_chars") or 0)
            p_tok = int(latest_telemetry.get("prompt_tokens") or 0)
            c_tok = int(latest_telemetry.get("completion_tokens") or 0)
            active_w = int(latest_telemetry.get("active_workers") or 0)
            ch_idx = int(latest_telemetry.get("chapter_index") or 0)
            tot_ch = int(latest_telemetry.get("total_chapters") or len(self._chapters))

            pct = 0
            if total_chars > 0:
                pct = min(100, int(round(100.0 * chars_done / total_chars)))
            elif total_chunks > 0:
                pct = min(100, int(round(100.0 * done_chunks / total_chunks)))
            self.progress_bar.setValue(pct)
            self.progress_bar.setFormat(
                f"{pct}% · 块 {done_chunks}/{total_chunks} · 章 {ch_idx}/{tot_ch}"
            )

            now = time.perf_counter()
            dt = max(now - self._last_chars_ts, 0.001)
            elapsed = max(now - self._run_start_ts, 0.001)
            inst_cps = max(0.0, (chars_done - self._last_chars_done) / dt) if chars_done > self._last_chars_done else (chars_done / elapsed)
            self._ema_cps = inst_cps if self._ema_cps <= 0 else (0.35 * inst_cps + 0.65 * self._ema_cps)
            self._last_chars_done = chars_done
            self._last_chars_ts = now

            avg_cps = chars_done / elapsed if chars_done > 0 else self._ema_cps
            disp_cps = max(self._ema_cps, avg_cps)
            self.lbl_speed.setText(f"{disp_cps:.1f} 字/秒")

            if disp_cps > 0.5 and total_chars > chars_done:
                rem_sec = int((total_chars - chars_done) / disp_cps)
                mins, secs = divmod(rem_sec, 60)
                hrs, mins = divmod(mins, 60)
                self.lbl_eta.setText(f"{hrs:02d}:{mins:02d}:{secs:02d}" if hrs else f"{mins:02d}:{secs:02d}")
            elif total_chars > 0 and chars_done >= total_chars:
                self.lbl_eta.setText("00:00")

            self.lbl_threads.setText(f"{active_w} / {self.conc_spin.value()}")
            total_tok = p_tok + c_tok
            self.lbl_tokens.setText(f"{total_tok:,}")
            self.lbl_tokens.setToolTip(f"Prompt: {p_tok:,} | Completion: {c_tok:,}")
            if latest_telemetry.get("message"):
                self.stage_status_lbl.setText(str(latest_telemetry["message"]))

        if new_samples:
            # Cap live bilingual feed at last 60 blocks to guarantee constant O(1) paint cost
            for ch_href, s_jp, s_zh in new_samples[-6:]:
                block = (
                    f"<div style='margin-bottom:8px; padding-bottom:6px; border-bottom:1px solid #cbd5e1;'>"
                    f"<span style='color:#64748b; font-size:11px;'>[{ch_href}]</span><br/>"
                    f"<span style='color:#475569;'>日：{self._escape_html(s_jp[:220])}</span><br/>"
                    f"<span style='font-weight:600;'>中：{self._escape_html(s_zh[:260])}</span>"
                    f"</div>"
                )
                self._bilingual_feed_lines.append(block)
            if len(self._bilingual_feed_lines) > 60:
                self._bilingual_feed_lines = self._bilingual_feed_lines[-60:]
            self.bilingual_feed.setHtml("".join(self._bilingual_feed_lines))
            sb = self.bilingual_feed.verticalScrollBar()
            sb.setValue(sb.maximum())

        for level, msg in new_logs[-20:]:
            self.append_log(level, msg)

        if glossary_changed:
            self.glossary_dirty.emit()

    @staticmethod
    def _escape_html(text: str) -> str:
        return (
            text.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace("\n", "<br/>")
        )

    def _on_run_finished(self, result: Any, extract_only: bool = False) -> None:
        self._dispatcher.stop()
        self._set_running_ui(False)
        self._refresh_checkpoint_column()

        res = result if isinstance(result, dict) else {}
        stopped = bool(res.get("stopped", False))
        if stopped:
            self.run_state_badge.setText("已停止 (断点已保存)")
            self.run_state_badge.apply_tone("warning", self._theme)
            self.stage_status_lbl.setText("任务已停止，下次运行将自动从断点续传。")
        else:
            self.progress_bar.setValue(100)
            self.run_state_badge.setText("抽词完成" if extract_only else "翻译完成")
            self.run_state_badge.apply_tone("success", self._theme)
            out_p = res.get("output_path") or str(self._output_path or "")
            qa_cnt = res.get("qa_issue_count", 0)
            if extract_only:
                self.stage_status_lbl.setText("全书词表抽取与官方设定核查完成！请前往「词表与联网设定」查看。")
            else:
                self.stage_status_lbl.setText(f"整本翻译完成！输出：{out_p} · QA 告警 {qa_cnt} 项")
                self.append_log("info", f"翻译完成: {out_p} (QA告警: {qa_cnt})")

        self.glossary_dirty.emit()
        self.translation_finished.emit()

    def _on_run_failed(self, err: str) -> None:
        self._dispatcher.stop()
        self._set_running_ui(False)
        self._refresh_checkpoint_column()
        self.run_state_badge.setText("运行异常")
        self.run_state_badge.apply_tone("danger", self._theme)
        self.stage_status_lbl.setText(f"执行出错：{err}")
        self.append_log("error", f"流水线异常: {err}")
        QMessageBox.warning(self, "运行异常", err)

    # ------------------------------------------------------------------
    # Feed / Log Helpers
    # ------------------------------------------------------------------

    def _clear_bilingual_feed(self) -> None:
        self._bilingual_feed_lines.clear()
        self.bilingual_feed.clear()

    def _on_toggle_log_panel(self, expanded: bool) -> None:
        self.log_viewer.setVisible(expanded)
        self.btn_toggle_log.setText(
            "▴ 运行日志 (点击收起)" if expanded else "▾ 运行日志 (已收起，点击展开)"
        )

    def append_log(self, level: str, message: str) -> None:
        ts = time.strftime("%H:%M:%S")
        tag = level.upper()[:5]
        self._log_lines.append(f"[{ts}] [{tag}] {message}")
        if len(self._log_lines) > 500:
            self._log_lines = self._log_lines[-500:]
        self.log_viewer.setPlainText("\n".join(self._log_lines))
        sb = self.log_viewer.verticalScrollBar()
        sb.setValue(sb.maximum())

    def apply_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.run_state_badge.apply_tone("neutral", theme_name)
