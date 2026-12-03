"""Paired source/translation fixtures and fault-injection tests for whole-book workflows."""

import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from sumiwataru import agent_workflow as agent
from sumiwataru.config import DEFAULT_CONFIG, deep_merge
from sumiwataru.epub_io import repack_epub
from sumiwataru.llm_client import LLMClient, LLMStats
from sumiwataru.pipeline import TranslationRunner
from sumiwataru.state import WorkState


# Original two-chapter scene. The change of address and the spare key recur after the cut.
SCENE = [
    ("第一章　預かりもの", "第一章　寄放的东西"),
    ("「先輩……いえ、澪姉さん。合鍵、まだお持ちですか」", "“学姐……我是说，澪姐。那把备用钥匙，还在您那儿吗？”"),
    ("「あと三秒、目を閉じてて」", "“眼睛先别睁。再等三秒。”"),
    ("第二章　手のひら", "第二章　掌心"),
    ("開いた手には、合鍵の跡だけが残っていた。", "摊开手，掌心只留着那把备用钥匙的印子。"),
    ("「……まだ、預かってて」", "“……你再替我收一阵吧。”"),
]
SUMMARY = "澪代为保管备用钥匙，对方改口称她为澪姐。"


class BookContinuityTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.book = self.root / "掌心.txt"
        self.book.write_text("\n".join(jp for jp, _ in SCENE), encoding="utf-8")
        self.work = self.root / "work"
        self.out = self.root / "译本.txt"
        self.first = "txt_chapter_0001.txt"
        self.second = "txt_chapter_0002.txt"

    def runner(self, mode="turbo", **settings):
        cfg = deep_merge(DEFAULT_CONFIG, {"pipeline": {
            "mode": mode, "enable_glossary_extract": False, "enable_web_lore_search": False,
            "enable_critic": False, "chunk_max_chars": 1, "max_retries": 1, **settings,
        }})
        self.llm = Mock(spec=LLMClient)
        self.llm.get_stats.return_value = LLMStats(0, 0, 0, 0, 0, 0)
        self.llm.chat_text.return_value = SUMMARY
        return TranslationRunner(cfg=cfg, llm=self.llm)

    def test_agent_carries_previous_scene_and_locks_into_new_chapter(self):
        agent.init_book_workspace(self.book, self.work, chunk_max_chars=1)
        agent.update_glossary_entries(self.work, terms={"合鍵": "备用钥匙"})
        for n, (_, zh) in enumerate(SCENE[:3], 1):
            agent.submit_translation_batch(self.work, self.first, {f"P{n:04}": zh},
                                           summary=SUMMARY if n == 3 else None)
        batch = agent.get_next_batch(self.work)
        self.assertEqual(batch["context_before_zh"][-2:], [zh for _, zh in SCENE[1:3]])
        self.assertEqual(batch["context_before_jp"][-2:], [jp for jp, _ in SCENE[1:3]])
        self.assertIn("备用钥匙", batch["glossary_text"])
        self.assertIn(SUMMARY, batch["recent_summaries"])

    def test_pipeline_receives_committed_context_with_multiple_workers(self):
        runner = self.runner(concurrency=6)
        by_source = dict(SCENE)
        seen = {}

        def translated(*, user_prompt, **_):
            lines = re.findall(r"^\[(P\d+)\] (.+)$", user_prompt, flags=re.MULTILINE)
            for _, jp in lines:
                seen[jp] = user_prompt
            return {pid: by_source[jp] for pid, jp in lines}

        self.llm.chat_json.side_effect = translated
        runner.run(self.book, self.out, self.work)
        self.assertIn(SUMMARY, seen[SCENE[3][0]])
        for index in range(1, len(SCENE)):
            with self.subTest(index=index):
                self.assertIn(SCENE[index - 1][1], seen[SCENE[index][0]])
        text = self.out.read_text(encoding="utf-8")
        self.assertEqual([line for line in text.splitlines() if line], [zh for _, zh in SCENE])

    def test_reports_story_defects_and_accepts_corrected_prose(self):
        agent.init_book_workspace(self.book, self.work)
        agent.update_glossary_entries(self.work, terms={"合鍵": "备用钥匙"})
        cases = [
            (self.first, "P0002", "“学姐……我是说，澪姐。那把万能钥匙，还在您那儿吗？”", SCENE[1][1]),
            (self.first, "P0003", "“眼睛先别睁。再等五秒。”", SCENE[2][1]),
            (self.first, "P0003", "眼睛先别睁。再等三秒。", SCENE[2][1]),
            (self.second, "P0003", "”……你再替我收一阵吧。“", SCENE[5][1]),
        ]
        for href, pid, damaged, corrected in cases:
            with self.subTest(damaged=damaged):
                before = agent.submit_translation_batch(self.work, href, {pid: damaged})
                self.assertGreater(before["qa_issue_count"], 0)
                after = agent.submit_translation_batch(self.work, href, {pid: corrected})
                self.assertEqual(after["qa_issue_count"], 0)

    def test_failed_batch_does_not_become_a_finished_book(self):
        runner = self.runner(mode="fast", chunk_max_chars=1000, concurrency=1)
        self.llm.chat_json.return_value = {"P0001": SCENE[0][1], "P0002": ["坏数据"]}
        self.out.write_bytes(b"previous edition")
        with self.assertRaisesRegex(RuntimeError, "P0002"):
            runner.run(self.book, self.out, self.work)
        self.assertEqual(self.out.read_bytes(), b"previous edition")
        cache = WorkState(self.work).load_chapter_cache(self.first)
        self.assertFalse((cache.get("P0002") or {}).get("final"))

    def test_preserves_self_correction_and_viewpoint_uncertainty(self):
        self.book.write_text(SCENE[1][0] + "\n返すつもりだったのかもしれない。", encoding="utf-8")
        agent.init_book_workspace(self.book, self.work)
        flat = {"P0001": "“澪姐，那把备用钥匙还在您那儿吗？”", "P0002": "肯定是打算还回去的。"}
        natural = {"P0001": SCENE[1][1], "P0002": "也许原本是想还回去的。"}
        result = agent.submit_translation_batch(self.work, self.first, flat)
        self.assertEqual({i["pid"] for i in result["qa_issues"]}, set(flat))
        result = agent.submit_translation_batch(self.work, self.first, natural)
        self.assertEqual(result["qa_issue_count"], 0)

    def test_unbroken_dialogue_can_span_two_paragraphs(self):
        self.book.write_text("「目を閉じて。\nあと三秒だけ」", encoding="utf-8")
        agent.init_book_workspace(self.book, self.work)
        result = agent.submit_translation_batch(self.work, self.first,
                                                {"P0001": "“闭上眼睛。", "P0002": "再等三秒。”"})
        self.assertEqual(result["qa_issue_count"], 0)

    def test_extraction_merges_conflicting_names_in_reading_order(self):
        runner = self.runner(concurrency=2, enable_glossary_extract=True)
        later_replied = threading.Event()

        def extract(*, user_prompt, **_):
            if SCENE[0][0] in user_prompt:
                self.assertTrue(later_replied.wait(5))
                name = "备用钥匙"
            else:
                later_replied.set()
                name = "后章猜测"
            return {"terms": {"合鍵": name}}

        self.llm.chat_json.side_effect = extract
        runner.run(self.book, self.out, self.work, extract_only=True)
        self.assertEqual(WorkState(self.work).glossary["terms"]["合鍵"]["zh_name"], "备用钥匙")

    def test_inflight_translation_respects_a_concurrent_editor(self):
        runner = self.runner(mode="fast", chunk_max_chars=1000, concurrency=1)

        def translate(**_):
            editor = WorkState(self.work)
            editor.update_chapter_cache(self.first, {"P0002": {"jp": SCENE[1][0], "source": "user",
                                                              "final": "校订者确认的称呼"}})
            return {f"P{n:04}": zh for n, (_, zh) in enumerate(SCENE[:3], 1)}

        self.llm.chat_json.side_effect = translate
        runner.run(self.book, self.out, self.work, selected_chapters={1})
        self.assertIn("校订者确认的称呼", self.out.read_text(encoding="utf-8"))
        self.assertEqual(WorkState(self.work).load_chapter_cache(self.first)["P0002"]["source"], "user")

    def test_resume_keeps_the_editors_finished_paragraph(self):
        agent.init_book_workspace(self.book, self.work)
        agent.submit_translation_batch(self.work, self.first, {"P0001": "第一章　保管人"})
        batch = agent.get_next_batch(self.work)
        self.assertEqual(batch["expected_output_schema"]["required_pids"], ["P0002", "P0003"])
        self.assertIn("第一章　保管人", batch["context_before_zh"])

    def test_unfinished_pack_preserves_existing_book(self):
        agent.init_book_workspace(self.book, self.work)
        self.out.write_bytes(b"previous edition")
        with self.assertRaisesRegex(ValueError, "6"):
            agent.pack_translated_book(self.work, self.out)
        self.assertEqual(self.out.read_bytes(), b"previous edition")

    def test_preview_labels_missing_paragraphs_and_protects_the_source(self):
        agent.init_book_workspace(self.book, self.work)
        agent.submit_translation_batch(self.work, self.first, {"P0001": SCENE[0][1]})
        preview = agent.pack_translated_book(self.work, self.out, allow_partial=True)
        self.assertEqual((preview["status"], preview["translated_paragraphs"], preview["qa_issue_count"]),
                         ("partial", 1, 5))
        self.assertIn(SCENE[1][0], self.out.read_text(encoding="utf-8"))
        with self.assertRaises(ValueError):
            agent.pack_translated_book(self.work, self.book, allow_partial=True)

    def test_retries_one_hundred_damaged_values_and_preserves_the_valid_one(self):
        source = [f"あと{n}秒だけ待って。" for n in range(1, 102)]
        self.book.write_text("\n".join(source), encoding="utf-8")
        expected = {f"P{n:04d}": f"再等{n}秒就好。" for n in range(1, 102)}
        damaged = {}
        for n, pid in enumerate(expected, 1):
            fault = n % 4
            if fault:
                damaged[pid] = {1: "  ", 2: None, 3: ["错误结构"]}[fault]
        damaged["P0101"] = expected["P0101"]
        runner = self.runner(mode="fast", chunk_max_chars=5000)
        self.llm.chat_json.side_effect = [damaged, expected]
        result = runner.run(self.book, self.out, self.work)
        cache = WorkState(self.work).load_chapter_cache(self.first)
        self.assertEqual({pid: item["final"] for pid, item in cache.items()}, expected)
        self.assertEqual(result.fused_calls, 2)
        retry = self.llm.chat_json.call_args_list[1].kwargs["user_prompt"]
        self.assertNotIn("[P0101]", retry)
        self.assertIn("[P0100]", retry)

    def test_long_range_recall_uses_an_earlier_matching_summary_in_spine_order(self):
        state = WorkState(self.work)
        spine = [f"ch{n}" for n in range(8)]
        state.set_chapter_order(spine)
        state.upsert_term("合鍵", "备用钥匙", locked=True)
        for n in reversed(range(8)):
            note = {0: "澪收下备用钥匙。", 7: "备用钥匙的秘密将在此揭晓。"}.get(n, f"第{n}次旅行")
            state.record_chapter_summary(spine[n], note)
        notes = state.format_recent_summaries(up_to_href="ch6", relevant_text="合鍵を渡した。")
        self.assertIn("澪收下备用钥匙", notes)
        self.assertIn("第5次旅行", notes)
        self.assertNotIn("第1次旅行", notes)
        self.assertNotIn("揭晓", notes)
        self.assertNotIn("第6次旅行", notes)

    def test_long_chapter_and_interrupted_summary_resume(self):
        self.book.write_text("第一章　夜\n灯りが消えた。\n鍵が落ちた。", encoding="utf-8")
        runner = self.runner(chunk_max_chars=5000)
        reply = {"P0001": "第一章　夜", "P0002": "夜" * 10000 + "钥匙拴在细绳上" + "雾" * 10000, "P0003": "钥匙掉了。"}
        self.llm.chat_json.return_value = reply
        self.llm.chat_text.side_effect = [RuntimeError("服务中断")]
        with self.assertRaisesRegex(RuntimeError, "服务中断"):
            runner.run(self.book, self.out, self.work)
        self.assertFalse(self.out.exists())
        self.llm.chat_text.side_effect = ["钥匙拴在细绳上。", "钥匙原系在绳上，章末掉了。"]
        self.llm.chat_text.reset_mock()
        result = runner.run(self.book, self.out, self.work)
        self.assertEqual(result.fused_calls, 0)
        calls = self.llm.chat_text.call_args_list
        self.assertIn("钥匙拴在细绳上", calls[0].kwargs["user_prompt"])
        self.assertIn("钥匙拴在细绳上。", calls[1].kwargs["user_prompt"])
        self.assertIn("钥匙掉了。", calls[1].kwargs["user_prompt"])

    def test_targeted_critic_cannot_damage_clean_neighbors_or_introduce_new_errors(self):
        runner = self.runner(chunk_max_chars=1000, enable_critic=True, enable_chapter_summary=False)
        self.llm.chat_json.side_effect = [
            {"P0001": SCENE[0][1], "P0002": SCENE[1][1], "P0003": "“再等五秒。”"},
            {"fixes": {"P0001": "改掉标题", "P0003": "“再等三秒かなかな。”"}},
        ]
        runner.run(self.book, self.out, self.work, selected_chapters={1})
        cache = WorkState(self.work).load_chapter_cache(self.first)
        self.assertEqual(cache["P0001"]["final"], SCENE[0][1])
        self.assertEqual(cache["P0003"]["final"], "“再等五秒。”")

    def test_legacy_checkpoints_and_revised_source(self):
        state = WorkState(self.work)
        jp = SCENE[1][0]
        state.save_chapter_cache(self.first, {
            "P0001": {"jp": SCENE[0][0], "final": SCENE[0][1]},
            "P0002": {"jp": jp, "draft": jp, "polished": jp, "final": jp},
        })
        agent.init_book_workspace(self.book, self.work)
        self.assertEqual(agent.get_next_batch(self.work)["expected_output_schema"]["required_pids"],
                         ["P0002", "P0003"])
        self.book.write_text("違う本です。", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "工作目录"):
            agent.init_book_workspace(self.book, self.work)
        runner = self.runner(mode="fast")
        with self.assertRaisesRegex(ValueError, "工作目录"):
            runner.run(self.book, self.out, self.work)
        self.assertEqual(state.load_chapter_cache(self.first)["P0001"]["final"], SCENE[0][1])

    def test_old_agent_manifest_can_adopt_only_its_own_original(self):
        agent.init_book_workspace(self.book, self.work)
        agent.submit_translation_batch(self.work, self.first, {"P0001": SCENE[0][1]})
        (self.work / "source.json").unlink()  # v1.0.1 stored the complete JP in chapter payloads.
        with self.assertRaises(ValueError):
            other = self.root / "别卷.txt"
            other.write_text("違う本です。", encoding="utf-8")
            agent.init_book_workspace(other, self.work)
        agent.init_book_workspace(self.book, self.work)
        self.assertEqual(agent.get_workflow_status(self.work)["completed_paragraphs"], 1)

    def test_failed_epub_write_preserves_the_previous_edition(self):
        unpacked = self.root / "source"
        unpacked.mkdir()
        (unpacked / "chapter.xhtml").write_text("<p>掌心</p>", encoding="utf-8")
        out = self.root / "译本.epub"
        out.write_bytes(b"previous edition")
        with patch.object(zipfile.ZipFile, "write", side_effect=OSError("磁盘写入失败")):
            with self.assertRaises(OSError):
                repack_epub(unpacked, out)
        self.assertEqual(out.read_bytes(), b"previous edition")
        self.assertFalse(list(self.root.glob(".sumiwataru-*.tmp")))

    def test_independent_cli_submissions_keep_every_paragraph(self):
        self.book.write_text("\n".join(f"あと{n}秒。" for n in range(1, 101)), encoding="utf-8")
        agent.init_book_workspace(self.book, self.work)
        script = Path(__file__).resolve().parents[1] / "translate_epub.py"

        def submit(start):
            mapping = {f"P{n:04d}": f"还有{n}秒。" for n in range(start, start + 20)}
            cmd = [sys.executable, str(script), "agent", "submit", "-w", str(self.work),
                   "--chapter-href", self.first, "--translations", json.dumps(mapping)]
            return subprocess.run(cmd, capture_output=True, timeout=60)

        with ThreadPoolExecutor(max_workers=5) as pool:
            for response in pool.map(submit, (1, 21, 41, 61, 81)):
                self.assertEqual(response.returncode, 0, response.stdout.decode("utf-8"))
        self.assertEqual(agent.get_workflow_status(self.work)["remaining_paragraphs"], 0)
        agent.pack_translated_book(self.work, self.out)
        lines = self.out.read_text(encoding="utf-8").splitlines()
        self.assertEqual([line for line in lines if line.startswith("还有")],
                         [f"还有{n}秒。" for n in range(1, 101)])
