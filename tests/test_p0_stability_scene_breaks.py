"""Unit tests for P0 stability, EPUB scene breaks, retry context, Critic guardrails, summary staleness, and JSON resilience."""

from __future__ import annotations

import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from sumiwataru import agent_workflow as agent
from sumiwataru.config import DEFAULT_CONFIG, deep_merge
from sumiwataru.epub_io import (
    ParagraphItem,
    chunk_paragraphs,
    parse_chapter,
    parse_txt_book,
    repack_epub,
)
from sumiwataru.llm_client import LLMClient, LLMStats, LLMTruncatedError, parse_json_object
from sumiwataru.lore_search import LoreCandidate, LoreSearcher
from sumiwataru.pipeline import TranslationRunner
from sumiwataru.postprocess import critic_fix_is_acceptable
from sumiwataru.prompts import SCENE_BREAK_MARKER, build_fused_translate_prompts
from sumiwataru.state import WorkState


def _build_scene_break_epub(epub_path: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "src"
        (src / "META-INF").mkdir(parents=True)
        (src / "OEBPS").mkdir(parents=True)
        (src / "mimetype").write_text("application/epub+zip", encoding="utf-8")
        (src / "META-INF" / "container.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
            "</rootfiles></container>",
            encoding="utf-8",
        )
        (src / "OEBPS" / "content.opf").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            "<dc:title>場面切替テスト</dc:title><dc:language>ja</dc:language></metadata>"
            '<manifest><item id="c1" href="ch1.xhtml" media-type="application/xhtml+xml"/></manifest>'
            '<spine><itemref idref="c1"/></spine></package>',
            encoding="utf-8",
        )
        scene_a = "\n".join(f"<p>前の場面の文章その{i}。図書室の窓辺は静かだった。</p>" for i in range(1, 7))
        scene_b = "\n".join(f"<p>次の場面の文章その{i}。放課後の屋上は風が強かった。</p>" for i in range(1, 7))
        scene_c = "\n".join(f"<p>さらに別の場面その{i}。帰り道の駅は混んでいた。</p>" for i in range(1, 5))
        (src / "OEBPS" / "ch1.xhtml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第一章</title></head><body>\n'
            "<p><br/></p>\n"
            f"{scene_a}\n"
            "<p><br/></p>\n"
            "<p>◇◇◇</p>\n"
            "<p><br/></p>\n"
            f"{scene_b}\n"
            "<hr/>\n"
            f"{scene_c}\n"
            "</body></html>",
            encoding="utf-8",
        )
        repack_epub(src, epub_path)


