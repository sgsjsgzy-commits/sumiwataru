from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import sys
from typing import Any

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from sumiwataru.agent_workflow import init_book_workspace, pack_translated_book
from sumiwataru.config import DEFAULT_CONFIG, save_config
from sumiwataru.epub_io import (
    ChapterDoc,
    apply_translations_to_chapter,
    convert_epub_to_horizontal,
    export_txt_book,
    get_spine_html_paths,
    parse_chapter,
    repack_epub,
    unpack_epub,
)
from sumiwataru.gui import (
    CardFrame,
    PillBadge,
    WorkerContext,
    WorkerThread,
    make_section_header,
)
from sumiwataru.postprocess import QAIssue, check_paragraph_qa, clean_punctuation
from sumiwataru.state import WorkState


class ReviewView(QWidget):
    """Side-by-side JP/ZH Bilingual Proofreader, QA Issue Filter, and Direct EPUB/TXT Repacker."""

    log_message = pyqtSignal(str, str)

    def __init__(self, config: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._theme = "light"
        self._state: WorkState | None = None
        self._chapters: list[ChapterDoc] = []
        self._source_path: Path | None = None
        self._output_path: Path | None = None
        self._current_href: str = ""
        self._current_cache: dict[str, dict[str, Any]] = {}
        self._visible_pids: list[str] = []
        self._selected_pid: str = ""
        self._qa_filter: str = "all"
        self._populating = False
        self._pack_worker: WorkerThread | None = None

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(12)

        # Header
        hdr = QHBoxLayout()
        hdr_col = QVBoxLayout()
        hdr_col.setSpacing(3)
        title_lbl = QLabel("双语校对与一键重打包导出")
        title_lbl.setProperty("role", "title")
        sub_lbl = QLabel("按章节对照日文原稿与中文译文，快速筛查假名残留 / 引号未闭合 / 直角引号并导出成品")
        sub_lbl.setProperty("role", "muted")
        sub_lbl.setWordWrap(True)
        hdr_col.addWidget(title_lbl)
        hdr_col.addWidget(sub_lbl)
        hdr.addLayout(hdr_col, 1)

        self.qa_summary_badge = PillBadge("尚未载入书目", "neutral")
        self.qa_summary_badge.setMinimumHeight(28)
        hdr.addWidget(self.qa_summary_badge)
        root.addLayout(hdr)

        # Controls Card
        ctrl_card = CardFrame()
        ctrl_l = QVBoxLayout(ctrl_card)
        ctrl_l.setContentsMargins(14, 12, 14, 12)
        ctrl_l.setSpacing(10)

        row1 = QHBoxLayout()
        row1.setSpacing(8)
        row1.addWidget(QLabel("选择章节:"))
        self.chapter_combo = QComboBox()
        self.chapter_combo.setMinimumHeight(34)
        self.chapter_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.chapter_combo.setMinimumContentsLength(14)
        self.chapter_combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.chapter_combo.currentIndexChanged.connect(self._on_chapter_changed)
        row1.addWidget(self.chapter_combo, 2)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("章内关键词过滤...")
        self.search_edit.setMinimumHeight(34)
        self.search_edit.textChanged.connect(self._refresh_table)
        row1.addWidget(self.search_edit, 1)

        self.btn_refresh = QPushButton("刷新断点")
        self.btn_refresh.setMinimumHeight(34)
        self.btn_refresh.clicked.connect(self.reload_current_chapter)
        row1.addWidget(self.btn_refresh)

        self.btn_repack = QPushButton("仅重打包导出 EPUB / TXT")
        self.btn_repack.setProperty("variant", "primary")
        self.btn_repack.setMinimumHeight(34)
        self.btn_repack.clicked.connect(self._on_repack_clicked)
        row1.addWidget(self.btn_repack)
        ctrl_l.addLayout(row1)

        row2 = QHBoxLayout()
        row2.setSpacing(8)
        row2.addWidget(QLabel("QA 问题筛选:"))
        self._filter_group = QButtonGroup(self)
        self._filter_group.setExclusive(True)
        filter_defs = [
            ("all", "全部段落"),
            ("any_issue", "仅问题段落"),
            ("kana", "残留假名"),
            ("quote", "引号未闭合"),
            ("corner", "直角引号"),
        ]
        for key, label in filter_defs:
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setProperty("chip", "true")
            btn.setMinimumHeight(30)
            if key == "all":
                btn.setChecked(True)
            btn.clicked.connect(lambda _, k=key: self._set_qa_filter(k))
            self._filter_group.addButton(btn)
            row2.addWidget(btn)

        row2.addStretch(1)
        self.btn_next_issue = QPushButton("跳转下一处 QA 问题")
        self.btn_next_issue.setMinimumHeight(30)
        self.btn_next_issue.clicked.connect(self._jump_to_next_issue)
        row2.addWidget(self.btn_next_issue)
        ctrl_l.addLayout(row2)
        root.addWidget(ctrl_card)

        # Vertical Splitter: Paragraph Table (top) + Side-by-Side JP/ZH Editor (bottom)
        splitter = QSplitter(Qt.Orientation.Vertical)

        self.para_table = QTableWidget(0, 4)
        self.para_table.setHorizontalHeaderLabels(["PID", "QA 状态", "日文原文", "中文译文 (双击或下方编辑)"])
        self.para_table.setAlternatingRowColors(True)
        self.para_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.para_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.para_table.verticalHeader().setVisible(False)
        self.para_table.verticalHeader().setDefaultSectionSize(44)
        hdr_view = self.para_table.horizontalHeader()
        hdr_view.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        hdr_view.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hdr_view.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.para_table.setColumnWidth(0, 74)
        self.para_table.setColumnWidth(1, 140)
        self.para_table.currentCellChanged.connect(self._on_table_row_selected)
        self.para_table.itemChanged.connect(self._on_table_item_edited)
        splitter.addWidget(self.para_table)

        # Bottom Side-by-Side Editor Card
        editor_card = CardFrame()
        ed_layout = QVBoxLayout(editor_card)
        ed_layout.setContentsMargins(14, 12, 14, 12)
        ed_layout.setSpacing(8)

        ed_bar = QHBoxLayout()
        self.cur_pid_label = QLabel("未选中段落")
        self.cur_pid_label.setProperty("role", "section")
        self.cur_qa_label = QLabel("")
        self.cur_qa_label.setProperty("role", "muted")
        self.btn_clean_punct = QPushButton("应用标点规范化")
        self.btn_clean_punct.setMinimumHeight(30)
        self.btn_clean_punct.clicked.connect(self._on_clean_selected_punct)
        self.btn_apply_para = QPushButton("保存当前段落修改")
        self.btn_apply_para.setProperty("variant", "success")
        self.btn_apply_para.setMinimumHeight(30)
        self.btn_apply_para.clicked.connect(self._on_apply_editor_changes)

        ed_bar.addWidget(self.cur_pid_label)
        ed_bar.addWidget(self.cur_qa_label, 1)
        ed_bar.addWidget(self.btn_clean_punct)
        ed_bar.addWidget(self.btn_apply_para)
        ed_layout.addLayout(ed_bar)

        side_split = QSplitter(Qt.Orientation.Horizontal)
        jp_box = QWidget()
        jp_l = QVBoxLayout(jp_box)
        jp_l.setContentsMargins(0, 0, 4, 0)
        jp_l.addWidget(QLabel("日文原文 (只读参考)"))
        self.jp_editor = QPlainTextEdit()
        self.jp_editor.setReadOnly(True)
        self.jp_editor.setMinimumHeight(110)
        jp_l.addWidget(self.jp_editor)

        zh_box = QWidget()
        zh_l = QVBoxLayout(zh_box)
        zh_l.setContentsMargins(4, 0, 0, 0)
        zh_l.addWidget(QLabel("中文译文 (可编辑修正)"))
        self.zh_editor = QPlainTextEdit()
        self.zh_editor.setMinimumHeight(110)
        zh_l.addWidget(self.zh_editor)

        side_split.addWidget(jp_box)
        side_split.addWidget(zh_box)
        side_split.setSizes([500, 500])
        ed_layout.addWidget(side_split, 1)

        splitter.addWidget(editor_card)
        splitter.setSizes([380, 220])
        root.addWidget(splitter, 1)

    # ------------------------------------------------------------------
    # Binding Book & Chapters
    # ------------------------------------------------------------------

    def bind_book_context(
        self,
        state: WorkState | None,
        chapters: list[ChapterDoc],
        source_path: Path | None = None,
        output_path: Path | None = None,
    ) -> None:
        self._state = state
        self._chapters = list(chapters)
        self._source_path = source_path
        self._output_path = output_path

        self.chapter_combo.blockSignals(True)
        self.chapter_combo.clear()
        for ch in self._chapters:
            done_cnt = 0
            if self._state is not None:
                cache = self._state.load_chapter_cache(ch.href)
                done_cnt = sum(1 for p in ch.paragraphs if (cache.get(p.pid) or {}).get("final"))
            label = f"[{ch.index}] {ch.title or ch.href}  ({done_cnt}/{len(ch.paragraphs)} 段)"
            self.chapter_combo.addItem(label, ch.href)
        self.chapter_combo.blockSignals(False)

        if self._chapters:
            self.chapter_combo.setCurrentIndex(0)
            self._on_chapter_changed(0)
        else:
            self.para_table.setRowCount(0)
            self.qa_summary_badge.setText("尚未载入书目")
            self.qa_summary_badge.apply_tone("neutral", self._theme)

    def set_output_path(self, output_path: Path | None) -> None:
        self._output_path = output_path

    def reload_current_chapter(self) -> None:
        if self._state is not None:
            for i, ch in enumerate(self._chapters):
                cache = self._state.load_chapter_cache(ch.href)
                done_cnt = sum(1 for p in ch.paragraphs if (cache.get(p.pid) or {}).get("final"))
                self.chapter_combo.setItemText(
                    i, f"[{ch.index}] {ch.title or ch.href}  ({done_cnt}/{len(ch.paragraphs)} 段)"
                )
        idx = self.chapter_combo.currentIndex()
        if idx >= 0:
            self._on_chapter_changed(idx)

    def _on_chapter_changed(self, index: int) -> None:
        if index < 0 or index >= len(self._chapters):
            return
        ch = self._chapters[index]
        self._current_href = ch.href
        if self._state is not None:
            self._current_cache = self._state.load_chapter_cache(ch.href)
        else:
            self._current_cache = {}
        self._refresh_table()

    def _set_qa_filter(self, key: str) -> None:
        self._qa_filter = key
        self._refresh_table()

    @staticmethod
    def _issue_matches_filter(issues: list[QAIssue], filter_key: str) -> bool:
        if filter_key == "all":
            return True
        if not issues:
            return False
        if filter_key == "any_issue":
            return True
        joined = " ".join(i.reason for i in issues)
        if filter_key == "kana":
            return "假名" in joined
        if filter_key == "quote":
            return "未闭合" in joined or "双引号" in joined
        if filter_key == "corner":
            return "直角引号" in joined or "「" in joined or "『" in joined
        return True

    def _refresh_table(self) -> None:
        idx = self.chapter_combo.currentIndex()
        if idx < 0 or idx >= len(self._chapters):
            return
        ch = self._chapters[idx]
        q = self.search_edit.text().strip().lower()

        rows_data: list[tuple[str, str, str, list[QAIssue]]] = []
        total_issues = 0
        translated_cnt = 0

        for p in ch.paragraphs:
            entry = self._current_cache.get(p.pid) or {}
            zh = str(entry.get("final") or entry.get("draft") or "").strip()
            if zh:
                translated_cnt += 1
            issues = check_paragraph_qa(ch.href, p.pid, zh, source_jp=p.text) if zh else []
            if issues:
                total_issues += len(issues)

            if not self._issue_matches_filter(issues, self._qa_filter):
                continue
            if q and q not in p.text.lower() and q not in zh.lower() and q not in p.pid.lower():
                continue
            rows_data.append((p.pid, p.text, zh, issues))

        self.qa_summary_badge.setText(f"本章已译 {translated_cnt}/{len(ch.paragraphs)} · QA 告警 {total_issues}")
        self.qa_summary_badge.apply_tone("warning" if total_issues else "success", self._theme)

        self._populating = True
        try:
            self.para_table.setRowCount(len(rows_data))
            self._visible_pids = []
            for r, (pid, jp, zh, issues) in enumerate(rows_data):
                self._visible_pids.append(pid)
                self.para_table.setRowHeight(r, 40)

                pid_item = QTableWidgetItem(pid)
                pid_item.setFlags(pid_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.para_table.setItem(r, 0, pid_item)

                qa_text = " / ".join(i.reason for i in issues) if issues else ("通过" if zh else "待翻译")
                qa_item = QTableWidgetItem(qa_text)
                qa_item.setFlags(qa_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.para_table.setItem(r, 1, qa_item)

                jp_item = QTableWidgetItem(jp)
                jp_item.setFlags(jp_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                jp_item.setToolTip(jp)
                self.para_table.setItem(r, 2, jp_item)

                zh_item = QTableWidgetItem(zh)
                zh_item.setData(Qt.ItemDataRole.UserRole, pid)
                zh_item.setToolTip(zh)
                self.para_table.setItem(r, 3, zh_item)
        finally:
            self._populating = False

        if rows_data:
            self.para_table.selectRow(0)
            self._load_row_into_editor(0)
        else:
            self._selected_pid = ""
            self.cur_pid_label.setText("当前筛选下无匹配段落")
            self.cur_qa_label.setText("")
            self.jp_editor.clear()
            self.zh_editor.clear()

    def _on_table_row_selected(self, row: int, _col: int, _prev_row: int, _prev_col: int) -> None:
        if self._populating or row < 0:
            return
        self._load_row_into_editor(row)

    def _load_row_into_editor(self, row: int) -> None:
        if row < 0 or row >= len(self._visible_pids):
            return
        pid = self._visible_pids[row]
        self._selected_pid = pid
        jp = self.para_table.item(row, 2).text() if self.para_table.item(row, 2) else ""
        zh = self.para_table.item(row, 3).text() if self.para_table.item(row, 3) else ""
        qa_status = self.para_table.item(row, 1).text() if self.para_table.item(row, 1) else ""

        self.cur_pid_label.setText(f"段落 {pid}")
        self.cur_qa_label.setText(f"QA: {qa_status}")
        self.jp_editor.setPlainText(jp)
        self.zh_editor.setPlainText(zh)

    def _save_pid_translation(self, pid: str, jp_text: str, new_zh: str) -> None:
        if self._state is None or not self._current_href:
            return
        entry = self._current_cache.setdefault(pid, {"jp": jp_text})
        entry["jp"] = jp_text
        entry["final"] = new_zh
        self._state.save_chapter_cache(self._current_href, self._current_cache)

    def _on_table_item_edited(self, item: QTableWidgetItem) -> None:
        if self._populating or item.column() != 3:
            return
        pid = item.data(Qt.ItemDataRole.UserRole)
        if not pid:
            return
        row = item.row()
        jp_text = self.para_table.item(row, 2).text() if self.para_table.item(row, 2) else ""
        new_zh = item.text().strip()
        self._save_pid_translation(pid, jp_text, new_zh)
        if pid == self._selected_pid:
            self.zh_editor.setPlainText(new_zh)
        issues = check_paragraph_qa(self._current_href, pid, new_zh, source_jp=jp_text) if new_zh else []
        qa_text = " / ".join(i.reason for i in issues) if issues else ("通过" if new_zh else "待翻译")
        self._populating = True
        try:
            if self.para_table.item(row, 1):
                self.para_table.item(row, 1).setText(qa_text)
        finally:
            self._populating = False

    def _on_clean_selected_punct(self) -> None:
        text = self.zh_editor.toPlainText()
        cleaned = clean_punctuation(text, self._config.get("punctuation") or {})
        self.zh_editor.setPlainText(cleaned)

    def _on_apply_editor_changes(self) -> None:
        if not self._selected_pid or self._state is None:
            return
        new_zh = self.zh_editor.toPlainText().strip()
        jp_text = self.jp_editor.toPlainText()
        self._save_pid_translation(self._selected_pid, jp_text, new_zh)
        row = self.para_table.currentRow()
        if 0 <= row < self.para_table.rowCount():
            self._populating = True
            try:
                if self.para_table.item(row, 3):
                    self.para_table.item(row, 3).setText(new_zh)
                issues = check_paragraph_qa(self._current_href, self._selected_pid, new_zh, source_jp=jp_text)
                qa_text = " / ".join(i.reason for i in issues) if issues else ("通过" if new_zh else "待翻译")
                if self.para_table.item(row, 1):
                    self.para_table.item(row, 1).setText(qa_text)
                self.cur_qa_label.setText(f"QA: {qa_text} (已保存)")
            finally:
                self._populating = False
        self.log_message.emit("info", f"已保存校对修改: {self._current_href} / {self._selected_pid}")

    def _jump_to_next_issue(self) -> None:
        row_count = self.para_table.rowCount()
        if row_count == 0:
            return
        start = max(0, self.para_table.currentRow() + 1)
        for offset in range(row_count):
            r = (start + offset) % row_count
            qa_item = self.para_table.item(r, 1)
            if qa_item and qa_item.text() not in ("通过", "待翻译"):
                self.para_table.selectRow(r)
                self._load_row_into_editor(r)
                return
        QMessageBox.information(self, "QA 巡检", "当前列表内未发现更多 QA 告警段落。")

    # ------------------------------------------------------------------
    # Repack / Export EPUB or TXT Only
    # ------------------------------------------------------------------

    def _on_repack_clicked(self) -> None:
        if self._state is None or self._source_path is None:
            QMessageBox.information(self, "提示", "请先在「翻译工作台」加载 EPUB 或 TXT 书目。")
            return
        if self._pack_worker is not None and self._pack_worker.isRunning():
            return

        default_ext = ".txt" if self._source_path.suffix.lower() == ".txt" else ".epub"
        suggested = self._output_path or (self._source_path.parent / f"{self._source_path.stem}_zh{default_ext}")
        out_str, _ = QFileDialog.getSaveFileName(
            self,
            "重打包导出中文文件",
            str(suggested),
            "EPUB 电子书 (*.epub);;TXT 纯文本 (*.txt)" if default_ext == ".epub" else "TXT 纯文本 (*.txt);;EPUB 电子书 (*.epub)",
        )
        if not out_str:
            return
        out_path = Path(out_str)
        work_dir = self._state.work_dir
        src_path = self._source_path
        chapters = list(self._chapters)
        epub_cfg = dict(self._config.get("epub") or {})

        self.btn_repack.setEnabled(False)
        self.qa_summary_badge.setText("正在重打包导出...")
        self.qa_summary_badge.apply_tone("info", self._theme)

        def task(_ctx: WorkerContext) -> dict[str, Any]:
            manifest_path = work_dir / "manifest.json"
            if manifest_path.is_file():
                return pack_translated_book(work_dir, out_path)

            state = WorkState(work_dir)
            strip_furigana = bool(epub_cfg.get("strip_furigana", True))
            force_horizontal = bool(epub_cfg.get("force_horizontal", True))
            bilingual = bool(epub_cfg.get("bilingual", False))
            target_lang = str(epub_cfg.get("target_lang", "zh-CN"))

            final_maps: dict[str, dict[str, str]] = {}
            issues: list[QAIssue] = []
            done_paras = 0
            total_paras = 0
            for ch in chapters:
                cache = state.load_chapter_cache(ch.href)
                fmap: dict[str, str] = {}
                total_paras += len(ch.paragraphs)
                for p in ch.paragraphs:
                    zh = str((cache.get(p.pid) or {}).get("final") or "").strip()
                    if zh:
                        fmap[p.pid] = zh
                        done_paras += 1
                        issues.extend(check_paragraph_qa(ch.href, p.pid, zh, source_jp=p.text))
                final_maps[ch.href] = fmap

            if src_path.suffix.lower() == ".txt":
                export_txt_book(chapters, final_maps, out_path, bilingual=bilingual)
            else:
                staging = work_dir / "epub_repack_staging"
                unpack_epub(src_path, staging)
                opf_path, spine_items = get_spine_html_paths(staging)
                for idx, (href, abs_path) in enumerate(spine_items, 1):
                    fmap = final_maps.get(href)
                    if not fmap:
                        continue
                    ch_doc = parse_chapter(idx, href, abs_path, strip_furigana=strip_furigana)
                    if ch_doc.paragraphs:
                        apply_translations_to_chapter(ch_doc, fmap, bilingual=bilingual, target_lang=target_lang)
                if force_horizontal:
                    convert_epub_to_horizontal(staging, opf_path, target_lang=target_lang)
                repack_epub(staging, out_path)

            qa_path = work_dir / "qa_report.md"
            lines = ["# 澄渡 · Sumiwataru 译文自动质检报告\n", f"共检出 **{len(issues)}** 项需复核条目。\n"]
            for issue in issues:
                lines.append(f"- `{issue.chapter_href}` / `{issue.pid}` — **{issue.reason}**：{issue.text_preview}")
            qa_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            return {
                "status": "ok",
                "output_path": str(out_path),
                "qa_report_path": str(qa_path),
                "qa_issue_count": len(issues),
                "translated_paragraphs": done_paras,
                "total_paragraphs": total_paras,
            }

        worker = WorkerThread(task, self)
        worker.finished_result.connect(self._on_repack_done)
        worker.failed.connect(self._on_repack_failed)
        self._pack_worker = worker
        worker.start()

    def _on_repack_done(self, res: dict[str, Any]) -> None:
        self.btn_repack.setEnabled(True)
        out_p = res.get("output_path", "")
        issues = res.get("qa_issue_count", 0)
        self.qa_summary_badge.setText(f"导出成功 · QA {issues} 项")
        self.qa_summary_badge.apply_tone("success", self._theme)
        self.log_message.emit("info", f"重打包导出完成: {out_p} (QA告警: {issues})")
        QMessageBox.information(
            self,
            "重打包导出完成",
            f"输出文件：{out_p}\n已译段落：{res.get('translated_paragraphs')}/{res.get('total_paragraphs')}\nQA 报告：{res.get('qa_report_path')}",
        )

    def _on_repack_failed(self, err: str) -> None:
        self.btn_repack.setEnabled(True)
        self.qa_summary_badge.setText("导出失败")
        self.qa_summary_badge.apply_tone("danger", self._theme)
        self.log_message.emit("error", f"重打包导出失败: {err}")
        QMessageBox.warning(self, "导出失败", err)

    def apply_theme(self, theme_name: str) -> None:
        self._theme = theme_name
        self.qa_summary_badge.apply_tone("neutral", theme_name)
        self.reload_current_chapter()


# ======================================================================
# Page 5: Advanced Settings & Subscribed Agent Workflow / MCP Export
# ======================================================================

class SettingsView(QWidget):
    """Advanced Punctuation, Web Search Sources, and Subscribed Agent Workflow / MCP Config Exporter."""

    config_saved = pyqtSignal(dict)
    log_message = pyqtSignal(str, str)

    def __init__(self, config: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._theme = "light"
        self._source_path: Path | None = None
        self._work_dir: Path | None = None
        self._active_client = "claude"
        self._source_checks: dict[str, QCheckBox] = {}
        self._client_buttons: dict[str, QPushButton] = {}

        self._build_ui()
        self._load_from_config()

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)

        container = QWidget()
        scroll.setWidget(container)

        root = QVBoxLayout(container)
        root.setContentsMargins(20, 18, 20, 22)
        root.setSpacing(14)

        title_lbl = QLabel("高级排版设置与订阅智能体工作流导出")
        title_lbl.setProperty("role", "title")
        sub_lbl = QLabel("微调中文标点排版引擎、百科检索源，并一键导出适用于 Claude Code / Codex / Antigravity / Cursor 的免 API Key 工作流包")
        sub_lbl.setProperty("role", "muted")
        sub_lbl.setWordWrap(True)
        root.addWidget(title_lbl)
        root.addWidget(sub_lbl)

        # Card 1: Punctuation & EPUB Rules
        punct_card = CardFrame()
        p_layout = QVBoxLayout(punct_card)
        p_layout.setContentsMargins(16, 14, 16, 14)
        p_layout.setSpacing(10)
        p_layout.addWidget(make_section_header("标点后处理与排版规则 (Pass 3 确定性清理)"))

        grid = QGridLayout()
        grid.setSpacing(10)
        self.chk_corner = QCheckBox("日文直角引号「」转中文弯引号“”")
        self.chk_ellipsis = QCheckBox("规范省略号……与破折号——（修剪多余标点空格）")
        self.chk_fullwidth = QCheckBox("剥离段首全角空格（\\u3000）")
        self.chk_halfwidth = QCheckBox("修复中英文混排句末半角标点（! ? , ; :）")
        grid.addWidget(self.chk_corner, 0, 0)
        grid.addWidget(self.chk_ellipsis, 0, 1)
        grid.addWidget(self.chk_fullwidth, 1, 0)
        grid.addWidget(self.chk_halfwidth, 1, 1)
        p_layout.addLayout(grid)

        mode_form = QFormLayout()
        mode_form.setHorizontalSpacing(14)
        mode_form.setVerticalSpacing(8)
        self.combo_double_corner = QComboBox()
        self.combo_double_corner.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_double_corner.setMinimumContentsLength(16)
        self.combo_double_corner.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_double_corner.addItem("语境识别：对话内转单引号‘’，叙述转书名号《》 (book_title)", "book_title")
        self.combo_double_corner.addItem("统一转为单引号‘’ (inner_quote)", "inner_quote")
        self.combo_double_corner.setMinimumHeight(32)
        mode_form.addRow("双直角引号『』:", self.combo_double_corner)

        self.combo_monologue = QComboBox()
        self.combo_monologue.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.combo_monologue.setMinimumContentsLength(16)
        self.combo_monologue.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.combo_monologue.addItem("剥离独立心理独白外层括号 (strip)", "strip")
        self.combo_monologue.addItem("保留心理独白括号 (keep)", "keep")
        self.combo_monologue.setMinimumHeight(32)
        mode_form.addRow("独立独白括号:", self.combo_monologue)
        p_layout.addLayout(mode_form)
        root.addWidget(punct_card)

        # Card 2: Web Lore Search Sources
        search_card = CardFrame()
        s_layout = QVBoxLayout(search_card)
        s_layout.setContentsMargins(16, 14, 16, 14)
        s_layout.setSpacing(10)
        s_layout.addWidget(make_section_header("官方设定联网检索源与参数 (Lore Search)"))

        src_grid = QGridLayout()
        src_grid.setSpacing(10)
        for idx, (src_id, src_label) in enumerate([
            ("bangumi", "Bangumi 番组计划"),
            ("wikipedia", "维基百科 (ja→zh)"),
            ("moegirl", "萌娘百科 Moegirl"),
            ("bing", "Bing 搜索"),
            ("ddg", "DuckDuckGo"),
        ]):
            chk = QCheckBox(src_label)
            self._source_checks[src_id] = chk
            src_grid.addWidget(chk, idx // 3, idx % 3)
        s_layout.addLayout(src_grid)

        self.chk_auto_uncertain = QCheckBox("抽词发现未知/低置信度专词时自动联网优先核验")
        s_layout.addWidget(self.chk_auto_uncertain)

        s_opts = QHBoxLayout()
        s_opts.setSpacing(12)
        s_opts.addWidget(QLabel("超时:"))
        self.spin_search_timeout = QSpinBox()
        self.spin_search_timeout.setRange(2, 30)
        self.spin_search_timeout.setSuffix(" 秒")
        self.spin_search_timeout.setMinimumHeight(32)
        s_opts.addWidget(self.spin_search_timeout)
        s_opts.addWidget(QLabel("专用代理:"))
        self.search_proxy_edit = QLineEdit()
        self.search_proxy_edit.setPlaceholderText("留空直连，如 http://127.0.0.1:7890")
        self.search_proxy_edit.setMinimumHeight(32)
        s_opts.addWidget(self.search_proxy_edit, 1)
        s_layout.addLayout(s_opts)

        save_row = QHBoxLayout()
        self.btn_save_cfg = QPushButton("保存高级设置到 config.yaml")
        self.btn_save_cfg.setProperty("variant", "primary")
        self.btn_save_cfg.setMinimumHeight(34)
        self.btn_save_cfg.clicked.connect(self._on_save_config)
        self.btn_reset_cfg = QPushButton("恢复默认设置")
        self.btn_reset_cfg.setMinimumHeight(34)
        self.btn_reset_cfg.clicked.connect(self._on_reset_config)
        self.cfg_status_lbl = QLabel("")
        self.cfg_status_lbl.setProperty("role", "muted")
        save_row.addWidget(self.btn_save_cfg)
        save_row.addWidget(self.btn_reset_cfg)
        save_row.addWidget(self.cfg_status_lbl, 1)
        s_layout.addLayout(save_row)
        root.addWidget(search_card)

        # Card 3: Subscribed Agent Workflow & MCP Export
        agent_card = CardFrame()
        a_layout = QVBoxLayout(agent_card)
        a_layout.setContentsMargins(16, 14, 16, 14)
        a_layout.setSpacing(10)
        a_layout.addWidget(
            make_section_header(
                "订阅智能体免 Key 工作流包 & MCP 配置导出",
                "直接调用您订阅的 Antigravity / Claude Code / Codex / Cursor 翻译整本书",
            )
        )

        client_row = QHBoxLayout()
        client_row.setSpacing(8)
        self._client_group = QButtonGroup(self)
        self._client_group.setExclusive(True)
        for cid, cname in [
            ("claude", "Claude Code"),
            ("codex", "Codex CLI"),
            ("antigravity", "Antigravity"),
            ("cursor", "Cursor"),
            ("cli", "纯命令行 Agent CLI"),
        ]:
            btn = QPushButton(cname)
            btn.setCheckable(True)
            btn.setProperty("chip", "true")
            btn.setMinimumHeight(30)
            if cid == "claude":
                btn.setChecked(True)
            btn.clicked.connect(lambda _, c=cid: self._select_client(c))
            self._client_group.addButton(btn)
            self._client_buttons[cid] = btn
            client_row.addWidget(btn)
        client_row.addStretch(1)
        a_layout.addLayout(client_row)

        self.mcp_preview = QPlainTextEdit()
        self.mcp_preview.setReadOnly(True)
        self.mcp_preview.setMinimumHeight(180)
        self.mcp_preview.setProperty("role", "log")
        a_layout.addWidget(self.mcp_preview)

        act_row = QHBoxLayout()
        act_row.setSpacing(10)
        self.btn_copy_mcp = QPushButton("复制当前 MCP 配置")
        self.btn_copy_mcp.setMinimumHeight(34)
        self.btn_copy_mcp.clicked.connect(self._on_copy_mcp)

        self.btn_copy_prompt = QPushButton("复制订阅智能体接管提示词")
        self.btn_copy_prompt.setMinimumHeight(34)
        self.btn_copy_prompt.clicked.connect(self._on_copy_prompt)

        self.btn_export_bundle = QPushButton("导出智能体工作流包 (含 SKILL + MCP + 词表)")
        self.btn_export_bundle.setProperty("variant", "primary")
        self.btn_export_bundle.setMinimumHeight(34)
        self.btn_export_bundle.clicked.connect(self._on_export_bundle)

        act_row.addWidget(self.btn_copy_mcp)
        act_row.addWidget(self.btn_copy_prompt)
        act_row.addWidget(self.btn_export_bundle)
        act_row.addStretch(1)
        a_layout.addLayout(act_row)

        root.addWidget(agent_card)
        root.addStretch(1)

    # ------------------------------------------------------------------
    # Config Load / Save
    # ------------------------------------------------------------------

    def _load_from_config(self) -> None:
        punct = self._config.get("punctuation") or {}
        self.chk_corner.setChecked(bool(punct.get("convert_corner_brackets", True)))
        self.chk_ellipsis.setChecked(bool(punct.get("normalize_ellipsis_and_dash", True)))
        self.chk_fullwidth.setChecked(bool(punct.get("strip_leading_fullwidth_space", True)))
        self.chk_halfwidth.setChecked(bool(punct.get("fix_mixed_halfwidth_punct", True)))

        dc_idx = self.combo_double_corner.findData(str(punct.get("double_corner_mode", "book_title")))
        self.combo_double_corner.setCurrentIndex(max(0, dc_idx))
        mp_idx = self.combo_monologue.findData(str(punct.get("monologue_paren_mode", "strip")))
        self.combo_monologue.setCurrentIndex(max(0, mp_idx))

        search = self._config.get("search") or {}
        enabled_sources = set(search.get("sources") or ["bangumi", "wikipedia", "moegirl", "bing", "ddg"])
        for sid, chk in self._source_checks.items():
            chk.setChecked(sid in enabled_sources)
        self.chk_auto_uncertain.setChecked(bool(search.get("auto_lookup_uncertain", True)))
        self.spin_search_timeout.setValue(int(search.get("timeout_sec", 6)))
        self.search_proxy_edit.setText(str(search.get("proxy", "") or ""))
        self._refresh_mcp_preview()

    def _on_save_config(self) -> None:
        punct = self._config.setdefault("punctuation", {})
        punct["convert_corner_brackets"] = self.chk_corner.isChecked()
        punct["normalize_ellipsis_and_dash"] = self.chk_ellipsis.isChecked()
        punct["strip_leading_fullwidth_space"] = self.chk_fullwidth.isChecked()
        punct["fix_mixed_halfwidth_punct"] = self.chk_halfwidth.isChecked()
        punct["double_corner_mode"] = str(self.combo_double_corner.currentData() or "book_title")
        punct["monologue_paren_mode"] = str(self.combo_monologue.currentData() or "strip")

        search = self._config.setdefault("search", {})
        chosen_sources = [sid for sid, chk in self._source_checks.items() if chk.isChecked()]
        search["sources"] = chosen_sources or ["bangumi", "wikipedia", "moegirl"]
        search["auto_lookup_uncertain"] = self.chk_auto_uncertain.isChecked()
        search["timeout_sec"] = int(self.spin_search_timeout.value())
        search["proxy"] = self.search_proxy_edit.text().strip()

        saved_path = save_config(self._config)
        self.cfg_status_lbl.setText(f"已保存到 {saved_path}")
        self.config_saved.emit(self._config)
        self.log_message.emit("info", f"已保存高级设置到 {saved_path}")

    def _on_reset_config(self) -> None:
        self._config["punctuation"] = copy.deepcopy(DEFAULT_CONFIG["punctuation"])
        self._config["search"] = copy.deepcopy(DEFAULT_CONFIG["search"])
        self._load_from_config()
        self.cfg_status_lbl.setText("已恢复默认设置（点击保存写入 config.yaml）")

    # ------------------------------------------------------------------
    # Subscribed Agent MCP & Bundle Export
    # ------------------------------------------------------------------

    def set_book_paths(self, source_path: Path | None, work_dir: Path | None) -> None:
        self._source_path = source_path
        self._work_dir = work_dir
        self._refresh_mcp_preview()

    def _repo_root(self) -> Path:
        return Path(__file__).resolve().parent.parent.parent

    def _select_client(self, client_id: str) -> None:
        self._active_client = client_id
        self._refresh_mcp_preview()

    def _build_mcp_json_dict(self) -> dict[str, Any]:
        py_exe = sys.executable
        repo_root = str(self._repo_root())
        return {
            "mcpServers": {
                "sumiwataru": {
                    "command": py_exe,
                    "args": ["-m", "sumiwataru.mcp_server"],
                    "cwd": repo_root,
                    "env": {
                        "PYTHONUTF8": "1",
                    },
                }
            }
        }

    def _refresh_mcp_preview(self) -> None:
        py_exe = sys.executable
        repo_root = str(self._repo_root())
        book_arg = str(self._source_path) if self._source_path else "path/to/novel.epub"

        if self._active_client == "codex":
            text = (
                "# 添加到 ~/.codex/config.toml\n"
                "[mcp_servers.sumiwataru]\n"
                f'command = "{py_exe.replace(chr(92), "/")}"\n'
                'args = ["-m", "sumiwataru.mcp_server"]\n'
                f'cwd = "{repo_root.replace(chr(92), "/")}"\n'
            )
        elif self._active_client == "cli":
            work_arg = str(self._work_dir) if self._work_dir else "work/<书名>"
            text = (
                "# 无需 API Key，任意订阅智能体直接调用 CLI 子命令：\n"
                f'"{py_exe}" translate_epub.py agent init "{book_arg}" --preset lucid_grace\n'
                f'"{py_exe}" translate_epub.py agent lookup-lore --work-dir "{work_arg}"\n'
                f'"{py_exe}" translate_epub.py agent next --work-dir "{work_arg}"\n'
                f'"{py_exe}" translate_epub.py agent submit --work-dir "{work_arg}" --chapter <href> --translations-file batch_zh.json\n'
                f'"{py_exe}" translate_epub.py agent pack --work-dir "{work_arg}"\n'
            )
        else:
            header_map = {
                "claude": "# Claude Code (.mcp.json 或 claude mcp add-json)\n",
                "antigravity": "# Antigravity MCP 配置 (mcp_config.json)\n",
                "cursor": "# Cursor (.cursor/mcp.json)\n",
            }
            text = header_map.get(self._active_client, "") + json.dumps(
                self._build_mcp_json_dict(),
                ensure_ascii=False,
                indent=2,
            )
        self.mcp_preview.setPlainText(text)

    def _build_agent_prompt(self) -> str:
        book_path = str(self._source_path) if self._source_path else "<输入EPUB或TXT路径>"
        work_dir = str(self._work_dir) if self._work_dir else "work/<书名>"
        preset = str((self._config.get("style") or {}).get("active_preset", "lucid_grace"))
        return (
            f"请使用 澄渡 · Sumiwataru MCP 工具（或 `translate_epub.py agent` CLI）为我整本翻译轻小说：\n"
            f"- 源文件：{book_path}\n"
            f"- 工作目录：{work_dir}\n"
            f"- 文风预设：{preset}\n\n"
            "请严格按以下四步推进：\n"
            "1. 调用 `init_book` 初始化书籍与章节分块；\n"
            "2. 扫描全书人物与关键专有名词，调用 `lookup_official_lore` 优先联网检索 Bangumi / Wikipedia / 萌娘百科 的官方中文译名，再调用 `update_glossary` 锁定词表；\n"
            "3. 循环调用 `get_next_translation_batch` 逐批获取原文、上下文与文风规范，运用自身推理完成清澄灵气的中文译文并调用 `submit_translation_batch` 提交（注意自查 QA 告警）；\n"
            "4. 全部章节完成后调用 `pack_translated_book` 导出横排中文 EPUB/TXT 与 qa_report.md。\n"
        )

    def _on_copy_mcp(self) -> None:
        QApplication.clipboard().setText(self.mcp_preview.toPlainText())
        self.cfg_status_lbl.setText("已复制 MCP 配置到剪贴板")

    def _on_copy_prompt(self) -> None:
        QApplication.clipboard().setText(self._build_agent_prompt())
        self.cfg_status_lbl.setText("已复制订阅智能体接管提示词到剪贴板")

    def _on_export_bundle(self) -> None:
        target_str = QFileDialog.getExistingDirectory(
            self,
            "选择智能体工作流包导出目录",
            str(self._work_dir or self._repo_root()),
        )
        if not target_str:
            return
        bundle_dir = Path(target_str) / "sumiwataru-agent-bundle"
        bundle_dir.mkdir(parents=True, exist_ok=True)

        # 1. MCP configs
        (bundle_dir / "mcp_config.json").write_text(
            json.dumps(self._build_mcp_json_dict(), ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        py_exe = sys.executable.replace("\\", "/")
        repo_root = str(self._repo_root()).replace("\\", "/")
        (bundle_dir / "codex_mcp.toml").write_text(
            f'[mcp_servers.sumiwataru]\ncommand = "{py_exe}"\nargs = ["-m", "sumiwataru.mcp_server"]\ncwd = "{repo_root}"\n',
            encoding="utf-8",
        )

        # 2. Agent Prompt
        (bundle_dir / "AGENT_PROMPT.md").write_text(self._build_agent_prompt(), encoding="utf-8")

        # 3. Copy SKILL.md if present, else generate concise guide
        skill_src = self._repo_root() / "skills" / "sumiwataru-translate" / "SKILL.md"
        if skill_src.is_file():
            shutil.copy2(skill_src, bundle_dir / "SKILL.md")
        else:
            (bundle_dir / "SKILL.md").write_text(
                "# 澄渡 · Sumiwataru Subscribed Agent Skill\n\n" + self._build_agent_prompt(),
                encoding="utf-8",
            )

        # 4. Pre-initialize workspace or export glossary snapshot if book is loaded
        if self._source_path is not None and self._source_path.is_file():
            work_target = self._work_dir or (bundle_dir / "work" / self._source_path.stem)
            if not (work_target / "manifest.json").is_file():
                try:
                    init_book_workspace(
                        self._source_path,
                        work_dir=work_target,
                        preset=str((self._config.get("style") or {}).get("active_preset", "lucid_grace")),
                    )
                except Exception:
                    pass
            if (work_target / "glossary.json").is_file():
                shutil.copy2(work_target / "glossary.json", bundle_dir / "glossary_snapshot.json")

        self.cfg_status_lbl.setText(f"工作流包已导出到 {bundle_dir}")
        self.log_message.emit("info", f"已导出智能体工作流包: {bundle_dir}")
        QMessageBox.information(
            self,
            "智能体工作流包导出成功",
            f"已导出到：\n{bundle_dir}\n\n包含：\n- mcp_config.json (Claude Code / Antigravity / Cursor)\n- codex_mcp.toml (Codex CLI)\n- SKILL.md\n- AGENT_PROMPT.md",
        )

    def apply_theme(self, theme_name: str) -> None:
        self._theme = theme_name
