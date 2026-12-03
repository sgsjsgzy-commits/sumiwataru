from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Callable

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from sumiwataru.gui import (
    CardFrame,
    PillBadge,
    WorkerContext,
    WorkerThread,
    make_section_header,
)
from sumiwataru.lore_search import LoreResult, LoreSearcher
from sumiwataru.state import WorkState


OFFICIAL_SOURCES = {"official_web", "official_search", "official"}


def _badge_for_entry(info: dict[str, Any]) -> tuple[str, str]:
    """Return (label, tone) for a character or term entry."""
    if info.get("locked"):
        if str(info.get("source") or "") in OFFICIAL_SOURCES:
            return "官方·锁定", "teal"
        return "人工锁定", "purple"
    src = str(info.get("source") or "ai").lower()
    if src in OFFICIAL_SOURCES:
        return "官方检索", "success"
    if src == "user":
        return "人工设定", "purple"
    if str(info.get("confidence") or "").lower() == "uncertain":
        return "AI待核验", "warning"
    return "AI自译", "info"


class _AddEntryDialog(QDialog):
    """Modal dialog for adding a new character or term to the glossary."""

    def __init__(self, kind: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._kind = kind
        self.setWindowTitle("添加角色词条" if kind == "character" else "添加术语/物品词条")
        self.setMinimumWidth(420)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(10)

        self.jp_edit = QLineEdit()
        self.jp_edit.setPlaceholderText("例如：エミリア" if kind == "character" else "例如：魔法障壁")
        self.zh_edit = QLineEdit()
        self.zh_edit.setPlaceholderText("例如：爱蜜莉雅" if kind == "character" else "例如：魔法屏障")
        form.addRow("日文原词 *:", self.jp_edit)
        form.addRow("中文译名 *:", self.zh_edit)

        if kind == "character":
            self.attr_edit = QLineEdit()
            self.attr_edit.setPlaceholderText("性别 / 自称 / 说话口吻，例如：女 / 私 / 温柔礼貌")
            form.addRow("人设属性:", self.attr_edit)
        else:
            self.cat_combo = QComboBox()
            self.cat_combo.setEditable(True)
            self.cat_combo.addItems(["item", "skill", "place", "org", "title", "magic", "term"])
            form.addRow("类别 (Category):", self.cat_combo)

        self.notes_edit = QLineEdit()
        self.notes_edit.setPlaceholderText("补充说明或称呼备注（可选）")
        form.addRow("备注:", self.notes_edit)

        self.lock_chk = QCheckBox("人工锁定（不被后续 AI 抽词覆盖）")
        self.lock_chk.setChecked(True)
        form.addRow("", self.lock_chk)

        layout.addLayout(form)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_values(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "jp": self.jp_edit.text().strip(),
            "zh_name": self.zh_edit.text().strip(),
            "notes": self.notes_edit.text().strip(),
            "locked": self.lock_chk.isChecked(),
            "source": "user",
            "confidence": "high",
        }
        if self._kind == "character":
            data["attr"] = self.attr_edit.text().strip()
        else:
            data["category"] = self.cat_combo.currentText().strip() or "term"
        return data


class GlossaryView(QWidget):
    """Dual-table Character & Term/Item Glossary + Official Web Lore Workbench."""

    extract_requested = pyqtSignal()
    glossary_updated = pyqtSignal()
    log_message = pyqtSignal(str, str)

    def __init__(
        self,
        config: dict[str, Any],
        llm_factory: Callable[[], Any] | None = None,
        models_getter: Callable[[], dict[str, str]] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._llm_factory = llm_factory
        self._models_getter = models_getter
        self._theme = "light"
        self._state: WorkState | None = None
        self._book_title: str = ""
        self._last_glossary_mtime_ns: int = -1
        self._populating = False
        self._lore_worker: WorkerThread | None = None
        self._badges: list[PillBadge] = []

        self._build_ui()

    # ------------------------------------------------------------------
    # UI Setup
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        # Header
        hdr = QHBoxLayout()
        hdr_col = QVBoxLayout()
        hdr_col.setSpacing(3)
        title_lbl = QLabel("词表与官方设定联网工作台")
        title_lbl.setProperty("role", "title")
        sub_lbl = QLabel("优先联网检索 Bangumi / 维基百科 / 萌娘百科 官方中文译名，支持人工锁定与 CSV/JSON 导入导出")
        sub_lbl.setProperty("role", "muted")
        sub_lbl.setWordWrap(True)
        hdr_col.addWidget(title_lbl)
        hdr_col.addWidget(sub_lbl)
        hdr.addLayout(hdr_col, 1)

        self.status_badge = PillBadge("未绑定工作目录", "neutral")
        self.status_badge.setMinimumHeight(28)
        hdr.addWidget(self.status_badge)
        root.addLayout(hdr)

        # Action Toolbar Card
        toolbar_card = CardFrame()
        tb_layout = QVBoxLayout(toolbar_card)
        tb_layout.setContentsMargins(14, 12, 14, 12)
        tb_layout.setSpacing(10)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        self.btn_extract_book = QPushButton("从全书抽词表")
        self.btn_extract_book.setMinimumHeight(34)
        self.btn_extract_book.clicked.connect(self.extract_requested.emit)

        self.btn_lookup_all = QPushButton("一键联网查官方设定")
        self.btn_lookup_all.setProperty("variant", "primary")
        self.btn_lookup_all.setMinimumHeight(34)
        self.btn_lookup_all.clicked.connect(self._on_batch_lookup_clicked)

        self.btn_add_char = QPushButton("+ 角色")
        self.btn_add_char.setMinimumHeight(34)
        self.btn_add_char.clicked.connect(lambda: self._on_add_entry("character"))

        self.btn_add_term = QPushButton("+ 术语/物品")
        self.btn_add_term.setMinimumHeight(34)
        self.btn_add_term.clicked.connect(lambda: self._on_add_entry("term"))

        self.btn_import = QPushButton("导入 JSON/CSV")
        self.btn_import.setMinimumHeight(34)
        self.btn_import.clicked.connect(self._on_import_clicked)

        self.btn_export = QPushButton("导出 JSON/CSV")
        self.btn_export.setMinimumHeight(34)
        self.btn_export.clicked.connect(self._on_export_clicked)

        for btn in (
            self.btn_extract_book,
            self.btn_lookup_all,
            self.btn_add_char,
            self.btn_add_term,
            self.btn_import,
            self.btn_export,
        ):
            row1.addWidget(btn)
        row1.addStretch(1)
        tb_layout.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        row2.addWidget(QLabel("检索用书名:"))
        self.book_title_edit = QLineEdit()
        self.book_title_edit.setPlaceholderText("加载书目后自动填充，可手动精简以提高百科命中率")
        self.book_title_edit.setMinimumHeight(32)
        self.book_title_edit.setMinimumWidth(220)
        row2.addWidget(self.book_title_edit, 2)

        row2.addWidget(QLabel("关键词过滤:"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("过滤日文原词 / 中文译名 / 摘要...")
        self.search_edit.setMinimumHeight(32)
        self.search_edit.textChanged.connect(self.refresh_tables)
        row2.addWidget(self.search_edit, 2)

        self.source_filter = QComboBox()
        self.source_filter.setMinimumHeight(32)
        self.source_filter.setMinimumWidth(140)
        self.source_filter.addItem("全部来源", "all")
        self.source_filter.addItem("官方检索", "official")
        self.source_filter.addItem("AI自译", "ai")
        self.source_filter.addItem("人工锁定", "locked")
        self.source_filter.addItem("AI待核验", "uncertain")
        self.source_filter.currentIndexChanged.connect(self.refresh_tables)
        row2.addWidget(self.source_filter)
        tb_layout.addLayout(row2)

        self.lore_progress_label = QLabel("提示：请先在「翻译工作台」载入 EPUB/TXT 或工作目录")
        self.lore_progress_label.setProperty("role", "muted")
        self.lore_progress_label.setWordWrap(True)
        tb_layout.addWidget(self.lore_progress_label)
        root.addWidget(toolbar_card)

        # Dual Tables TabWidget
        self.tabs = QTabWidget()
        self.char_table = self._create_glossary_table(
            ["日文原词", "中文译名", "性别 / 人称 / 语态", "状态来源", "检索依据 URL / 摘要", "锁定", "操作"]
        )
        self.term_table = self._create_glossary_table(
            ["日文原词", "中文译名", "类别 / 属性", "状态来源", "检索依据 URL / 摘要", "锁定", "操作"]
        )
        self.char_table.itemChanged.connect(lambda item: self._on_table_item_changed("character", item))
        self.term_table.itemChanged.connect(lambda item: self._on_table_item_changed("term", item))

        self.tabs.addTab(self.char_table, "角色表 (0)")
        self.tabs.addTab(self.term_table, "术语 / 物品表 (0)")
        root.addWidget(self.tabs, 1)

    def _create_glossary_table(self, headers: list[str]) -> QTableWidget:
        table = QTableWidget(0, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setAlternatingRowColors(True)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(40)
        table.setWordWrap(True)

        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(6, QHeaderView.ResizeMode.Fixed)

        table.setColumnWidth(0, 140)
        table.setColumnWidth(1, 155)
        table.setColumnWidth(2, 180)
        table.setColumnWidth(3, 110)
        table.setColumnWidth(5, 56)
        table.setColumnWidth(6, 136)
        table.cellDoubleClicked.connect(lambda row, col, t=table: self._on_cell_double_clicked(t, row, col))
        return table

    # ------------------------------------------------------------------
    # State Binding & Rendering
    # ------------------------------------------------------------------

    def bind_work_state(self, state: WorkState | None, book_title: str = "") -> None:
        self._state = state
        self._last_glossary_mtime_ns = (
            state.glossary_path.stat().st_mtime_ns
            if state is not None and state.glossary_path.is_file()
            else 0
        )
        if book_title:
            self._book_title = book_title
            self.book_title_edit.setText(book_title)
        elif state is not None:
            meta_title = str((state.glossary.get("book_meta") or {}).get("title") or "")
            if meta_title:
                self._book_title = meta_title
                self.book_title_edit.setText(meta_title)
        self.refresh_tables()

    def _sync_state_from_disk(self) -> None:
        if self._state is None:
            return
        gp = self._state.glossary_path
        if gp.is_file():
            mtime_ns = gp.stat().st_mtime_ns
            if mtime_ns != self._last_glossary_mtime_ns:
                self._state = WorkState(self._state.work_dir)
                self._last_glossary_mtime_ns = mtime_ns

    def _record_local_glossary_mtime(self) -> None:
        if self._state is not None and self._state.glossary_path.is_file():
            self._last_glossary_mtime_ns = self._state.glossary_path.stat().st_mtime_ns

    def set_extract_busy(self, busy: bool) -> None:
        self.btn_extract_book.setEnabled(not busy)
        if busy:
            self.lore_progress_label.setText("正在后台抽取全书角色与术语表，请稍候...")

    def _matches_filters(self, jp_key: str, info: dict[str, Any]) -> bool:
        q = self.search_edit.text().strip().lower()
        mode = str(self.source_filter.currentData() or "all")
        src = str(info.get("source") or "ai").lower()
        locked = bool(info.get("locked", False))
        conf = str(info.get("confidence") or "high").lower()

        if mode == "official" and src not in OFFICIAL_SOURCES:
            return False
        if mode == "ai" and (src in OFFICIAL_SOURCES or locked or src == "user"):
            return False
        if mode == "locked" and not locked:
            return False
        if mode == "uncertain" and conf != "uncertain":
            return False

        if not q:
            return True
        haystack = " ".join(
            [
                jp_key,
                str(info.get("zh_name", "")),
                str(info.get("category", "")),
                str(info.get("gender", "")),
                str(info.get("speech_style", "")),
                str(info.get("notes", "")),
                str(info.get("evidence_url", "")),
                str(info.get("evidence_snippet", "")),
            ]
        ).lower()
        return q in haystack

    def refresh_tables(self) -> None:
        self._badges.clear()
        if self._state is None:
            self.char_table.setRowCount(0)
            self.term_table.setRowCount(0)
            self.tabs.setTabText(0, "角色表 (0)")
            self.tabs.setTabText(1, "术语 / 物品表 (0)")
            self.status_badge.setText("未绑定工作目录")
            self.status_badge.apply_tone("neutral", self._theme)
            return

        self._sync_state_from_disk()
        chars = self._state.glossary.get("characters") or {}
        terms = self._state.glossary.get("terms") or {}

        char_rows = [(jp, info) for jp, info in chars.items() if isinstance(info, dict) and self._matches_filters(jp, info)]
        term_rows = [(jp, info) for jp, info in terms.items() if isinstance(info, dict) and self._matches_filters(jp, info)]

        self._populating = True
        try:
            self._fill_table(self.char_table, "character", char_rows)
            self._fill_table(self.term_table, "term", term_rows)
        finally:
            self._populating = False

        self.tabs.setTabText(0, f"角色表 ({len(chars)})")
        self.tabs.setTabText(1, f"术语 / 物品表 ({len(terms)})")
        official_cnt = sum(
            1
            for sec in (chars, terms)
            for v in sec.values()
            if isinstance(v, dict) and str(v.get("source", "")).lower() in OFFICIAL_SOURCES
        )
        self.status_badge.setText(f"共 {len(chars) + len(terms)} 词条 · 官方 {official_cnt}")
        self.status_badge.apply_tone("teal" if official_cnt else "info", self._theme)

    def _fill_table(self, table: QTableWidget, kind: str, rows: list[tuple[str, dict[str, Any]]]) -> None:
        table.setRowCount(len(rows))
        for r, (jp_key, info) in enumerate(rows):
            table.setRowHeight(r, 40)

            jp_item = QTableWidgetItem(jp_key)
            jp_item.setFlags(jp_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            jp_item.setData(Qt.ItemDataRole.UserRole, jp_key)
            table.setItem(r, 0, jp_item)

            zh_item = QTableWidgetItem(str(info.get("zh_name") or ""))
            zh_item.setData(Qt.ItemDataRole.UserRole, jp_key)
            table.setItem(r, 1, zh_item)

            if kind == "character":
                attr_parts = [
                    str(info.get("gender") or ""),
                    str(info.get("first_person") or ""),
                    str(info.get("speech_style") or ""),
                ]
                attr_text = " / ".join(p for p in attr_parts if p and p != "未知")
                if not attr_text:
                    attr_text = str(info.get("notes") or "")
            else:
                attr_text = str(info.get("category") or "term")
            attr_item = QTableWidgetItem(attr_text)
            attr_item.setData(Qt.ItemDataRole.UserRole, jp_key)
            table.setItem(r, 2, attr_item)

            # Badge cell
            badge_label, badge_tone = _badge_for_entry(info)
            badge_wrap = QWidget()
            badge_l = QHBoxLayout(badge_wrap)
            badge_l.setContentsMargins(6, 4, 6, 4)
            badge = PillBadge(badge_label, badge_tone)
            badge.apply_tone(badge_tone, self._theme)
            self._badges.append(badge)
            badge_l.addWidget(badge)
            table.setCellWidget(r, 3, badge_wrap)

            # Evidence URL / summary
            url = str(info.get("evidence_url") or "").strip()
            snippet = str(info.get("evidence_snippet") or info.get("notes") or "").strip()
            ev_text = f"{url}  {snippet}".strip() if url and snippet else (url or snippet or "—")
            ev_item = QTableWidgetItem(ev_text)
            ev_item.setFlags(ev_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            ev_item.setData(Qt.ItemDataRole.UserRole, url)
            if url or snippet:
                ev_item.setToolTip(f"URL: {url}\n摘要: {snippet}".strip())
            table.setItem(r, 4, ev_item)

            # Lock checkbox
            lock_wrap = QWidget()
            lock_l = QHBoxLayout(lock_wrap)
            lock_l.setContentsMargins(0, 0, 0, 0)
            lock_l.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lock_chk = QCheckBox()
            lock_chk.setChecked(bool(info.get("locked", False)))
            lock_chk.toggled.connect(
                lambda checked, k=kind, jp=jp_key: self._on_lock_toggled(k, jp, checked)
            )
            lock_l.addWidget(lock_chk)
            table.setCellWidget(r, 5, lock_wrap)

            # Row actions: single-row lookup + delete
            act_wrap = QWidget()
            act_l = QHBoxLayout(act_wrap)
            act_l.setContentsMargins(4, 3, 4, 3)
            act_l.setSpacing(6)
            btn_lookup = QPushButton("查官方")
            btn_lookup.setMinimumHeight(28)
            btn_lookup.setMinimumWidth(68)
            btn_lookup.clicked.connect(lambda _, k=kind, jp=jp_key: self._on_single_lookup(k, jp))

            btn_del = QPushButton("删")
            btn_del.setProperty("variant", "danger")
            btn_del.setMinimumHeight(28)
            btn_del.setMinimumWidth(42)
            btn_del.clicked.connect(lambda _, k=kind, jp=jp_key: self._on_delete_entry(k, jp))

            act_l.addWidget(btn_lookup)
            act_l.addWidget(btn_del)
            table.setCellWidget(r, 6, act_wrap)

    # ------------------------------------------------------------------
    # Inline Edits & Single-Row Actions
    # ------------------------------------------------------------------

    def _on_table_item_changed(self, kind: str, item: QTableWidgetItem) -> None:
        if self._populating or self._state is None:
            return
        jp_key = item.data(Qt.ItemDataRole.UserRole)
        if not jp_key:
            return
        col = item.column()
        val = item.text().strip()

        if kind == "character":
            if col == 1:
                self._state.upsert_character(jp_key, zh_name=val or jp_key, source="user", locked=True, force=True)
            elif col == 2:
                self._state.upsert_character(jp_key, speech_style=val, source="user", force=True)
            else:
                return
        else:
            if col == 1:
                self._state.upsert_term(jp_key, zh_name=val or jp_key, source="user", locked=True, force=True)
            elif col == 2:
                self._state.upsert_term(jp_key, category=val or "term", force=True)
            else:
                return

        self.glossary_updated.emit()
        self.refresh_tables()

    def _on_lock_toggled(self, kind: str, jp_key: str, checked: bool) -> None:
        if self._state is None:
            return
        if kind == "character":
            self._state.upsert_character(jp_key, locked=checked, force=True)
        else:
            self._state.upsert_term(jp_key, locked=checked, force=True)
        self.glossary_updated.emit()
        self.refresh_tables()

    def _on_delete_entry(self, kind: str, jp_key: str) -> None:
        if self._state is None:
            return
        section = "characters" if kind == "character" else "terms"
        entries = self._state.glossary.get(section) or {}
        if jp_key in entries:
            del entries[jp_key]
            self._state.save_glossary()
            self.glossary_updated.emit()
            self.refresh_tables()

    def _on_cell_double_clicked(self, table: QTableWidget, row: int, col: int) -> None:
        if col != 4:
            return
        item = table.item(row, col)
        if item is None:
            return
        url = str(item.data(Qt.ItemDataRole.UserRole) or "").strip()
        if url.startswith("http"):
            QDesktopServices.openUrl(QUrl(url))

    def _on_add_entry(self, kind: str) -> None:
        if self._state is None:
            QMessageBox.information(self, "提示", "请先在「翻译工作台」加载一本书籍或工作目录。")
            return
        dlg = _AddEntryDialog(kind, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.get_values()
        jp = vals["jp"]
        if not jp:
            QMessageBox.warning(self, "提示", "日文原词不能为空。")
            return
        if kind == "character":
            self._state.upsert_character(
                jp,
                zh_name=vals["zh_name"] or jp,
                speech_style=vals.get("attr", ""),
                notes=vals["notes"],
                locked=vals["locked"],
                source="user",
                confidence="high",
                force=True,
            )
        else:
            self._state.upsert_term(
                jp,
                zh_name=vals["zh_name"] or jp,
                category=vals.get("category", "term"),
                notes=vals["notes"],
                locked=vals["locked"],
                source="user",
                confidence="high",
                force=True,
            )
        self.glossary_updated.emit()
        self.refresh_tables()

    # ------------------------------------------------------------------
    # Official Web Lore Lookup (Batch & Single-Row QThread)
    # ------------------------------------------------------------------

    def _build_lore_searcher(self) -> LoreSearcher:
        search_cfg = dict(self._config.get("search") or {})
        llm_client = None
        lore_model = ""
        if self._llm_factory is not None:
            try:
                client = self._llm_factory()
                if getattr(client, "api_key", "") or "127.0.0.1" in getattr(client, "base_url", "") or "localhost" in getattr(client, "base_url", ""):
                    llm_client = client
            except Exception:
                llm_client = None
        if self._models_getter is not None:
            models = self._models_getter() or {}
            lore_model = str(models.get("lore") or models.get("extract") or "")
        return LoreSearcher(
            search_cfg=search_cfg,
            llm_client=llm_client,
            lore_model=lore_model,
            state=self._state,
        )

    def _on_batch_lookup_clicked(self) -> None:
        if self._state is None:
            QMessageBox.information(self, "提示", "请先在「翻译工作台」加载书籍与工作目录。")
            return
        if self._lore_worker is not None and self._lore_worker.isRunning():
            return

        book_title = self.book_title_edit.text().strip() or self._book_title
        self.btn_lookup_all.setEnabled(False)
        self.status_badge.setText("正在联网检索...")
        self.status_badge.apply_tone("info", self._theme)
        self.lore_progress_label.setText("正在并发查询 Bangumi / 维基百科 / 萌娘百科 / Bing / DuckDuckGo...")

        state = self._state

        def task(ctx: WorkerContext) -> dict[str, Any]:
            searcher = self._build_lore_searcher()
            try:
                def on_prog(done: int, total: int, term: str, res: LoreResult) -> None:
                    ctx.emit_progress((done, total, term, res))

                results = searcher.batch_lookup_glossary(
                    state,
                    book_title=book_title,
                    progress_cb=on_prog,
                    max_workers=6,
                )
                return {"results": results}
            finally:
                if searcher.llm_client is not None and hasattr(searcher.llm_client, "close"):
                    searcher.llm_client.close()
                searcher.close()

        worker = WorkerThread(task, self)
        worker.progress_signal.connect(self._on_lore_progress)
        worker.finished_result.connect(self._on_batch_lookup_done)
        worker.failed.connect(self._on_lookup_failed)
        self._lore_worker = worker
        worker.start()

    def _on_single_lookup(self, kind: str, jp_key: str) -> None:
        if self._state is None:
            return
        if self._lore_worker is not None and self._lore_worker.isRunning():
            QMessageBox.information(self, "提示", "已有联网检索任务正在进行，请稍候。")
            return

        book_title = self.book_title_edit.text().strip() or self._book_title
        section = "characters" if kind == "character" else "terms"
        entry = (self._state.glossary.get(section) or {}).get(jp_key) or {}
        cat = "character" if kind == "character" else str(entry.get("category") or "term")
        hint = str(entry.get("search_hint") or "")
        state = self._state

        self.lore_progress_label.setText(f"正在检索「{jp_key}」的官方中文译名...")

        def task(_ctx: WorkerContext) -> dict[str, Any]:
            searcher = self._build_lore_searcher()
            try:
                res = searcher.search_term(jp_key, category=cat, book_title=book_title, search_hint=hint)
                if res.status in ("official_found", "cached") and res.zh_name:
                    if kind == "character":
                        state.upsert_character(
                            jp_key,
                            zh_name=res.zh_name,
                            source="official_web",
                            confidence="high",
                            evidence_url=res.evidence_url,
                            evidence_snippet=res.snippet[:160],
                            force=True,
                        )
                    else:
                        state.upsert_term(
                            jp_key,
                            zh_name=res.zh_name,
                            source="official_web",
                            confidence="high",
                            evidence_url=res.evidence_url,
                            evidence_snippet=res.snippet[:160],
                            force=True,
                        )
                return {"single": (jp_key, res)}
            finally:
                if searcher.llm_client is not None and hasattr(searcher.llm_client, "close"):
                    searcher.llm_client.close()
                searcher.close()

        worker = WorkerThread(task, self)
        worker.finished_result.connect(self._on_single_lookup_done)
        worker.failed.connect(self._on_lookup_failed)
        self._lore_worker = worker
        worker.start()

    def _on_lore_progress(self, payload: Any) -> None:
        if not isinstance(payload, tuple) or len(payload) != 4:
            return
        done, total, term, res = payload
        zh = getattr(res, "zh_name", "") or "未命中"
        src = getattr(res, "source", "") or getattr(res, "status", "")
        self.lore_progress_label.setText(f"联网进度 {done}/{total}：{term} → {zh} [{src}]")

    def _on_batch_lookup_done(self, data: dict[str, Any]) -> None:
        self.btn_lookup_all.setEnabled(True)
        results: dict[str, LoreResult] = data.get("results") or {}
        hits = sum(1 for r in results.values() if r.status in ("official_found", "cached") and r.zh_name)
        self.lore_progress_label.setText(
            f"官方设定批量检索完成：共检查 {len(results)} 个待核验词条，命中 {hits} 条官方译名。"
        )
        self.log_message.emit("info", f"官方设定联网检索完成：{hits}/{len(results)} 命中")
        self.glossary_updated.emit()
        self.refresh_tables()

    def _on_single_lookup_done(self, data: dict[str, Any]) -> None:
        jp_key, res = data["single"]
        if res.status in ("official_found", "cached") and res.zh_name:
            self.lore_progress_label.setText(
                f"已锁定「{jp_key}」→「{res.zh_name}」（来源：{res.source}）"
            )
            self.log_message.emit("info", f"官方设定命中: {jp_key} -> {res.zh_name} ({res.source})")
        else:
            self.lore_progress_label.setText(
                f"暂未在百科找到「{jp_key}」的权威官方译名（状态：{res.status}），可继续由 AI 意译或手动输入。"
            )
        self.glossary_updated.emit()
        self.refresh_tables()

    def _on_lookup_failed(self, err: str) -> None:
        self.btn_lookup_all.setEnabled(True)
        self.status_badge.setText("检索异常")
        self.status_badge.apply_tone("danger", self._theme)
        self.lore_progress_label.setText(f"联网检索出错：{err}")
        self.log_message.emit("error", f"联网检索异常: {err}")

    # ------------------------------------------------------------------
    # Import / Export JSON & CSV
    # ------------------------------------------------------------------

    def _on_import_clicked(self) -> None:
        if self._state is None:
            QMessageBox.information(self, "提示", "请先加载书籍或工作目录后再导入词表。")
            return
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "导入词表 (JSON / CSV)",
            str(self._state.work_dir),
            "词表文件 (*.json *.csv)",
        )
        if not path_str:
            return
        path = Path(path_str)
        try:
            count = 0
            if path.suffix.lower() == ".json":
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for jp, info in (raw.get("characters") or {}).items():
                        self._state.upsert_character(jp, info, source="user", force=True)
                        count += 1
                    for jp, info in (raw.get("terms") or {}).items():
                        self._state.upsert_term(jp, info, source="user", force=True)
                        count += 1
                    if "characters" not in raw and "terms" not in raw:
                        for jp, zh in raw.items():
                            if isinstance(zh, str):
                                self._state.upsert_term(jp, zh_name=zh, source="user", locked=True, force=True)
                                count += 1
            else:
                with path.open("r", encoding="utf-8-sig", newline="") as fh:
                    reader = csv.DictReader(fh)
                    for row in reader:
                        kind = (row.get("type") or row.get("kind") or "term").strip().lower()
                        jp = (row.get("jp") or row.get("jp_term") or "").strip()
                        zh = (row.get("zh") or row.get("zh_name") or "").strip()
                        if not jp:
                            continue
                        locked = str(row.get("locked", "")).strip().lower() in {"1", "true", "yes", "是"}
                        if kind == "character":
                            self._state.upsert_character(
                                jp,
                                zh_name=zh or jp,
                                gender=row.get("gender", "未知"),
                                notes=row.get("notes", ""),
                                locked=locked,
                                source=row.get("source") or "user",
                                force=True,
                            )
                        else:
                            self._state.upsert_term(
                                jp,
                                zh_name=zh or jp,
                                category=row.get("category") or "term",
                                notes=row.get("notes", ""),
                                locked=locked,
                                source=row.get("source") or "user",
                                force=True,
                            )
                        count += 1
            self.glossary_updated.emit()
            self.refresh_tables()
            self.lore_progress_label.setText(f"成功从 {path.name} 导入 {count} 个词条。")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导入失败", str(exc))

    def _on_export_clicked(self) -> None:
        if self._state is None:
            QMessageBox.information(self, "提示", "当前没有可导出的词表。")
            return
        default_dir = self._state.work_dir / "glossary_export.json"
        path_str, selected_filter = QFileDialog.getSaveFileName(
            self,
            "导出词表 (JSON / CSV)",
            str(default_dir),
            "JSON 文件 (*.json);;CSV 表格 (*.csv)",
        )
        if not path_str:
            return
        path = Path(path_str)
        try:
            if path.suffix.lower() == ".csv" or "CSV" in selected_filter and path.suffix.lower() != ".json":
                if path.suffix.lower() != ".csv":
                    path = path.with_suffix(".csv")
                with path.open("w", encoding="utf-8-sig", newline="") as fh:
                    writer = csv.writer(fh)
                    writer.writerow(["type", "jp", "zh_name", "category_or_gender", "source", "locked", "evidence_url", "notes"])
                    for jp, info in (self._state.glossary.get("characters") or {}).items():
                        writer.writerow([
                            "character",
                            jp,
                            info.get("zh_name", ""),
                            info.get("gender", ""),
                            info.get("source", ""),
                            "true" if info.get("locked") else "false",
                            info.get("evidence_url", ""),
                            info.get("notes", ""),
                        ])
                    for jp, info in (self._state.glossary.get("terms") or {}).items():
                        writer.writerow([
                            "term",
                            jp,
                            info.get("zh_name", ""),
                            info.get("category", "term"),
                            info.get("source", ""),
                            "true" if info.get("locked") else "false",
                            info.get("evidence_url", ""),
                            info.get("notes", ""),
                        ])
            else:
                path.write_text(
                    json.dumps(self._state.glossary, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            self.lore_progress_label.setText(f"已导出词表到 {path}")
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "导出失败", str(exc))

    def apply_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.refresh_tables()