class TestP0StabilityAndSceneBreaks(unittest.TestCase):
    def test_epub_and_txt_scene_breaks_drive_chunk_splitting_and_prompt_markers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            epub_path = root / "scenes.epub"
            _build_scene_break_epub(epub_path)

            work_dir = root / "work"
            init_res = agent.init_book_workspace(epub_path, work_dir, chunk_max_chars=1600)
            self.assertEqual(init_res["total_paragraphs"], 16)
            # 3 distinct scenes (~140-160 chars each, total < 450 chars << 1600) must split at ◇◇◇ and <hr/>.
            self.assertEqual(init_res["total_chunks"], 3)

            batch1 = agent.get_next_batch(work_dir)
            self.assertEqual(len(batch1["paragraphs"]), 6)
            self.assertFalse(batch1["paragraphs"][0]["scene_break_before"])

            # Verify parse_chapter directly marks P0007 (after ◇◇◇) and P0013 (after <hr/>).
            ch = parse_chapter(1, "ch1.xhtml", work_dir / "epub_unpacked" / "OEBPS" / "ch1.xhtml")
            self.assertEqual(len(ch.paragraphs), 16)
            self.assertFalse(ch.paragraphs[0].scene_break_before)
            self.assertTrue(ch.paragraphs[6].scene_break_before)
            self.assertTrue(ch.paragraphs[12].scene_break_before)

            # When a small chunk contains a scene break internally, prompt includes non-PID marker.
            _, usr_p = build_fused_translate_prompts(ch.paragraphs[5:8], "", "", [], [])
            self.assertIn(SCENE_BREAK_MARKER, usr_p)
            self.assertEqual(
                [pid for pid, _ in re.findall(r"^\[(P\d+)\] (.+)$", usr_p, flags=re.MULTILINE)],
                ["P0006", "P0007", "P0008"],
            )

            # TXT >=2 consecutive blank lines mark scene_break_before without altering PIDs.
            txt_path = root / "scenes.txt"
            txt_path.write_text("一段目。\n\n\n二段目。\n三段目。\n", encoding="utf-8")
            txt_chapters = parse_txt_book(txt_path)
            self.assertEqual(len(txt_chapters[0].paragraphs), 3)
            self.assertFalse(txt_chapters[0].paragraphs[0].scene_break_before)
            self.assertTrue(txt_chapters[0].paragraphs[1].scene_break_before)
            self.assertFalse(txt_chapters[0].paragraphs[2].scene_break_before)

    def test_retry_missing_paragraph_uses_fresh_neighbor_context(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / "retry_ctx.txt"
            lines = [f"場面の文章その{i}です。" for i in range(1, 7)]
            book.write_text("\n".join(lines), encoding="utf-8")
            work = root / "work"
            out = root / "out.txt"

            cfg = deep_merge(
                DEFAULT_CONFIG,
                {
                    "pipeline": {
                        "mode": "fast",
                        "enable_glossary_extract": False,
                        "enable_web_lore_search": False,
                        "enable_critic": False,
                        "enable_chapter_summary": False,
                        "chunk_max_chars": 2000,
                        "max_retries": 2,
                    }
                },
            )
            llm = Mock(spec=LLMClient)
            llm.get_stats.return_value = LLMStats(0, 0, 0, 0, 0, 0)
            # First call translates P0001..P0005, drops P0006.
            llm.chat_json.side_effect = [
                {f"P{i:04d}": f"已译第{i}句内容。" for i in range(1, 6)},
                {"P0006": "补译第6句内容。"},
            ]
            runner = TranslationRunner(cfg=cfg, llm=llm)
            runner.run(book, out, work)

            self.assertEqual(llm.chat_json.call_count, 2)
            retry_prompt = llm.chat_json.call_args_list[1].kwargs["user_prompt"]
            # Must contain immediately preceding paragraph P0005's freshly translated Chinese text.
            self.assertIn("已译第5句内容。", retry_prompt)
            self.assertIn("[P0006]", retry_prompt)
            self.assertNotIn("[P0005]", retry_prompt)

    def test_truncation_triggers_automatic_batch_bisection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / "trunc.txt"
            book.write_text("\n".join(f"長い段落{i}の原文。" for i in range(1, 5)), encoding="utf-8")
            work = root / "work"
            out = root / "out.txt"

            cfg = deep_merge(
                DEFAULT_CONFIG,
                {
                    "pipeline": {
                        "mode": "fast",
                        "enable_glossary_extract": False,
                        "enable_web_lore_search": False,
                        "enable_critic": False,
                        "enable_chapter_summary": False,
                        "chunk_max_chars": 2000,
                        "max_retries": 2,
                    }
                },
            )
            llm = Mock(spec=LLMClient)
            llm.get_stats.return_value = LLMStats(0, 0, 0, 0, 0, 0)
            seen_batches: list[list[str]] = []

            def side_effect(*, user_prompt: str, **_: object) -> dict[str, str]:
                pids = [pid for pid, _ in re.findall(r"^\[(P\d+)\] (.+)$", user_prompt, flags=re.MULTILINE)]
                seen_batches.append(pids)
                if len(pids) > 2:
                    raise LLMTruncatedError("truncated json")
                return {pid: f"译文{pid}" for pid in pids}

            llm.chat_json.side_effect = side_effect
            runner = TranslationRunner(cfg=cfg, llm=llm)
            runner.run(book, out, work)

            self.assertEqual(seen_batches, [["P0001", "P0002", "P0003", "P0004"], ["P0001", "P0002"], ["P0003", "P0004"]])
            text = out.read_text(encoding="utf-8")
            for pid in ("P0001", "P0002", "P0003", "P0004"):
                self.assertIn(f"译文{pid}", text)

    def test_critic_concern_matches_ai_glossary_and_degrades_gracefully_on_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / "critic_scope.txt"
            book.write_text("リノは笑って手を振った。", encoding="utf-8")
            work = root / "work"
            out = root / "out.txt"

            # Seed an UNLOCKED AI-extracted character entry.
            state = WorkState(work)
            state.upsert_character("リノ", zh_name="莉乃", source="ai", locked=False)

            cfg = deep_merge(
                DEFAULT_CONFIG,
                {
                    "pipeline": {
                        "mode": "turbo",
                        "enable_glossary_extract": False,
                        "enable_web_lore_search": False,
                        "enable_critic": True,
                        "critic_mode": "targeted",
                        "enable_chapter_summary": False,
                        "chunk_max_chars": 2000,
                    }
                },
            )
            llm = Mock(spec=LLMClient)
            llm.get_stats.return_value = LLMStats(0, 0, 0, 0, 0, 0)
            llm.chat_json.side_effect = [
                {"P0001": "丽娜笑着挥了挥手。"},
                {"fixes": {"P0001": "莉乃笑着挥了挥手。"}},
            ]
            runner = TranslationRunner(cfg=cfg, llm=llm)
            runner.run(book, out, work)

            # Critic must have received the explicit glossary concern (not empty).
            critic_prompt = llm.chat_json.call_args_list[1].kwargs["user_prompt"]
            self.assertIn("リノ → 莉乃", critic_prompt)
            self.assertIn("莉乃笑着挥了挥手。", out.read_text(encoding="utf-8"))

            # Verify partial improvement acceptance logic directly.
            self.assertTrue(
                critic_fix_is_acceptable(["疑似残留日文假名(4字)"], ["疑似残留日文假名(1字)"], 0, 0)
            )
            self.assertFalse(
                critic_fix_is_acceptable(["疑似残留日文假名(2字)"], ["疑似残留日文假名(4字)"], 0, 0)
            )
            self.assertFalse(
                critic_fix_is_acceptable(["请核对时长（秒）"], ["疑似残留日文假名(3字)"], 0, 0)
            )

            # Verify Critic exception degrades gracefully and keeps polished draft.
            work2 = root / "work2"
            out2 = root / "out2.txt"
            WorkState(work2).upsert_character("リノ", zh_name="莉乃", source="ai", locked=False)
            llm2 = Mock(spec=LLMClient)
            llm2.get_stats.return_value = LLMStats(0, 0, 0, 0, 0, 0)
            llm2.chat_json.side_effect = [
                {"P0001": "丽娜笑着挥了挥手。"},
                RuntimeError("HTTP 503: critic overloaded"),
            ]
            warnings: list[str] = []
            runner2 = TranslationRunner(
                cfg=cfg,
                llm=llm2,
                progress_cb=lambda evt: warnings.append(evt.message) if evt.kind == "warning" else None,
            )
            res2 = runner2.run(book, out2, work2)
            self.assertEqual(res2.status, "ok")
            self.assertIn("丽娜笑着挥了挥手。", out2.read_text(encoding="utf-8"))
            self.assertTrue(any("终审调用失败" in w for w in warnings))

    def test_single_paragraph_revision_marks_summary_stale_without_deleting_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / "summary_keep.txt"
            book.write_text("第一章　始まり\n「おはよう」\n「いい天気だね」", encoding="utf-8")
            work = root / "work"
            out = root / "out.txt"

            agent.init_book_workspace(book, work)
            href = "txt_chapter_0001.txt"
            agent.submit_translation_batch(
                work,
                href,
                {"P0001": "第一章　开端", "P0002": "“早安。”", "P0003": "“今天天气真好啊。”"},
                summary="两人清晨互道早安。",
            )

            # Revise 1 paragraph without re-passing summary: old summary must remain & become stale.
            rev = agent.submit_translation_batch(work, href, {"P0002": "“早呀。”"})
            self.assertTrue(rev["summary_stale"])
            self.assertIn("stale", rev["action_required"])
            state = WorkState(work)
            self.assertIn("两人清晨互道早安。", state.format_recent_summaries(limit=3))
            self.assertTrue(state.is_chapter_summary_stale(href))

            # Re-running TranslationRunner automatically refreshes stale summaries and clears stale flag.
            cfg = deep_merge(
                DEFAULT_CONFIG,
                {
                    "pipeline": {
                        "mode": "turbo",
                        "enable_glossary_extract": False,
                        "enable_web_lore_search": False,
                        "enable_critic": False,
                        "enable_chapter_summary": True,
                    }
                },
            )
            llm = Mock(spec=LLMClient)
            llm.get_stats.return_value = LLMStats(0, 0, 0, 0, 0, 0)
            llm.chat_text.return_value = "两人清晨轻松打招呼，气氛融洽。"
            runner = TranslationRunner(cfg=cfg, llm=llm)
            runner.run(book, out, work)

            self.assertEqual(llm.chat_text.call_count, 1)
            reloaded = WorkState(work)
            self.assertFalse(reloaded.is_chapter_summary_stale(href))
            self.assertIn("两人清晨轻松打招呼", reloaded.format_recent_summaries(limit=3))

    def test_parse_json_object_handles_think_blocks_unescaped_quotes_and_truncation(self) -> None:
        # 1. Reasoning <think> block containing a fake JSON object before the real answer.
        raw_think = '<think>草稿示例 {"P0001": "错误草稿"}</think>\n```json\n{"P0001": "真正译文"}\n```'
        self.assertEqual(parse_json_object(raw_think), {"P0001": "真正译文"})

        # 2. Unescaped straight quotes inside a translated string value.
        raw_quotes = '{"P0001": "她说"真的吗"然后笑了", "P0002": "嗯。"}'
        self.assertEqual(
            parse_json_object(raw_quotes),
            {"P0001": '她说"真的吗"然后笑了', "P0002": "嗯。"},
        )

        # 3. Truncated response (finish_reason == "length") raises LLMTruncatedError immediately.
        client = LLMClient(api_key="sk-test", base_url="https://api.example.com/v1", max_retries=3)
        try:
            fake_resp = Mock()
            fake_resp.status_code = 200
            fake_resp.json.return_value = {
                "choices": [{"message": {"content": '{"P0001": "半截译文'}, "finish_reason": "length"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 20},
            }
            with patch.object(client.session, "post", return_value=fake_resp) as post_mock:
                with self.assertRaises(LLMTruncatedError):
                    client.chat_json(model="deepseek-chat", system_prompt="sys", user_prompt="usr")
                # Must fail fast on truncation (1 request) so caller can bisect immediately.
                self.assertEqual(post_mock.call_count, 1)

            # 4. Anthropic default max_tokens is 8192 for modern models, 4096 for legacy claude-3-opus.
            ant = LLMClient(api_key="sk-ant", base_url="https://api.anthropic.com/v1", protocol="anthropic")
            try:
                p_modern = ant._build_chat_payload("claude-sonnet-4-20250514", "sys", "usr", 0.3, None)
                p_legacy = ant._build_chat_payload("claude-3-opus-20240229", "sys", "usr", 0.3, None)
                self.assertEqual(p_modern["max_tokens"], 8192)
                self.assertEqual(p_legacy["max_tokens"], 4096)
            finally:
                ant.close()
        finally:
            client.close()

    def test_lore_llm_error_respects_threshold_ttl_and_agent_reject_hard_qa(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = root / "work"
            state = WorkState(work)

            class _ExplodingLLM:
                def chat_json(self, **kwargs: object) -> dict[str, object]:
                    raise RuntimeError("LLM timeout")

            searcher = LoreSearcher(llm_client=_ExplodingLLM(), lore_model="mock", state=state)
            try:
                low_cand = [LoreCandidate("噪声", "噪声译名", "snippet", "bing", "https://example.com", 0.68)]
                high_cand = [LoreCandidate("爱蜜莉雅", "爱蜜莉雅", "snippet", "bangumi", "https://bgm.tv/1", 0.92)]
                self.assertIsNone(searcher._disambiguate_with_llm("エミリア", "character", "Re:ゼロ", low_cand))
                picked = searcher._disambiguate_with_llm("エミリア", "character", "Re:ゼロ", high_cand)
                self.assertIsNotNone(picked)
                self.assertEqual(picked.zh_name, "爱蜜莉雅")

                # Expired not_found cache entry (> 24h) is treated as a cache miss.
                state.set_lore_cache(
                    "古い用語",
                    {
                        "jp_term": "古い用語",
                        "zh_name": "",
                        "status": "not_found",
                        "book_title": "TestBook",
                        "cached_at": time.time() - 90000.0,
                    },
                )
                self.assertIsNone(searcher._check_cache("古い用語", "TestBook"))
            finally:
                searcher.close()

            # Agent submit with reject_hard_qa=True rejects defective paragraphs while reporting missing chunk PIDs.
            book = root / "guard.txt"
            book.write_text("お湯を沸かす。\n手紙を読む。", encoding="utf-8")
            work_agent = root / "work_agent"
            agent.init_book_workspace(book, work_agent)
            res = agent.submit_translation_batch(
                work_agent,
                "txt_chapter_0001.txt",
                {"P0001": "烧一壶汤水。"},  # false friend お湯 -> 汤水, and P0002 omitted
                reject_hard_qa=True,
            )
            self.assertEqual(res["status"], "rejected")
            self.assertEqual(res["rejected_pids"], ["P0001"])
            self.assertEqual(res["accepted_count"], 0)
            self.assertEqual(res["missing_chunk_pids"], ["P0001", "P0002"])
            self.assertFalse((WorkState(work_agent).load_chapter_cache("txt_chapter_0001.txt").get("P0001") or {}).get("final"))


if __name__ == "__main__":
    unittest.main()
