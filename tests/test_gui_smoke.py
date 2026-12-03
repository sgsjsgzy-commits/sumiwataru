"""Offscreen PyQt6 GUI smoke & visual verification tests for all 5 Sumiwataru pages."""

from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import sumiwataru.gui  # noqa: F401  # Ensures Qt6 DLL path is configured on Windows
    from PyQt6.QtCore import QEventLoop, QTimer
    from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
    from sumiwataru.gui.app import MainWindow
    PYQT6_AVAILABLE = True
except Exception:  # pragma: no cover
    PYQT6_AVAILABLE = False

from sumiwataru.config import DEFAULT_CONFIG, deep_merge
from sumiwataru.epub_io import repack_epub
from sumiwataru.pipeline import TranslationEvent


BRAIN_SCREENSHOT_DIR = Path(
    r"C:\Users\段奇\.gemini\antigravity\brain\9f24d9af-83e3-4420-9fb5-c06a22b5a280"
)


def _get_screenshot_dir(fallback_dir: Path) -> Path:
    env_dir = os.environ.get("SUMIWATARU_GUI_SCREENSHOT_DIR", "").strip()
    if env_dir:
        out = Path(env_dir)
        out.mkdir(parents=True, exist_ok=True)
        return out
    if BRAIN_SCREENSHOT_DIR.parent.exists():
        BRAIN_SCREENSHOT_DIR.mkdir(parents=True, exist_ok=True)
        return BRAIN_SCREENSHOT_DIR
    return fallback_dir


def _build_demo_epub(epub_path: Path) -> Path:
    src_dir = epub_path.parent / (epub_path.stem + "_src")
    if src_dir.exists():
        shutil.rmtree(src_dir)
    (src_dir / "META-INF").mkdir(parents=True)
    (src_dir / "OEBPS" / "Text").mkdir(parents=True)
    (src_dir / "OEBPS" / "Styles").mkdir(parents=True)

    (src_dir / "mimetype").write_bytes(b"application/epub+zip")
    (src_dir / "META-INF" / "container.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "Styles" / "vertical.css").write_text(
        "body { writing-mode: vertical-rl; }\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "content.opf").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="BookId">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        "    <dc:title>星屑の剣と銀の少女</dc:title>\n"
        "    <dc:creator>栞流テスト作家</dc:creator>\n"
        "    <dc:language>ja</dc:language>\n"
        "  </metadata>\n"
        "  <manifest>\n"
        '    <item id="css" href="Styles/vertical.css" media-type="text/css"/>\n'
        '    <item id="ch1" href="Text/ch1.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="ch2" href="Text/ch2.xhtml" media-type="application/xhtml+xml"/>\n'
        "  </manifest>\n"
        '  <spine page-progression-direction="rtl">\n'
        '    <itemref idref="ch1"/>\n'
        '    <itemref idref="ch2"/>\n'
        "  </spine>\n"
        "</package>\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "Text" / "ch1.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ja" lang="ja">\n'
        "<head><title>第一章　星降る夜</title></head>\n"
        "<body>\n"
        "  <h1>第一章　星降る夜</h1>\n"
        "  <p>「待って、莉乃！」</p>\n"
        "  <p>彼女は蒼穹の剣を見つめた。</p>\n"
        "</body>\n"
        "</html>\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "Text" / "ch2.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ja" lang="ja">\n'
        "<head><title>第二章　王都の暁</title></head>\n"
        "<body>\n"
        "  <h1>第二章　王都の暁</h1>\n"
        "  <p>東の空が淡く色づき始めた。</p>\n"
        "</body>\n"
        "</html>\n",
        encoding="utf-8",
    )
    repack_epub(src_dir, epub_path)
    shutil.rmtree(src_dir)
    return epub_path


