"""Unit tests for P1 localized attention: lookahead, paired context, lean prompts, tiered glossary, focused critic, and QA blind spots."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from sumiwataru import agent_workflow as agent
from sumiwataru.config import DEFAULT_CONFIG, STYLE_PRESETS, deep_merge
from sumiwataru.epub_io import ParagraphItem, chunk_paragraphs
from sumiwataru.llm_client import LLMClient, LLMStats
from sumiwataru.pipeline import TranslationRunner
from sumiwataru.postprocess import check_paragraph_qa
from sumiwataru.prompts import (
    COMPACT_NARRATIVE_FOOTER,
    NARRATIVE_GUIDE,
    build_critic_prompts,
    build_draft_prompts,
    build_fused_translate_prompts,
    build_polish_prompts,
    paragraph_lookahead,
    resolve_style_preset,
)
from sumiwataru.state import WorkState


class TestP1AttentionAndPromptFocus(unittest.TestCase):
    def test_lookahead_and_paired_context_in_prompts_pipeline_and_agent(self) -> None:
        ch1 = [
            ParagraphItem("P0001", "「それで、いいの？」", "p"),
            ParagraphItem("P0002", "振り向いた素直の声は冷たかった。", "p"),
            ParagraphItem("P0003", "私は息を呑んだ。", "p"),
        ]
        ch2 = [
            ParagraphItem("P0001", "翌朝、教室は静まり返っていた。", "p"),
            ParagraphItem("P0002", "窓の外では雨が降っている。", "p"),
        ]

        # Intra-chapter + cross-chapter lookahead.
        self.assertEqual(paragraph_lookahead(ch1, 1, 2, ch2), [ch1[1].text, ch1[2].text])
        self.assertEqual(paragraph_lookahead(ch1, 2, 3, ch2), [ch1[2].text, ch2[0].text, ch2[1].text])

        # Paired numbered context flattens inline <br> newlines cleanly, lookahead carries no PIDs.
        _, usr_fused = build_fused_translate_prompts(
            [ch1[0]],
            "",
            "前章摘要内容",
            ["一行目\n二行目", "前句日文"],
            ["第一行\n第二行", "前句译文"],
            "lucid_grace",
            context_after_jp=[ch1[1].text, ch1[2].text],
        )
        self.assertIn("(1) 日：一行目 / 二行目\n    译：第一行 / 第二行", usr_fused)
        self.assertIn("(2) 日：前句日文\n    译：前句译文", usr_fused)
        self.assertIn("【后文只读预览", usr_fused)
        self.assertIn(f"> {ch1[1].text}", usr_fused)
        self.assertEqual(
            [pid for pid, _ in re.findall(r"^\[(P\d+)\] (.+)$", usr_fused, flags=re.MULTILINE)],
            ["P0001"],
        )

        # Polish & Critic have explicit section headers separating summary, paired context, and lookahead.
        _, usr_polish = build_polish_prompts(
            [ch1[0]],
            {"P0001": "“那样就行了吗？”"},
            "",
            ["前句译文"],
            "lucid_grace",
            recent_summaries="第一章摘要",
            context_jp=["前句日文"],
            context_after_jp=[ch1[1].text],
        )
        self.assertIn("【前章摘要】\n第一章摘要", usr_polish)
        self.assertIn("【前文衔接（已定稿日汉对照）】", usr_polish)
        self.assertIn("【后文只读预览", usr_polish)

        _, usr_draft = build_draft_prompts(
            [ch1[0]], "", "", ["前句译文"], "清澈", ["前句日文"], context_after_jp=[ch1[1].text],
        )
        self.assertIn("【后文只读预览", usr_draft)

        # End-to-end agent workflow + pipeline pass lookahead cleanly.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / "lookahead.txt"
            book.write_text(
                "第一章　雨\n「それで、いいの？」\n振り向いた素直の声は冷たかった。\n第二章　朝\n窓の外は晴れていた。\n",
                encoding="utf-8",
            )
            work = root / "work_agent"
            agent.init_book_workspace(book, work, chunk_max_chars=1)
            batch1 = agent.get_next_batch(work)
            # Lookahead stays intra-chapter (does not leak Chapter 2 across a chapter boundary).
            self.assertEqual(batch1["context_after_jp"], ["「それで、いいの？」", "振り向いた素直の声は冷たかった。"])
            self.assertIn("【后文只读预览", batch1["user_prompt"])

            work_pipe = root / "work_pipe"
            out_pipe = root / "out.txt"
            cfg = deep_merge(
                DEFAULT_CONFIG,
                {
                    "pipeline": {
                        "mode": "fast",
                        "enable_glossary_extract": False,
                        "enable_web_lore_search": False,
                        "enable_critic": False,
                        "enable_chapter_summary": False,
                        "chunk_max_chars": 1,
                        "lookahead_paragraphs": 2,
                    }
                },
            )
            llm = Mock(spec=LLMClient)
            llm.get_stats.return_value = LLMStats(0, 0, 0, 0, 0, 0)
            captured_prompts: list[str] = []

            def fake_translate(*, user_prompt: str, **_: object) -> dict[str, str]:
                captured_prompts.append(user_prompt)
                lines = re.findall(r"^\[(P\d+)\] (.+)$", user_prompt, flags=re.MULTILINE)
                return {pid: f"译：{jp}" for pid, jp in lines}

            llm.chat_json.side_effect = fake_translate
            TranslationRunner(cfg=cfg, llm=llm).run(book, out_pipe, work_pipe)
            self.assertTrue(any("振り向いた素直の声は冷たかった。" in p and "【后文只读预览" in p for p in captured_prompts))

    def test_prompt_deduplication_lean_few_shot_and_tightened_default_chunks(self) -> None:
        # Built-in 4-pillar preset uses COMPACT_NARRATIVE_FOOTER instead of duplicating full NARRATIVE_GUIDE.
        _, voice_lg, _ = resolve_style_preset("lucid_grace")
        self.assertIn(COMPACT_NARRATIVE_FOOTER, voice_lg)
        self.assertNotIn(NARRATIVE_GUIDE, voice_lg)

        # Minimal custom preset without 4 pillars still receives full NARRATIVE_GUIDE.
        _, voice_custom, _ = resolve_style_preset(
            {"active_preset": "minimal", "presets": {"minimal": {"name": "极简", "principles": ["口语自然"]}}}
        )
        self.assertIn(NARRATIVE_GUIDE, voice_custom)

        # lucid_grace no longer contains jarring isekai battle example.
        self.assertFalse(any("風壁" in ex["jp"] for ex in STYLE_PRESETS["lucid_grace"]["few_shot_examples"]))

        # Fused & polish prompts render at most 3 lean positive examples (no negative 避坑 priming by default).
        _, usr_fused = build_fused_translate_prompts([ParagraphItem("P0001", "テスト。", "p")], "", "", [], [], "lucid_grace")
        self.assertEqual(usr_fused.count("活译："), 3)
        self.assertEqual(usr_fused.count("避坑："), 0)

        # Default chunking (1600 chars) keeps full scene breath while capping dialogue bursts at <= 33 paragraphs.
        burst = [ParagraphItem(f"P{i:04d}", f"「一言{i}」", "p") for i in range(1, 86)]
        chunks = chunk_paragraphs(burst)
        self.assertEqual(DEFAULT_CONFIG["pipeline"]["chunk_max_chars"], 1600)
        self.assertEqual(DEFAULT_CONFIG["pipeline"]["context_window_paragraphs"], 5)
        self.assertEqual(DEFAULT_CONFIG["pipeline"]["lookahead_paragraphs"], 2)
        self.assertTrue(all(len(c) <= 33 for c in chunks))
        self.assertGreaterEqual(len(chunks), 3)

    def test_tiered_glossary_and_focused_critic_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = WorkState(Path(tmp) / "work")
            state.upsert_character(
                "愛川素直",
                zh_name="爱川素直",
                aliases=["素直"],
                gender="女",
                first_person="あたし",
                speech_style="任性冷淡、短句带刺",
                notes="本体女高中生",
                locked=True,
            )
            state.upsert_character(
                "早瀬",
                zh_name="早濑",
                gender="男",
                first_person="俺",
                speech_style="傲慢急躁的长篇独白人设",
                notes="篮球部前辈，出场极晚的无关详述",
                locked=True,
            )
            state.upsert_term("合鍵", zh_name="备用钥匙", locked=True, notes="关键信物")
            state.upsert_term("生徒会室", zh_name="学生会室", locked=True, notes="无关地点详情")

            tiered = state.format_glossary_for_prompt(filter_text="素直は合鍵を握りしめた。", tiered=True)
            # Active entries receive full cards.
            self.assertIn("任性冷淡、短句带刺", tiered)
            self.assertIn("关键信物", tiered)
            # Off-screen entries appear only in compact quick-reference without verbose notes/speech_style.
            self.assertIn("【其余角色与锁定译名速查", tiered)
            self.assertIn("早瀬->早濑(男/俺)", tiered)
            self.assertIn("生徒会室->学生会室", tiered)
            self.assertNotIn("傲慢急躁的长篇独白人设", tiered)
            self.assertNotIn("无关地点详情", tiered)

            # Anti-spoiler guard handles missing path prefixes (e.g. "p-012.xhtml" vs "xhtml/p-012.xhtml") fail-closed.
            state.set_chapter_order(["xhtml/p-002.xhtml", "xhtml/p-012.xhtml"])
            state.upsert_character(
                "愛川素直",
                relationship_stages=[{"from_href": "p-012.xhtml", "note": "最终章秘密揭晓"}],
                force=True,
            )
            ch1_gloss = state.format_glossary_for_prompt(
                filter_text="素直は笑った。", tiered=True, chapter_href="xhtml/p-002.xhtml"
            )
            ch12_gloss = state.format_glossary_for_prompt(
                filter_text="素直は笑った。", tiered=True, chapter_href="xhtml/p-012.xhtml"
            )
            self.assertNotIn("最终章秘密揭晓", ch1_gloss)
            self.assertIn("最终章秘密揭晓", ch12_gloss)

        # Critic focused window only includes reviewed PIDs + radius=2 neighbors (neighbors carry no [PID]).
        paras = [ParagraphItem(f"P{i:04d}", f"段落{i}の原文です。", "p") for i in range(1, 16)]
        polished = {p.pid: f"段落{i}的译文。" for i, p in enumerate(paras, 1)}
        _, usr_critic = build_critic_prompts(
            paras,
            polished,
            "",
            "lucid_grace",
            review_pids=["P0008"],
            concerns={"P0008": ["疑似翻译腔"]},
            neighbor_radius=2,
        )
        self.assertIn("[P0008] 日文：段落8の原文です。", usr_critic)
        self.assertIn("（邻句参考）日文：段落6の原文です。", usr_critic)
        self.assertIn("（邻句参考）日文：段落10の原文です。", usr_critic)
        self.assertNotIn("[P0006]", usr_critic)
        self.assertNotIn("[P0010]", usr_critic)
        self.assertNotIn("段落1の原文です。", usr_critic)
        self.assertNotIn("段落15の原文です。", usr_critic)

    def test_qa_blind_spots_duration_length_and_single_char_name_drift(self) -> None:
        # 1. Duration omission & wrong unit are caught; equivalent conversions pass.
        omitted = check_paragraph_qa("ch1", "P0001", "再赖一会儿吧。", "あと五分間だけ寝かせて。")
        self.assertTrue(any("请核对时长（分钟）" in i.reason for i in omitted))

        wrong_unit = check_paragraph_qa("ch1", "P0002", "再等五小时。", "あと五分間だけ待って。")
        self.assertTrue(any("请核对时长（分钟）" in i.reason for i in wrong_unit))

        self.assertEqual(check_paragraph_qa("ch1", "P0003", "等了半小时。", "三十分間待った。"), [])
        self.assertEqual(check_paragraph_qa("ch1", "P0004", "聊了一个小时。", "六十分間話した。"), [])
        self.assertEqual(check_paragraph_qa("ch1", "P0005", "再等五秒钟。", "あと五秒待って。"), [])
        self.assertEqual(check_paragraph_qa("ch1", "P0006", "一个半小时后出发。", "1時間半後に出発する。"), [])

        # 2. Short-sentence severe drop / hallucination & tightened >=40-char lower bound.
        short_drop = check_paragraph_qa("ch1", "P0007", "嗯。", "彼女は少し驚いた顔で私を見つめた。")
        self.assertTrue(any("漏译" in i.reason for i in short_drop))

        short_bloat = check_paragraph_qa(
            "ch1",
            "P0008",
            "他独自站在夕阳染红的走廊尽头一言不发，脑海里不断回想着昨天放学后发生的那一连串令人难以置信的荒唐事。",
            "彼は黙って廊下に立っていた。",
        )
        self.assertTrue(any("译文长度比例异常" in i.reason for i in short_bloat))

        long_src = "放課後の図書室で、私は借りたばかりの本を開きながら、窓の外をゆっくり流れていく夏の雲をぼんやりと眺めていた。"
        long_drop = check_paragraph_qa("ch1", "P0009", "放学后在图书室里看云。", long_src)  # 11 / 54 = 0.20 < 0.28
        self.assertTrue(any("译文长度比例异常" in i.reason for i in long_drop))

        # 3. Single-char locked name drift & common-word collision.
        names = [("アキ", "秋")]
        drift = check_paragraph_qa("ch1", "P0010", "“阿秋，我们走吧。”", "「アキ、行こう」", names)
        self.assertTrue(any("アキ → 秋" in i.reason for i in drift))

        season_only = check_paragraph_qa("ch1", "P0011", "抬头看着秋天的天空。", "アキと秋の空を見上げた。", names)
        self.assertTrue(any("アキ → 秋" in i.reason for i in season_only))

        self.assertEqual(check_paragraph_qa("ch1", "P0012", "“秋，我们走吧。”", "「アキ、行こう」", names), [])
        # With explicit Japanese diminutive suffix くん, 阿秋 is not falsely rejected.
        self.assertEqual(check_paragraph_qa("ch1", "P0013", "阿秋的侧脸很平静。", "アキくんの横顔は平静だった。", names), [])


if __name__ == "__main__":
    unittest.main()
