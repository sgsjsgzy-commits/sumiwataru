"""End-to-end tests for subscribed Agent Workflow (Python API, CLI, and live MCP stdio server)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sumiwataru import agent_workflow
from sumiwataru.epub_io import repack_epub


def _build_minimal_epub(epub_path: Path) -> Path:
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
    (src_dir / "OEBPS" / "Styles" / "style.css").write_text(
        "body { writing-mode: vertical-rl; }\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "content.opf").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="BookId">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        "    <dc:title>テスト魔法学院</dc:title>\n"
        "    <dc:creator>著者名</dc:creator>\n"
        "    <dc:language>ja</dc:language>\n"
        "  </metadata>\n"
        "  <manifest>\n"
        '    <item id="css" href="Styles/style.css" media-type="text/css"/>\n'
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
        "<head><title>第一章</title></head>\n"
        "<body>\n"
        "  <h1>第一章　入学</h1>\n"
        "  <p>「おはよう、<ruby>莉乃<rt>りの</rt></ruby>」</p>\n"
        "</body>\n"
        "</html>\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "Text" / "ch2.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ja" lang="ja">\n'
        "<head><title>第二章</title></head>\n"
        "<body>\n"
        "  <h1>第二章　試練</h1>\n"
        "  <p>星屑の杖が光った。</p>\n"
        "</body>\n"
        "</html>\n",
        encoding="utf-8",
    )
    repack_epub(src_dir, epub_path)
    shutil.rmtree(src_dir)
    return epub_path


class TestAgentWorkflowAndMCP(unittest.TestCase):
    def test_python_api_full_workflow_epub_and_txt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            epub_in = _build_minimal_epub(tmp_path / "book.epub")
            work_dir = tmp_path / "work_epub"

            init_res = agent_workflow.init_book_workspace(
                epub_in,
                work_dir=work_dir,
                preset="lucid_grace",
                strip_furigana=True,
                bilingual=False,
                chunk_max_chars=2000,
            )
            self.assertEqual(init_res["status"], "ok")
            self.assertEqual(init_res["total_chapters"], 2)
            self.assertEqual(init_res["total_paragraphs"], 4)

            upd = agent_workflow.update_glossary_entries(
                work_dir,
                characters={"莉乃": {"zh_name": "莉乃", "gender": "女", "first_person": "私"}},
                terms={"星屑の杖": {"zh_name": "星尘之杖", "category": "item"}},
                lock=True,
            )
            self.assertEqual(upd["updated_characters"], 1)
            self.assertEqual(upd["updated_terms"], 1)

            # Mock network during lookup_official_lore
            with patch("sumiwataru.lore_search.LoreSearcher.search_term") as mock_search:
                from sumiwataru.lore_search import LoreResult

                mock_search.return_value = LoreResult(
                    jp_term="テスト魔法学院",
                    zh_name="测试魔法学院",
                    status="official_found",
                    source="bangumi",
                    evidence_url="https://bgm.tv/subject/1",
                )
                lore_res = agent_workflow.lookup_official_lore(work_dir, terms=["テスト魔法学院"])
                self.assertEqual(lore_res["official_found_count"], 1)

            # Pull & submit chapter 1
            b1 = agent_workflow.get_next_batch(work_dir, batch_chunks=1)
            self.assertEqual(b1["status"], "pending")
            self.assertEqual(b1["chapter_href"], "Text/ch1.xhtml")
            self.assertIn("莉乃", b1["glossary_text"])
            s1 = agent_workflow.submit_translation_batch(
                work_dir,
                b1["chapter_href"],
                {"P0001": "第一章 入学", "P0002": "「早上好，莉乃」"},
                summary="莉乃入学。",
            )
            self.assertEqual(s1["accepted_count"], 2)
            # Deterministic punctuation converted 「」 to “”
            self.assertEqual(s1["cleaned_translations"]["P0002"], "“早上好，莉乃”")
            self.assertEqual(s1["qa_issue_count"], 0)
            self.assertEqual(s1["style_hint_count"], 0)
            self.assertEqual(s1["style_hints"], [])

            # Pull & submit chapter 2 (verify rolling summary carried forward!)
            b2 = agent_workflow.get_next_batch(work_dir, batch_chunks=1)
            self.assertEqual(b2["chapter_href"], "Text/ch2.xhtml")
            self.assertIn("莉乃入学", b2["recent_summaries"])
            s2 = agent_workflow.submit_translation_batch(
                work_dir,
                b2["chapter_href"],
                {"P0001": "第二章 试炼", "P0002": "星尘之杖亮了起来。"},
                summary="试炼开始。",
            )
            self.assertEqual(s2["qa_issue_count"], 0)
            self.assertEqual(s2["style_hint_count"], 0)

            b_done = agent_workflow.get_next_batch(work_dir)
            self.assertTrue(b_done["done"])
            self.assertEqual(b_done["status"], "completed")

            status = agent_workflow.get_workflow_status(work_dir)
            self.assertEqual(status["progress_pct"], 100.0)
            self.assertEqual(status["qa_issue_count"], 0)

            out_epub = tmp_path / "book_zh.epub"
            pack_res = agent_workflow.pack_translated_book(work_dir, output_path=out_epub)
            self.assertTrue(out_epub.is_file())
            self.assertTrue(Path(pack_res["qa_report_path"]).is_file())
            with zipfile.ZipFile(out_epub, "r") as zf:
                self.assertEqual(zf.infolist()[0].filename, "mimetype")
                self.assertEqual(zf.infolist()[0].compress_type, zipfile.ZIP_STORED)
                ch1_out = zf.read("OEBPS/Text/ch1.xhtml").decode("utf-8")
                self.assertIn("“早上好，莉乃”", ch1_out)
                css_out = zf.read("OEBPS/Styles/style.css").decode("utf-8")
                self.assertIn("horizontal-tb", css_out)
                opf_out = zf.read("OEBPS/content.opf").decode("utf-8")
                self.assertIn('page-progression-direction="ltr"', opf_out)

    def test_mcp_server_stdio_jsonrpc_subprocess_end_to_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            txt_in = tmp_path / "novel.txt"
            txt_in.write_text("第一章　出会い\n星が降る夜だった。\n", encoding="utf-8")
            work_dir = tmp_path / "mcp_work"
            out_txt = tmp_path / "novel_zh.txt"

            proc = subprocess.Popen(
                [sys.executable, "-m", "sumiwataru.mcp_server"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            assert proc.stdin is not None and proc.stdout is not None

            def rpc(req_id: int | None, method: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
                msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
                if req_id is not None:
                    msg["id"] = req_id
                if params is not None:
                    msg["params"] = params
                proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
                proc.stdin.flush()
                if req_id is None:
                    return None
                line = proc.stdout.readline()
                self.assertTrue(line, f"EOF waiting for response to {method}")
                return json.loads(line)

            try:
                init_resp = rpc(1, "initialize", {"protocolVersion": "2024-11-05"})
                self.assertIsNotNone(init_resp)
                self.assertEqual(init_resp["result"]["serverInfo"]["name"], "sumiwataru")
                self.assertEqual(init_resp["result"]["serverInfo"]["title"], "澄渡 · Sumiwataru")
                rpc(None, "notifications/initialized")

                tools_resp = rpc(2, "tools/list", {})
                tool_names = {t["name"] for t in tools_resp["result"]["tools"]}
                self.assertEqual(
                    tool_names,
                    {
                        "init_book",
                        "get_book_status",
                        "scan_book_entities",
                        "lookup_official_lore",
                        "update_glossary",
                        "get_next_translation_batch",
                        "submit_translation_batch",
                        "pack_translated_book",
                    },
                )

                def call_tool(req_id: int, name: str, args: dict[str, Any]) -> dict[str, Any]:
                    resp = rpc(req_id, "tools/call", {"name": name, "arguments": args})
                    self.assertFalse(resp["result"]["isError"], resp)
                    return json.loads(resp["result"]["content"][0]["text"])

                init_out = call_tool(
                    3,
                    "init_book",
                    {"input_path": str(txt_in), "work_dir": str(work_dir), "preset": "crisp_modern"},
                )
                self.assertEqual(init_out["source_type"], "txt")
                self.assertEqual(init_out["total_paragraphs"], 2)

                upd_out = call_tool(
                    4,
                    "update_glossary",
                    {"work_dir": str(work_dir), "terms": {"星": "星辰"}, "lock": True},
                )
                self.assertEqual(upd_out["updated_terms"], 1)

                batch_out = call_tool(5, "get_next_translation_batch", {"work_dir": str(work_dir)})
                self.assertEqual(batch_out["status"], "pending")
                ch_href = batch_out["chapter_href"]

                sub_out = call_tool(
                    6,
                    "submit_translation_batch",
                    {
                        "work_dir": str(work_dir),
                        "chapter_href": ch_href,
                        "translations": {"P0001": "第一章 相逢", "P0002": "那是一个群星坠落的夜晚。"},
                        "summary": "相逢之夜。",
                    },
                )
                self.assertEqual(sub_out["remaining_paragraphs"], 0)
                self.assertEqual(sub_out["qa_issue_count"], 0)
                self.assertEqual(sub_out["style_hint_count"], 0)
                self.assertEqual(sub_out["style_hints"], [])

                status_out = call_tool(7, "get_book_status", {"work_dir": str(work_dir)})
                self.assertEqual(status_out["progress_pct"], 100.0)

                pack_out = call_tool(
                    8,
                    "pack_translated_book",
                    {"work_dir": str(work_dir), "output_path": str(out_txt)},
                )
                self.assertTrue(out_txt.is_file())
                self.assertIn("那是一个群星坠落的夜晚。", out_txt.read_text(encoding="utf-8"))
                self.assertTrue(Path(pack_out["qa_report_path"]).is_file())
            finally:
                proc.stdin.close()
                rc = proc.wait(timeout=5)
                stderr_out = proc.stderr.read()
                proc.stdout.close()
                proc.stderr.close()
                self.assertEqual(rc, 0, f"MCP server exited {rc}: {stderr_out}")

    def test_cli_agent_subcommands_end_to_end(self) -> None:
        import io
        from contextlib import redirect_stdout
        import translate_epub

        repo_root = Path(__file__).resolve().parent.parent
        cli_script = repo_root / "translate_epub.py"

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            epub_in = _build_minimal_epub(tmp_path / "cli_book.epub")
            work_dir = tmp_path / "cli_work"
            out_epub = tmp_path / "cli_zh.epub"

            def run_cli(*cli_args: str) -> dict[str, Any]:
                proc = subprocess.run(
                    [sys.executable, str(cli_script), *cli_args],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    cwd=str(repo_root),
                )
                self.assertEqual(proc.returncode, 0, f"CLI failed ({cli_args}): {proc.stderr}\n{proc.stdout}")
                return json.loads(proc.stdout)

            init_out = run_cli("agent", "init", str(epub_in), "-w", str(work_dir), "--preset", "lucid_grace")
            self.assertEqual(init_out["status"], "ok")
            self.assertEqual(init_out["total_chapters"], 2)

            # Test lookup-lore CLI handler with mocked network search
            with patch("sumiwataru.lore_search.LoreSearcher.search_term") as mock_search:
                from sumiwataru.lore_search import LoreResult

                mock_search.return_value = LoreResult(
                    jp_term="テスト魔法学院",
                    zh_name="测试魔法学院",
                    status="official_found",
                    source="bangumi",
                    evidence_url="https://bgm.tv/subject/1",
                )
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = translate_epub.main(
                        ["agent", "lookup-lore", "-w", str(work_dir), "--terms", "テスト魔法学院"]
                    )
                self.assertEqual(rc, 0)
                lore_out = json.loads(buf.getvalue())
                self.assertEqual(lore_out["official_found_count"], 1)

            upd_out = run_cli(
                "agent",
                "update-glossary",
                "-w",
                str(work_dir),
                "--characters-json",
                json.dumps({"莉乃": "莉乃"}, ensure_ascii=False),
                "--terms-json",
                json.dumps({"星屑の杖": "星尘之杖"}, ensure_ascii=False),
            )
            self.assertEqual(upd_out["updated_characters"], 1)
            self.assertEqual(upd_out["updated_terms"], 1)

            while True:
                nxt = run_cli("agent", "next", "-w", str(work_dir))
                if nxt.get("done"):
                    break
                ch_href = nxt["chapter_href"]
                trans = {p["pid"]: f"中文段落_{p['pid']}" for p in nxt["paragraphs"]}
                sub = run_cli(
                    "agent",
                    "submit",
                    "-w",
                    str(work_dir),
                    "--chapter-href",
                    ch_href,
                    "--translations",
                    json.dumps(trans, ensure_ascii=False),
                    "--summary",
                    "章节摘要",
                )
                self.assertEqual(sub["status"], "ok")

            st = run_cli("agent", "status", "-w", str(work_dir))
            self.assertEqual(st["progress_pct"], 100.0)

            pk = run_cli("agent", "pack", "-w", str(work_dir), "-o", str(out_epub))
            self.assertEqual(pk["status"], "ok")
            self.assertTrue(out_epub.is_file())
            self.assertTrue(Path(pk["qa_report_path"]).is_file())

    def test_submit_translation_batch_style_hints_separate_from_qa_issues(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            txt_in = tmp_path / "style_check.txt"
            txt_in.write_text("第一章　部屋\n机の上のコップとかばんは埃をかぶっていた。\n", encoding="utf-8")
            work_dir = tmp_path / "style_work"

            agent_workflow.init_book_workspace(txt_in, work_dir=work_dir, preset="lucid_grace")
            batch = agent_workflow.get_next_batch(work_dir)
            ch_href = batch["chapter_href"]

            bad_res = agent_workflow.submit_translation_batch(
                work_dir,
                ch_href,
                {
                    "P0001": "第一章 房间",
                    "P0002": "白色的桌上的古老的杯子和书包，它们悄然落了一层灰，一抹影子晃过。",
                },
            )
            self.assertEqual(bad_res["qa_issue_count"], 0)
            self.assertEqual(bad_res["qa_issues"], [])
            self.assertEqual(bad_res["style_hint_count"], 1)
            self.assertEqual(len(bad_res["style_hints"]), 1)
            self.assertEqual(bad_res["style_hints"][0]["pid"], "P0002")
            self.assertGreaterEqual(len(bad_res["style_hints"][0]["hints"]), 2)
            self.assertEqual(agent_workflow.get_workflow_status(work_dir)["qa_issue_count"], 0)

            clean_res = agent_workflow.submit_translation_batch(
                work_dir,
                ch_href,
                {"P0002": "桌上的杯子和书包落了层灰。"},
                summary="房间静悄悄的。",
            )
            self.assertEqual(clean_res["qa_issue_count"], 0)
            self.assertEqual(clean_res["style_hint_count"], 0)
            self.assertEqual(clean_res["style_hints"], [])

    def test_submit_translation_batch_stiff_stage_speech_style_hints_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            txt_in = tmp_path / "stiff_stage.txt"
            txt_in.write_text("第一章　対話\n「もういい」と彼女は冷たく言った。\n", encoding="utf-8")
            work_dir = tmp_path / "stiff_work"

            agent_workflow.init_book_workspace(txt_in, work_dir=work_dir, preset="lucid_grace")
            batch = agent_workflow.get_next_batch(work_dir)
            ch_href = batch["chapter_href"]

            stiff_res = agent_workflow.submit_translation_batch(
                work_dir,
                ch_href,
                {
                    "P0001": "第一章 对话",
                    "P0002": "她用冷淡的口吻说道：“够了。”",
                },
            )
            self.assertEqual(stiff_res["qa_issue_count"], 0)
            self.assertEqual(stiff_res["qa_issues"], [])
            self.assertGreaterEqual(stiff_res["style_hint_count"], 1)
            self.assertEqual(stiff_res["style_hints"][0]["pid"], "P0002")
            self.assertGreaterEqual(len(stiff_res["style_hints"][0]["hints"]), 1)

            fixed_res = agent_workflow.submit_translation_batch(
                work_dir,
                ch_href,
                {"P0002": "“够了。”她别过脸去，没再多看半眼。"},
                summary="两人不欢而散。",
            )
            self.assertEqual(fixed_res["qa_issue_count"], 0)
            self.assertEqual(fixed_res["style_hint_count"], 0)
            self.assertEqual(fixed_res["style_hints"], [])

    def test_update_glossary_style_profile_and_short_name_batch_injection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            txt_in = tmp_path / "voice_bible.txt"
            txt_in.write_text("第一章　再会\n素直は真田くんに手を振った。\n", encoding="utf-8")
            work_dir = tmp_path / "vb_work"

            agent_workflow.init_book_workspace(txt_in, work_dir=work_dir, preset="lucid_grace")
            upd = agent_workflow.update_glossary_entries(
                work_dir,
                characters={
                    "愛川素直": {"zh_name": "爱川素直", "aliases": ["素直"], "speech_style": "直率带刺"},
                    "真田秋也": {"zh_name": "真田秋也", "speech_style": "寡言温柔"},
                },
                style_profile={
                    "genre_tone": "电击文库青春校园",
                    "narrative_pov": "第一人称贴身独白",
                    "address_rules": ["小直→真田秋也：真田君"],
                },
            )
            self.assertTrue(upd["updated_style_profile"])
            batch = agent_workflow.get_next_batch(work_dir)
            self.assertIn("电击文库青春校园", batch["glossary_text"])
            self.assertIn("爱川素直", batch["glossary_text"])
            self.assertIn("真田秋也", batch["glossary_text"])
            self.assertIn("活译：", batch["user_prompt"])
            self.assertNotIn("避坑：", batch["user_prompt"])
            self.assertLessEqual(len(batch["style"]["few_shot_examples"]), 3)
            self.assertTrue(all("bad" not in ex for ex in batch["style"]["few_shot_examples"]))


if __name__ == "__main__":
    unittest.main()