def _start_gui_mock_server() -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            self._send(200, {"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]})

        def do_POST(self) -> None:  # noqa: N802
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            msgs = body.get("messages") or []
            user_text = str(msgs[-1].get("content") or "") if msgs else ""
            if user_text.strip() == "Reply OK.":
                reply = "OK"
            else:
                reply = json.dumps({"P0001": "第一章 星降之夜", "P0002": "“等等，莉乃！”", "P0003": "她凝视着苍穹之剑。"}, ensure_ascii=False)
            self._send(
                200,
                {
                    "id": "chatcmpl_gui",
                    "choices": [{"index": 0, "message": {"role": "assistant", "content": reply}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 25},
                },
            )

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    host, port = srv.server_address
    return srv, th, f"http://{host}:{port}/v1"


@unittest.skipUnless(PYQT6_AVAILABLE, "PyQt6 not installed in this Python interpreter")
class TestGuiSmoke(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    @staticmethod
    def _pump_events(ms: int = 80) -> None:
        loop = QEventLoop()
        QTimer.singleShot(ms, loop.quit)
        loop.exec()

    @staticmethod
    def _wait_for_worker(worker: Any, timeout_ms: int = 5000) -> None:
        if worker is None:
            return
        deadline_loop = QEventLoop()
        QTimer.singleShot(timeout_ms, deadline_loop.quit)
        if hasattr(worker, "finished"):
            worker.finished.connect(deadline_loop.quit)
        if worker.isRunning():
            deadline_loop.exec()
        TestGuiSmoke._pump_events(60)

    def _assert_no_button_clipping(self, widget: Any, page_name: str) -> None:
        for btn in widget.findChildren(QPushButton):
            if not btn.isVisible():
                continue
            text = btn.text().strip()
            if not text:
                continue
            hint_w = btn.sizeHint().width()
            actual_w = btn.width()
            # Ensure visible buttons have reasonable non-collapsed width
            self.assertGreater(actual_w, 24, f"[{page_name}] Button collapsed: {text!r}")
            self.assertGreaterEqual(
                actual_w + 18,
                min(hint_w, 120),
                f"[{page_name}] Button severely clipped: {text!r} actual={actual_w} hint={hint_w}",
            )
        for lbl in widget.findChildren(QLabel):
            if not lbl.isVisible():
                continue
            if lbl.text().strip():
                self.assertGreater(lbl.height(), 0, f"[{page_name}] Label height 0: {lbl.text()!r}")

    def test_all_five_pages_signals_themes_and_screenshots(self) -> None:
        srv, th, base_url = _start_gui_mock_server()
        old_profiles_env = os.environ.get("SUMIWATARU_PROFILES_PATH")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                os.environ["SUMIWATARU_PROFILES_PATH"] = str(tmp_path / "profiles.json")
                shot_dir = _get_screenshot_dir(tmp_path)

                cfg = deep_merge(
                    copy.deepcopy(DEFAULT_CONFIG),
                    {
                        "pipeline": {"mode": "turbo", "concurrency": 4, "enable_web_lore_search": False},
                        "search": {"enabled": False},
                    },
                )
                demo_epub = _build_demo_epub(tmp_path / "demo_book.epub")

                with patch("sumiwataru.gui.views_review.save_config", side_effect=lambda c, path=None: tmp_path / "saved_config.yaml"):
                    win = MainWindow(config=cfg)
                    win.resize(1280, 820)
                    win.show()
                    self._pump_events(120)
                    self.assertIn("澄渡 · Sumiwataru", win.windowTitle())
                    self.assertIn("清澄灵气流日语轻小说 EPUB 翻译器", win.windowTitle())

                    # 1. API Page: apply preset, configure local mock endpoint, test async connection
                    win.switch_page(1)
                    self._pump_events(80)
                    self.assertEqual(win.get_current_page_index(), 1)
                    win.api_view._apply_provider_preset("deepseek")
                    win.api_view.base_url_edit.setText(base_url)
                    win.api_view.api_key_edit.setText("sk-gui-smoke")
                    win.api_view._on_save_profile()
                    win.api_view._on_test_connection()
                    self._wait_for_worker(win.api_view._test_worker)
                    self.assertIn("成功", win.api_view.test_badge.text() + win.api_view.test_detail_label.text())
                    self._assert_no_button_clipping(win, "API")
                    shot_api = shot_dir / "gui_verify_02_api.png"
                    win.grab().save(str(shot_api))
                    self.assertTrue(shot_api.is_file())

                    # 2. Studio Page: load synthetic EPUB, verify metadata, simulate live bilingual stream
                    win.switch_page(0)
                    win.studio_view.load_book_path(str(demo_epub))
                    self._wait_for_worker(win.studio_view._load_worker)
                    self._pump_events(120)
                    self.assertIn("星屑の剣と銀の少女", win.studio_view.book_title_lbl.text())
                    self.assertEqual(win.studio_view.chapter_table.rowCount(), 2)
                    win.studio_view._on_coalesced_events(
                        [
                            TranslationEvent(
                                kind="chunk",
                                message="Ch 01 chunk 1 完成",
                                chapter_index=1,
                                total_chapters=2,
                                chapter_href="Text/ch1.xhtml",
                                completed_chunks=1,
                                total_chunks=2,
                                chars_done=120,
                                total_chars=240,
                                prompt_tokens=310,
                                completion_tokens=145,
                                active_workers=4,
                                sample_jp="「待って、莉乃！」",
                                sample_zh="“等等，莉乃！”",
                            )
                        ]
                    )
                    self._pump_events(80)
                    self.assertIn("等等，莉乃！", win.studio_view.bilingual_feed.toPlainText())
                    self.assertEqual(win.studio_view.lbl_tokens.text(), "455")
                    self._assert_no_button_clipping(win, "Studio")
                    shot_studio = shot_dir / "gui_verify_01_studio.png"
                    win.grab().save(str(shot_studio))
                    self.assertTrue(shot_studio.is_file())

                    # 3. Glossary Page: seed character & official/AI terms, verify tables & filtering
                    state = win.studio_view._state
                    self.assertIsNotNone(state)
                    state.upsert_character(
                        "莉乃",
                        zh_name="莉乃",
                        gender="女",
                        first_person="私",
                        speech_style="清澈倔强",
                        source="official_web",
                        evidence_url="https://bgm.tv/character/1001",
                        locked=True,
                    )
                    state.upsert_term(
                        "蒼穹の剣",
                        zh_name="苍穹之剑",
                        category="item",
                        source="ai",
                        confidence="uncertain",
                    )
                    # Seed chapter cache with 1 clean paragraph and 1 QA-flagged paragraph for Review page
                    state.save_chapter_cache(
                        "Text/ch1.xhtml",
                        {
                            "P0001": {"jp": "第一章　星降る夜", "final": "第一章 星降之夜"},
                            "P0002": {"jp": "「待って、莉乃！」", "final": "“等等，莉乃！”"},
                            "P0003": {"jp": "彼女は蒼穹の剣を見つめた。", "final": "彼女は未闭合引号“测试"},
                        },
                    )

                    win.switch_page(2)
                    self._pump_events(100)
                    self.assertGreaterEqual(win.glossary_view.char_table.rowCount(), 1)
                    self.assertGreaterEqual(win.glossary_view.term_table.rowCount(), 1)
                    self._assert_no_button_clipping(win, "Glossary")
                    shot_glossary = shot_dir / "gui_verify_03_glossary.png"
                    win.grab().save(str(shot_glossary))
                    self.assertTrue(shot_glossary.is_file())

                    # 4. Review Page: verify chapter paragraphs, QA badge/filter, and side-by-side editor
                    win.switch_page(3)
                    self._pump_events(100)
                    self.assertEqual(win.review_view.para_table.rowCount(), 3)
                    win.review_view._set_qa_filter("issues")
                    self._pump_events(60)
                    self.assertEqual(win.review_view.para_table.rowCount(), 1)
                    win.review_view._set_qa_filter("all")
                    self._pump_events(60)
                    self.assertEqual(win.review_view.para_table.rowCount(), 3)
                    self._assert_no_button_clipping(win, "Review")
                    shot_review = shot_dir / "gui_verify_04_review.png"
                    win.grab().save(str(shot_review))
                    self.assertTrue(shot_review.is_file())

                    # 5. Settings Page: verify config save signal, MCP preview, and Dark theme toggle
                    win.switch_page(4)
                    self._pump_events(100)
                    win.settings_view._select_client("claude")
                    self.assertIn("sumiwataru.mcp_server", win.settings_view.mcp_preview.toPlainText())
                    win.settings_view._on_save_config()
                    self.assertIn("已保存", win.settings_view.cfg_status_lbl.text())
                    self._assert_no_button_clipping(win, "Settings")
                    shot_settings = shot_dir / "gui_verify_05_settings.png"
                    win.grab().save(str(shot_settings))
                    self.assertTrue(shot_settings.is_file())

                    # Toggle Dark Mode on Studio
                    win.toggle_theme()
                    win.switch_page(0)
                    self._pump_events(100)
                    shot_dark = shot_dir / "gui_verify_06_studio_dark.png"
                    win.grab().save(str(shot_dark))
                    self.assertTrue(shot_dark.is_file())

                    win.close()
        finally:
            if old_profiles_env is None:
                os.environ.pop("SUMIWATARU_PROFILES_PATH", None)
            else:
                os.environ["SUMIWATARU_PROFILES_PATH"] = old_profiles_env
            srv.shutdown()
            srv.server_close()
            th.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
