"""Unit & integration tests for P2: non-story filtering, Phase 1.5 consolidation, narrative skeleton & parallel continuity, short-name summary recall, dynamic updates, consistency audit, and Agent entity pre-scanner."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import Mock

from sumiwataru import agent_workflow as agent
from sumiwataru.config import DEFAULT_CONFIG, deep_merge
from sumiwataru.epub_io import (
    ChapterDoc,
    ParagraphItem,
    classify_chapter_kind,
    is_non_story_chapter,
    repack_epub,
)
from sumiwataru.llm_client import LLMClient, LLMStats
from sumiwataru.mcp_server import handle_request
from sumiwataru.pipeline import TranslationRunner
from sumiwataru.postprocess import audit_book_consistency
from sumiwataru.prompts import (
    build_book_consolidation_prompts,
    build_chapter_summary_prompts,
    parse_chapter_summary_response,
)
from sumiwataru.state import WorkState


def _build_rich_epub(epub_path: Path) -> Path:
    """Create a realistic Japanese light-novel EPUB containing caution, TOC, 2 story chapters, and colophon."""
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
        "    <dc:title>レプリカだって、恋をする。</dc:title>\n"
        "    <dc:creator>榛名丼</dc:creator>\n"
        "    <dc:language>ja</dc:language>\n"
        "  </metadata>\n"
        "  <manifest>\n"
        '    <item id="css" href="Styles/style.css" media-type="text/css"/>\n'
        '    <item id="caution" href="Text/p-caution.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="toc" href="Text/p-toc.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="ch1" href="Text/ch01.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="ch2" href="Text/ch02.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="colophon" href="Text/p-colophon.xhtml" media-type="application/xhtml+xml"/>\n'
        "  </manifest>\n"
        '  <spine page-progression-direction="rtl">\n'
        '    <itemref idref="caution"/>\n'
        '    <itemref idref="toc"/>\n'
        '    <itemref idref="ch1"/>\n'
        '    <itemref idref="ch2"/>\n'
        '    <itemref idref="colophon"/>\n'
        "  </spine>\n"
        "</package>\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "Text" / "p-caution.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>ご注意</title></head><body>\n'
        "<p>本電子書籍は底本を元に制作しています。無断転載・複製を禁じます。</p>\n"
        "</body></html>\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "Text" / "p-toc.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>目次</title></head><body>\n'
        "<h1>目次</h1>\n"
        "<p>第一章　海辺の約束</p>\n"
        "<p>第二章　夏の終わりに</p>\n"
        "</body></html>\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "Text" / "ch01.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第一章</title></head><body>\n'
        "<h1>第一章　海辺の約束</h1>\n"
        "<p>私は防波堤の上で真田先輩を待っていた。</p>\n"
        "<p>「おはよう、素直さん」と真田先輩が笑った。</p>\n"
        "<p>手元には『星屑の約束』の栞と古い合鍵がある。</p>\n"
        "</body></html>\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "Text" / "ch02.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>第二章</title></head><body>\n'
        "<h1>第二章　夏の終わりに</h1>\n"
        "<p>私はもう一度、真田先輩の背中を追いかけた。</p>\n"
        "<p>「素直さん、『星屑の約束』を忘れないで」と真田先輩は言った。</p>\n"
        "<p>ポケットの中で古い合鍵が小さく鳴った。</p>\n"
        "</body></html>\n",
        encoding="utf-8",
    )
    (src_dir / "OEBPS" / "Text" / "p-colophon.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>奥付</title></head><body>\n'
        "<p>著者　榛名丼</p>\n"
        "<p>発行所　株式会社KADOKAWA　電撃文庫</p>\n"
        "<p>© 2023 Haruna Don All rights reserved.</p>\n"
        "</body></html>\n",
        encoding="utf-8",
    )
    repack_epub(src_dir, epub_path)
    shutil.rmtree(src_dir)
    return epub_path


class TestP2WholeBookContinuity(unittest.TestCase):
    def test_non_story_page_classification_and_pollution_prevention(self) -> None:
        # 1. Href + heuristic classification accuracy
        self.assertEqual(classify_chapter_kind("item/xhtml/p-caution.xhtml"), "caution")
        self.assertEqual(classify_chapter_kind("Text/p-toc-001.xhtml"), "toc")
        self.assertEqual(classify_chapter_kind("Text/p-colophon.xhtml"), "colophon")
        self.assertEqual(classify_chapter_kind("Text/p-reference.xhtml"), "reference")
        self.assertEqual(classify_chapter_kind("Text/index_split_001.xhtml"), "story")

        # Generic href classified via content heuristics
        self.assertEqual(
            classify_chapter_kind(
                "Text/p-001.xhtml",
                "",
                [
                    ParagraphItem("P0001", "本電子書籍は閲覧環境によって文字サイズが変わります。", "p"),
                    ParagraphItem("P0002", "無断転載および複製を禁じます。", "p"),
                ],
            ),
            "caution",
        )
        self.assertEqual(
            classify_chapter_kind(
                "Text/p-099.xhtml",
                "",
                [
                    ParagraphItem("P0001", "著者　榛名丼", "p"),
                    ParagraphItem("P0002", "発行所　株式会社KADOKAWA", "p"),
                    ParagraphItem("P0003", "ISBN 978-4-04-914872-5", "p"),
                ],
            ),
            "colophon",
        )
        self.assertEqual(
            classify_chapter_kind(
                "Text/p-002.xhtml",
                "",
                [
                    ParagraphItem("P0001", "プロローグ", "p"),
                    ParagraphItem("P0002", "第一章　海辺", "p"),
                    ParagraphItem("P0003", "第二章　夏休み", "p"),
                    ParagraphItem("P0004", "エピローグ", "p"),
                ],
            ),
            "toc",
        )
        self.assertEqual(
            classify_chapter_kind(
                "Text/p-098.xhtml",
                "引用文献",
                [ParagraphItem("P0001", "引用文献", "h1"), ParagraphItem("P0002", "岩波文庫 2020", "p")],
            ),
            "reference",
        )
        self.assertFalse(
            is_non_story_chapter(
                "Text/p-003.xhtml",
                "第一章　海辺",
                [
                    ParagraphItem("P0001", "第一章　海辺", "h1"),
                    ParagraphItem("P0002", "「おはよう、素直」と彼は笑った。", "p"),
                ],
            )
        )

        # 2. End-to-end pipeline skips non-story pages during Phase 1 extraction & summaries, yet still translates them.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            epub_in = _build_rich_epub(root / "novel.epub")
            work_dir = root / "work"
            out_epub = root / "novel_zh.epub"

            cfg = deep_merge(
                DEFAULT_CONFIG,
                {
                    "pipeline": {
                        "mode": "turbo",
                        "concurrency": 2,
                        "enable_glossary_extract": True,
                        "enable_book_consolidation": True,
                        "enable_web_lore_search": False,
                        "enable_critic": False,
                        "enable_chapter_summary": True,
                    },
                    "search": {"enabled": False},
                },
            )
            llm = Mock(spec=LLMClient)
            llm.get_stats.return_value = LLMStats(0, 0, 0, 0, 0, 0)
            extract_prompts: list[str] = []
            summary_prompts: list[str] = []

            def fake_json(*, system_prompt: str, user_prompt: str, **_: Any) -> dict[str, Any]:
                if "提炼" in system_prompt:
                    extract_prompts.append(user_prompt)
                    return {
                        "style_profile": {"genre_tone": "青春校园微酸", "narrative_pov": "第一人称少女"},
                        "characters": {"愛川素直": {"zh_name": "爱川素直", "aliases": ["素直"]}},
                    }
                if "全卷统筹" in system_prompt:
                    return {
                        "style_profile": {"genre_tone": "青春校园微酸·统筹定调", "narrative_pov": "第一人称少女"},
                    }
                lines = re.findall(r"^\[(P\d+)\] (.+)$", user_prompt, flags=re.MULTILINE)
                return {pid: f"译文：{jp}" for pid, jp in lines}

            def fake_text(*, user_prompt: str, **_: Any) -> str:
                summary_prompts.append(user_prompt)
                return "素直在海边见到了真田学长。"

            llm.chat_json.side_effect = fake_json
            llm.chat_text.side_effect = fake_text

            res = TranslationRunner(cfg=cfg, llm=llm).run(epub_in, out_epub, work_dir)
            self.assertEqual(res.status, "ok")
            # Extraction ran ONLY on the 2 story chapters, NEVER on caution/toc/colophon
            self.assertEqual(len(extract_prompts), 2)
            self.assertFalse(any("無断転載" in p or "株式会社KADOKAWA" in p for p in extract_prompts))
            # Summaries ran ONLY on the 2 story chapters
            self.assertEqual(len(summary_prompts), 2)
            state = WorkState(work_dir)
            sum_hrefs = [s["href"] for s in state.glossary["chapter_summaries"]]
            self.assertEqual(sum_hrefs, ["Text/ch01.xhtml", "Text/ch02.xhtml"])
            # Non-story pages were still translated into checkpoints
            self.assertTrue(state.load_chapter_cache("Text/p-caution.xhtml")["P0001"]["final"])
            self.assertTrue(state.load_chapter_cache("Text/p-colophon.xhtml")["P0001"]["final"])
            # Even manually inserted non-story summaries are excluded by format_recent_summaries
            state.record_chapter_summary("Text/p-colophon.xhtml", "版权信息污染")
            self.assertNotIn("版权信息污染", state.format_recent_summaries(limit=5))

    def test_phase15_whole_book_consolidation_dedup_and_anti_spoiler_stages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = WorkState(root / "work_state")
            state.set_chapter_order(["ch01.xhtml", "ch02.xhtml", "ch03.xhtml", "ch04.xhtml"])

            # Seed scattered per-chapter extractions + locked official entry + shared family surname
            state.upsert_character("愛川素直", zh_name="爱川素直", source="official_web", locked=True, speech_style="直率")
            state.merge_extracted_glossary(
                {
                    "style_profile": {"genre_tone": "序章草稿基调"},
                    "characters": {
                        "素直": {"zh_name": "素直", "gender": "女", "first_person": "あたし", "speech_style": "短句带刺"},
                        "真田秋也": {"zh_name": "真田秋也", "gender": "男", "notes": "同班同学"},
                        "真田美咲": {"zh_name": "真田美咲", "gender": "女", "notes": "秋也的妹妹"},
                        "真田": {"zh_name": "真田", "notes": "文中简称"},
                    },
                    "terms": {
                        "合鍵": {"zh_name": "万能钥匙"},
                        "蒼穹 の 剣": {"zh_name": "苍穹之剑"},
                        "蒼穹の剣": {"zh_name": "苍穹之剑", "locked": True, "source": "official_web"},
                    },
                },
                chapter_href="ch01.xhtml",
            )
            # Later chapter reveals a plot twist note -> should land in stage-scoped relationship_stages
            state.merge_extracted_glossary(
                {
                    "characters": {
                        "真田秋也": {"zh_name": "真田秋也", "notes": "第四章得知对方是替身真相"},
                    }
                },
                chapter_href="ch04.xhtml",
            )

            report = state.consolidate_glossary(
                {
                    "style_profile": {
                        "genre_tone": "青春校园恋爱·全卷综合定调",
                        "narrative_pov": "第一人称贴身独白",
                    },
                    "character_merges": [
                        {
                            "canonical": "愛川素直",
                            "merge_from": ["素直"],
                            "zh_name": "不应该覆盖官方名",
                            "aliases": ["素直", "小直"],
                            "relationship_stages": [
                                {"from_href": "ch03.xhtml", "note": "第三章起允许秋也直呼名字"}
                            ],
                        }
                    ],
                    "term_resolutions": {
                        "合鍵": {"zh_name": "备用钥匙", "category": "item", "notes": "贯穿全卷信物"},
                    },
                    "narrative_skeleton": {
                        "chapters": [
                            {"href": "ch01.xhtml", "pov": "第一人称·爱川素直", "outline": "开篇相遇"},
                            {"href": "ch04.xhtml", "pov": "第一人称·真田秋也", "outline": "真相揭露"},
                        ],
                        "foreshadowing_items": [
                            {"item": "备用钥匙", "status": "第一章寄存", "first_href": "ch01.xhtml"},
                            {"item": "秘密日记", "status": "第四章才出现", "first_href": "ch04.xhtml"},
                        ],
                    },
                },
                overwrite_style_profile=True,
            )

            # 1. Duplicate short character merged, official_web zh_name preserved, style_profile synthesized
            self.assertNotIn("素直", state.glossary["characters"])
            self.assertEqual(state.glossary["characters"]["愛川素直"]["zh_name"], "爱川素直")
            self.assertIn("素直", state.glossary["characters"]["愛川素直"]["aliases"])
            self.assertIn("小直", state.glossary["characters"]["愛川素直"]["aliases"])
            self.assertIn("短句带刺", state.glossary["characters"]["愛川素直"]["speech_style"])
            self.assertEqual(state.glossary["style_profile"]["genre_tone"], "青春校园恋爱·全卷综合定调")

            # 2. Ambiguous shared surname 真田 is NOT merged into either sibling
            self.assertIn("真田秋也", state.glossary["characters"])
            self.assertIn("真田美咲", state.glossary["characters"])
            self.assertIn("真田", state.glossary["characters"])

            # 3. Term conflict resolved & whitespace duplicate term removed
            self.assertEqual(state.glossary["terms"]["合鍵"]["zh_name"], "备用钥匙")
            self.assertNotIn("蒼穹 の 剣", state.glossary["terms"])
            self.assertIn("蒼穹の剣", state.glossary["terms"])
            self.assertEqual(report["skeleton_chapters"], 2)

            # 4. Anti-spoiler filtering: ch01 prompt MUST NOT leak ch03/ch04 relationship stages or ch04 foreshadowing
            prompt_ch1 = state.format_glossary_for_prompt(
                filter_text="素直と真田秋也が話した。", tiered=True, chapter_href="ch01.xhtml"
            )
            self.assertIn("第一人称·爱川素直", prompt_ch1)
            self.assertIn("备用钥匙", prompt_ch1)
            self.assertNotIn("第三章起允许秋也直呼名字", prompt_ch1)
            self.assertNotIn("第四章得知对方是替身真相", prompt_ch1)
            self.assertNotIn("秘密日记", prompt_ch1)

            prompt_ch4 = state.format_glossary_for_prompt(
                filter_text="素直と真田秋也が話した。", tiered=True, chapter_href="ch04.xhtml"
            )
            self.assertIn("第一人称·真田秋也", prompt_ch4)
            self.assertIn("第三章起允许秋也直呼名字", prompt_ch4)
            self.assertIn("第四章得知对方是替身真相", prompt_ch4)
            self.assertIn("秘密日记", prompt_ch4)

            # 5. Consolidation prompt builder smoke check (ensures no accidental mock routing keyword collisions)
            sys_c, usr_c = build_book_consolidation_prompts(
                "テスト", [{"href": "ch01.xhtml", "title": "第一章", "excerpt": "本文"}], state.glossary
            )
            self.assertNotIn("终审", sys_c)
            self.assertNotIn("抽取", sys_c)
            self.assertNotIn('"characters"', usr_c)

    def test_narrative_skeleton_and_parallel_chapter_continuity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / "parallel.txt"
            book.write_text(
                "第一章　出会い\n私は合鍵を受け取った。\n「ありがとう、真田くん」\n\n"
                "第二章　放課後\n真田くんは黙って頷いた。\n「また明日ね」\n\n"
                "第三章　約束\n合鍵を握りしめた。\n",
                encoding="utf-8",
            )
            work_dir = root / "work"
            out_txt = root / "out.txt"

            cfg = deep_merge(
                DEFAULT_CONFIG,
                {
                    "pipeline": {
                        "mode": "turbo",
                        "concurrency": 3,
                        "enable_glossary_extract": True,
                        "enable_book_consolidation": True,
                        "enable_web_lore_search": False,
                        "enable_critic": False,
                        "enable_chapter_summary": True,
                        "parallel_chapter_continuity": True,
                        "chunk_max_chars": 2000,
                    },
                    "search": {"enabled": False},
                },
            )
            llm = Mock(spec=LLMClient)
            llm.get_stats.return_value = LLMStats(0, 0, 0, 0, 0, 0)

            barrier = threading.Barrier(2, timeout=5)
            parallel_proven = threading.Event()
            captured_translate_prompts: dict[str, str] = {}
            lock = threading.Lock()

            def fake_json(*, system_prompt: str, user_prompt: str, **_: Any) -> dict[str, Any]:
                if "提炼" in system_prompt:
                    return {"terms": {"合鍵": {"zh_name": "备用钥匙"}}}
                if "全卷统筹" in system_prompt:
                    return {
                        "style_profile": {"genre_tone": "清透校园日常"},
                        "narrative_skeleton": {
                            "chapters": [
                                {"href": "txt_chapter_0001.txt", "pov": "第一人称·女主", "outline": "第一章女主接过备用钥匙。"},
                                {"href": "txt_chapter_0002.txt", "pov": "第一人称·真田", "outline": "第二章放学后两人约定明天再见。"},
                                {"href": "txt_chapter_0003.txt", "pov": "第一人称·女主", "outline": "第三章女主紧握钥匙赴约。"},
                            ],
                            "foreshadowing_items": [
                                {"item": "备用钥匙", "status": "第一章起由女主保管", "first_href": "txt_chapter_0001.txt"}
                            ],
                            "recurring_quotes": [
                                {"jp": "また明日ね", "zh": "明天见咯", "speaker": "女主", "first_href": "txt_chapter_0002.txt"}
                            ],
                        },
                    }
                lines = re.findall(r"^\[(P\d+)\] (.+)$", user_prompt, flags=re.MULTILINE)
                joined = "\n".join(jp for _, jp in lines)
                if "第一章" in joined or "第二章" in joined:
                    try:
                        barrier.wait()
                        parallel_proven.set()
                    except threading.BrokenBarrierError:
                        pass
                with lock:
                    if "第二章" in joined:
                        captured_translate_prompts["ch2"] = user_prompt
                    elif "第三章" in joined:
                        captured_translate_prompts["ch3"] = user_prompt
                return {pid: f"译：{jp}" for pid, jp in lines}

            llm.chat_json.side_effect = fake_json
            llm.chat_text.return_value = "章节摘要内容。"

            res = TranslationRunner(cfg=cfg, llm=llm).run(book, out_txt, work_dir)
            self.assertEqual(res.status, "ok")
            # Proven concurrent execution across chapters despite summaries enabled!
            self.assertTrue(parallel_proven.is_set(), "Expected ch1 and ch2 to execute concurrently in parallel_chapter_continuity mode")
            # Ch 2 prompt carries whole-book narrative skeleton POV + ch1 outline fallback + ch1 JP tail bridge
            ch2_prompt = captured_translate_prompts["ch2"]
            self.assertIn("【全书叙事骨架与本章视角】", ch2_prompt)
            self.assertIn("第一人称·真田", ch2_prompt)
            self.assertIn("备用钥匙", ch2_prompt)
            self.assertIn("第一章女主接过备用钥匙", ch2_prompt)
            self.assertIn("「ありがとう、真田くん」", ch2_prompt)
            # Ch 3 sees recurring quote from Ch 2
            self.assertIn("明天见咯", captured_translate_prompts["ch3"])

    def test_early_summary_short_name_recall_and_post_chapter_dynamic_updates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = WorkState(root / "work_recall")
            spine = [f"ch{n:02d}.xhtml" for n in range(7)]
            state.set_chapter_order(spine)
            state.upsert_character("愛川素直", zh_name="爱川素直", aliases=["素直", "小直"], locked=True)
            state.upsert_character("真田秋也", zh_name="真田秋也", locked=True)

            # Chapter 0 summary uses ONLY short nickname "小直" and surname "真田" (not full names)
            state.record_chapter_summary("ch00.xhtml", "小直在天台把发卡交给真田保管。")
            for n in range(1, 6):
                state.record_chapter_summary(f"ch{n:02d}.xhtml", f"第{n}章的普通日常。")

            recalled = state.format_recent_summaries(
                limit=3,
                up_to_href="ch06.xhtml",
                relevant_text="素直は真田くんに微笑みかけた。",
            )
            self.assertIn("小直在天台把发卡交给真田保管", recalled)
            self.assertIn("第5章的普通日常", recalled)
            self.assertNotIn("第1章的普通日常", recalled)

        # Tagged-line & JSON summary dynamic parsing + pipeline writeback
        raw_tagged = (
            "澪代为保管备用钥匙，对方改口称她为澪姐。\n"
            "【称呼变化】主角→澪：学姐→澪姐\n"
            "【关键原话】まだ、預かってて => 你再替我收一阵吧\n"
            "【新出场词条】白波高校 => 白波高中（术语）；早瀬 => 早濑（角色）"
        )
        clean_sum, dyn = parse_chapter_summary_response(raw_tagged)
        self.assertEqual(clean_sum, "澪代为保管备用钥匙，对方改口称她为澪姐。")
        self.assertEqual(dyn["address_shifts"], ["主角→澪：学姐→澪姐"])
        self.assertEqual(dyn["recurring_quotes"], [{"jp": "まだ、預かってて", "zh": "你再替我收一阵吧"}])
        self.assertIn("白波高校", dyn["new_terms"])
        self.assertIn("早瀬", dyn["new_characters"])

        # Plain-text response remains untouched
        plain_sum, plain_dyn = parse_chapter_summary_response("纯文本摘要。")
        self.assertEqual(plain_sum, "纯文本摘要。")
        self.assertFalse(any(plain_dyn.values()))

        # Pipeline writes parsed chapter dynamics back into WorkState after chapter completion
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            book = root / "dyn.txt"
            book.write_text("第一章　再会\n「澪姉さん、合鍵です」\n", encoding="utf-8")
            work_dir = root / "work"
            out_txt = root / "out.txt"
            cfg = deep_merge(
                DEFAULT_CONFIG,
                {
                    "pipeline": {
                        "mode": "turbo",
                        "enable_glossary_extract": False,
                        "enable_web_lore_search": False,
                        "enable_critic": False,
                        "enable_chapter_summary": True,
                    },
                    "search": {"enabled": False},
                },
            )
            llm = Mock(spec=LLMClient)
            llm.get_stats.return_value = LLMStats(0, 0, 0, 0, 0, 0)
            llm.chat_json.return_value = {"P0001": "第一章 再会", "P0002": "“澪姐，这是备用钥匙。”"}
            llm.chat_text.return_value = raw_tagged

            sys_sum, usr_sum = build_chapter_summary_prompts("第一章 再会")
            self.assertNotIn("终审", sys_sum)
            self.assertIn("概括以下章节", usr_sum)

            TranslationRunner(cfg=cfg, llm=llm).run(book, out_txt, work_dir)
            st = WorkState(work_dir)
            self.assertEqual(st.glossary["chapter_summaries"][0]["summary"], clean_sum)
            self.assertIn("主角→澪：学姐→澪姐", st.glossary["style_profile"]["address_rules"])
            self.assertEqual(st.glossary["terms"]["白波高校"]["zh_name"], "白波高中")
            self.assertEqual(st.glossary["characters"]["早瀬"]["zh_name"], "早濑")
            self.assertTrue(
                any(q["zh"] == "你再替我收一阵吧" for q in st.glossary["narrative_skeleton"]["recurring_quotes"])
            )

    def test_pre_pack_consistency_audit_and_agent_entity_scanner_guardrails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            epub_in = _build_rich_epub(root / "audit.epub")
            work_dir = root / "work"
            out_epub = root / "audit_zh.epub"

            # 1. init_book_workspace classifies non-story pages, skips them in opening_preview, and warns missing style_profile
            init_res = agent.init_book_workspace(epub_in, work_dir)
            self.assertIn("Text/p-caution.xhtml", init_res["non_story_chapters"])
            self.assertIn("Text/p-toc.xhtml", init_res["non_story_chapters"])
            self.assertIn("Text/p-colophon.xhtml", init_res["non_story_chapters"])
            self.assertIn("防波堤", init_res["opening_preview"])
            self.assertNotIn("無断転載", init_res["opening_preview"])
            self.assertFalse(init_res["style_profile_configured"])
            self.assertTrue(init_res["warnings"])

            # 2. Fast local entity pre-scanner works via Python API, MCP handle_request, and CLI
            scan_res = agent.scan_book_entities(work_dir, top_k=20)
            self.assertTrue(scan_res["style_profile_missing"])
            self.assertEqual(scan_res["story_chapters_count"], 2)
            self.assertEqual(len(scan_res["non_story_chapters"]), 3)
            char_names = [c["jp"] for c in scan_res["character_candidates"]]
            term_names = [t["jp"] for t in scan_res["term_candidates"]]
            self.assertIn("真田", char_names)
            self.assertIn("素直", char_names)
            self.assertIn("星屑の約束", term_names)
            self.assertGreaterEqual(scan_res["first_person_pronouns"]["narration"].get("私", 0), 2)

            mcp_resp = handle_request(
                {
                    "jsonrpc": "2.0",
                    "id": 99,
                    "method": "tools/call",
                    "params": {"name": "scan_book_entities", "arguments": {"work_dir": str(work_dir)}},
                }
            )
            assert mcp_resp is not None
            self.assertFalse(mcp_resp["result"]["isError"])
            mcp_payload = json.loads(mcp_resp["result"]["content"][0]["text"])
            self.assertEqual(mcp_payload["story_chapters_count"], 2)

            repo_root = Path(__file__).resolve().parent.parent
            cli_proc = subprocess.run(
                [sys.executable, str(repo_root / "translate_epub.py"), "agent", "scan-entities", "-w", str(work_dir)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                cwd=str(repo_root),
            )
            self.assertEqual(cli_proc.returncode, 0, cli_proc.stderr)
            self.assertEqual(json.loads(cli_proc.stdout)["story_chapters_count"], 2)

            # 3. Missing style_profile guardrail appears in get_workflow_status & get_next_batch, then clears once configured
            st_before = agent.get_workflow_status(work_dir)
            self.assertFalse(st_before["style_profile_configured"])
            self.assertTrue(st_before["warnings"])
            b_ch1_before = agent.get_next_batch(work_dir, chapter_href="Text/ch01.xhtml")
            self.assertTrue(b_ch1_before["warnings"])

            agent.update_glossary_entries(
                work_dir,
                characters={"真田秋也": {"zh_name": "真田秋也", "aliases": ["真田"]}},
                terms={"合鍵": {"zh_name": "备用钥匙", "locked": False, "source": "ai"}},
                style_profile={"genre_tone": "清透青春", "narrative_pov": "第一人称·私"},
                narrative_skeleton={"chapters": [{"href": "Text/ch01.xhtml", "pov": "第一人称·爱川素直"}]},
                lock=False,
            )
            st_after = agent.get_workflow_status(work_dir)
            self.assertTrue(st_after["style_profile_configured"])
            self.assertEqual(st_after["warnings"], [])
            b_ch1_after = agent.get_next_batch(work_dir, chapter_href="Text/ch01.xhtml")
            self.assertEqual(b_ch1_after["warnings"], [])
            self.assertIn("第一人称·爱川素直", b_ch1_after["narrative_context"])

            # 4. Submit intentionally inconsistent translations across TOC, honorifics, 『…』 terms, and unlocked glossary
            agent.submit_translation_batch(
                work_dir,
                "Text/p-caution.xhtml",
                {"P0001": "本电子书依据纸质底本制作，禁止擅自转载与复制。"},
            )
            agent.submit_translation_batch(
                work_dir,
                "Text/p-toc.xhtml",
                {"P0001": "目录", "P0002": "第一章 海边约定", "P0003": "第二章 夏日终了"},
            )
            agent.submit_translation_batch(
                work_dir,
                "Text/ch01.xhtml",
                {
                    "P0001": "第一章 海畔之约",  # Mismatch vs TOC "第一章 海边约定"
                    "P0002": "我在防波堤上等真田学长。",  # Honorific: 学长
                    "P0003": "“早上好，素直同学。”真田学长笑道。",
                    "P0004": "手边放着《星屑之约》书签和旧备用钥匙。",  # 『星屑の約束』 -> 星屑之约; 合鍵 -> 备用钥匙
                },
                summary="第一章完成。",
            )
            agent.submit_translation_batch(
                work_dir,
                "Text/ch02.xhtml",
                {
                    "P0001": "第二章 夏日终了",
                    "P0002": "我再次追上真田前辈的背影。",  # Honorific drift: 前辈 vs 学长
                    "P0003": "“素直同学，别忘了《星尘之约》。”真田前辈说道。",  # 『…』 drift: 星尘之约 vs 星屑之约
                    "P0004": "兜里的旧万能钥匙轻轻响了一声。",  # Unlocked term drift: 万能钥匙 vs 备用钥匙
                },
                summary="第二章完成。",
            )
            agent.submit_translation_batch(
                work_dir,
                "Text/p-colophon.xhtml",
                {"P0001": "作者 榛名丼", "P0002": "发行方 KADOKAWA 电击文库", "P0003": "© 2023 Haruna Don 版权所有。"},
            )

            pack_bad = agent.pack_translated_book(work_dir, out_epub)
            self.assertGreaterEqual(pack_bad["consistency_issue_count"], 4)
            report_text = Path(pack_bad["qa_report_path"]).read_text(encoding="utf-8")
            self.assertIn("跨章目录标题不一致", report_text)
            self.assertIn("跨章称谓译法不一致", report_text)
            self.assertIn("跨章专名译法不一致", report_text)
            self.assertIn("跨章词表译法分裂", report_text)

            # 5. Fix all 4 inconsistencies and repack -> consistency_issue_count drops to 0
            agent.submit_translation_batch(work_dir, "Text/ch01.xhtml", {"P0001": "第一章 海边约定"})
            agent.submit_translation_batch(
                work_dir,
                "Text/ch02.xhtml",
                {
                    "P0002": "我再次追上真田学长的背影。",
                    "P0003": "“素直同学，别忘了《星屑之约》。”真田学长说道。",
                    "P0004": "兜里的旧备用钥匙轻轻响了一声。",
                },
            )
            pack_clean = agent.pack_translated_book(work_dir, out_epub)
            self.assertEqual(pack_clean["consistency_issue_count"], 0)
            self.assertEqual(pack_clean["qa_issue_count"], 0)

            # Direct unit check of audit_book_consistency on empty input
            self.assertEqual(audit_book_consistency([], {}), [])


if __name__ == "__main__":
    unittest.main()
