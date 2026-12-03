"""Tests for Sumiwataru core config, WorkState v2/v4-migration, prompts, and postprocess QA."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from sumiwataru import APP_NAME, APP_SUBTITLE
from sumiwataru.config import (
    DEFAULT_CONFIG,
    PROVIDER_PRESETS,
    STYLE_PRESETS,
    UserProfile,
    get_active_profile,
    get_provider_preset,
    load_config,
    load_env_file,
    load_profiles,
    save_config,
    save_profiles,
)
from sumiwataru.epub_io import ParagraphItem
from sumiwataru.postprocess import check_paragraph_qa, clean_punctuation, needs_critic_review
from sumiwataru.prompts import (
    build_chapter_summary_prompts,
    build_critic_prompts,
    build_draft_prompts,
    build_fused_translate_prompts,
    build_glossary_extract_prompts,
    build_lore_disambiguation_prompts,
    build_polish_prompts,
    resolve_style_preset,
    split_text_for_extraction,
)
from sumiwataru.state import WorkState


class TestCoreModules(unittest.TestCase):
    def test_config_presets_profiles_and_env_loader(self) -> None:
        self.assertEqual(APP_NAME, "澄渡 · Sumiwataru")
        self.assertEqual(APP_SUBTITLE, "清澄灵气流日语轻小说 EPUB 翻译器")
        self.assertGreaterEqual(len(PROVIDER_PRESETS), 13)
        self.assertEqual(get_provider_preset("anthropic")["protocol"], "anthropic")
        self.assertEqual(get_provider_preset("claude")["id"], "anthropic")
        self.assertEqual(get_provider_preset("sakura")["id"], "vllm")
        self.assertEqual(len(STYLE_PRESETS), 4)
        for key in ("lucid_grace", "crisp_modern", "literary_cinematic", "snappy_banter"):
            self.assertIn(key, STYLE_PRESETS)

        cfg = load_config()
        self.assertEqual(cfg["pipeline"]["mode"], "turbo")
        self.assertEqual(cfg["epub"]["target_lang"], "zh-CN")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            custom_cfg = dict(DEFAULT_CONFIG)
            custom_cfg["pipeline"] = dict(DEFAULT_CONFIG["pipeline"])
            custom_cfg["pipeline"]["concurrency"] = 10
            cfg_file = save_config(custom_cfg, tmp_path / "cfg.yaml")
            reloaded = load_config(cfg_file)
            self.assertEqual(reloaded["pipeline"]["concurrency"], 10)

            env_file = tmp_path / ".env"
            env_file.write_text(
                '# comment line\n'
                'LLM_API_KEY="sk-test-123" # inline comment\n'
                "export LLM_PROVIDER='deepseek'\n"
                "SHIORI_ESCAPED=\"line1\\nline2\"\n",
                encoding="utf-8",
            )
            parsed = load_env_file(env_file, override=True)
            self.assertEqual(parsed["LLM_API_KEY"], "sk-test-123")
            self.assertEqual(parsed["LLM_PROVIDER"], "deepseek")
            self.assertEqual(parsed["SHIORI_ESCAPED"], "line1\nline2")
            self.assertEqual(os.environ.get("LLM_API_KEY"), "sk-test-123")

            prof_path = tmp_path / "profiles.json"
            p1 = UserProfile(id="p1", name="DeepSeek", provider="deepseek", api_key="k1", active=False)
            p2 = UserProfile(
                id="p2",
                name="Claude",
                provider="anthropic",
                protocol="anthropic",
                api_key="k2",
                active=True,
            )
            save_profiles([p1, p2], prof_path)
            loaded_profiles = load_profiles(prof_path)
            self.assertEqual(len(loaded_profiles), 2)
            active = get_active_profile(prof_path)
            self.assertIsNotNone(active)
            self.assertEqual(active.id, "p2")
            self.assertEqual(active.protocol, "anthropic")

    def test_state_v4_migration_lock_protection_and_thread_safety(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "work"
            work_dir.mkdir(parents=True)

            # Seed legacy v4 glossary.json with string terms
            legacy_glossary = {
                "characters": {
                    "莉乃": {
                        "zh_name": "莉乃",
                        "gender": "女",
                        "first_person": "私",
                        "speech_style": "温柔坚定",
                        "notes": "主角",
                    }
                },
                "terms": {
                    "蒼穹の剣": "苍穹之剑",
                },
                "chapter_summaries": [{"href": "ch1.xhtml", "summary": "初遇"}],
            }
            (work_dir / "glossary.json").write_text(
                json.dumps(legacy_glossary, ensure_ascii=False),
                encoding="utf-8",
            )

            state = WorkState(work_dir)
            self.assertEqual(state.glossary["schema_version"], 2)
            term_entry = state.glossary["terms"]["蒼穹の剣"]
            self.assertIsInstance(term_entry, dict)
            self.assertEqual(term_entry["zh_name"], "苍穹之剑")

            # Lock & official protection against AI overwrite
            state.upsert_term("蒼穹の剣", zh_name="官方苍穹剑", source="official_web", locked=True)
            state.upsert_character("リリス", zh_name="莉莉丝", source="user", locked=True)
            state.merge_extracted_glossary(
                {
                    "characters": {
                        "リリス": {"zh_name": "李丽丝", "gender": "女", "source": "ai"}
                    },
                    "terms": {
                        "蒼穹の剣": {"zh_name": "蓝天剑", "source": "ai"},
                        "星詠み": {"zh_name": "星咏", "confidence": "uncertain", "category": "skill"},
                    },
                }
            )
            self.assertEqual(state.glossary["characters"]["リリス"]["zh_name"], "莉莉丝")
            self.assertEqual(state.glossary["terms"]["蒼穹の剣"]["zh_name"], "官方苍穹剑")
            self.assertEqual(state.glossary["terms"]["星詠み"]["zh_name"], "星咏")

            uncertain = state.get_uncertain_entries()
            uncertain_terms = {u["jp_term"] for u in uncertain}
            self.assertIn("星詠み", uncertain_terms)
            self.assertNotIn("リリス", uncertain_terms)
            self.assertNotIn("蒼穹の剣", uncertain_terms)

            # Chapter ordering for rolling summaries
            state.set_chapter_order(["ch1.xhtml", "ch2.xhtml", "ch3.xhtml"])
            state.record_chapter_summary("ch2.xhtml", "抵达王都")
            state.record_chapter_summary("ch3.xhtml", "夜袭")
            recent_for_ch2 = state.format_recent_summaries(limit=3, up_to_href="ch2.xhtml")
            self.assertIn("初遇", recent_for_ch2)
            self.assertNotIn("夜袭", recent_for_ch2)

            # Thread-safe concurrent writes
            errors: list[Exception] = []

            def worker(idx: int) -> None:
                try:
                    state.upsert_term(f"Term{idx}", zh_name=f"词条{idx}")
                    state.set_lore_cache(f"key_{idx}", {"status": "not_found", "zh_name": ""})
                    state.save_chapter_cache(f"ch_{idx % 2}.xhtml", {f"P{idx:04d}": {"final": f"译{idx}"}})
                except Exception as exc:  # pragma: no cover
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            self.assertIsNotNone(state.get_lore_cache("key_5"))

    def test_prompts_and_postprocess_qa(self) -> None:
        name, voice, examples = resolve_style_preset({"active_preset": "snappy_banter", "custom_principles": "保留吐槽节奏"})
        self.assertIn("轻快吐槽流", name)
        self.assertIn("保留吐槽节奏", voice)
        self.assertGreaterEqual(len(examples), 1)

        long_text = "\n".join([f"第{i}行のテスト文章です。" for i in range(200)])
        windows = split_text_for_extraction(long_text, window_chars=400, overlap_chars=60)
        self.assertGreater(len(windows), 2)

        s, u = build_glossary_extract_prompts("本文テスト", "", "", book_title="テスト作品")
        self.assertIn("uncertain", u)
        self.assertIn("テスト作品", u)

        paras = [ParagraphItem("P0001", "「おはよう、莉乃」", "p")]
        self.assertTrue(all(isinstance(x, tuple) and len(x) == 2 for x in [
            build_lore_disambiguation_prompts("莉乃", "character", "本", [{"title": "t", "zh_name": "莉乃"}]),
            build_fused_translate_prompts(paras, "", "", [], [], "lucid_grace"),
            build_draft_prompts(paras, "", "", [], "清澈"),
            build_polish_prompts(paras, {"P0001": "早安，莉乃"}, "", [], "lucid_grace"),
            build_critic_prompts(paras, {"P0001": "早安，莉乃"}, "", "lucid_grace"),
            build_chapter_summary_prompts("第一章 内容"),
        ]))

        cleaned_inside = clean_punctuation("　「テスト『本』...！」")
        self.assertEqual(cleaned_inside, "“テスト‘本’……！”")
        cleaned_title = clean_punctuation("『星屑の剣』を読み終えた――")
        self.assertEqual(cleaned_title, "《星屑の剣》を読み終えた——")

        issues_kana = check_paragraph_qa("ch1.xhtml", "P0001", "これは日本語が残っています", "これは日本語が残っています")
        self.assertTrue(any("假名" in i.reason for i in issues_kana))

        issues_quote = check_paragraph_qa("ch1.xhtml", "P0002", "“没有闭合的引号", "「閉じない」")
        self.assertTrue(any("引号" in i.reason for i in issues_quote))

        # Quality gate catches glossary miss & clean pass skips critic
        p_ok = ParagraphItem("P0001", "「莉乃、行くよ」", "p")
        p_miss = ParagraphItem("P0002", "「蒼穹の剣を抜いて！」", "p")
        glossary = {"characters": {"莉乃": {"zh_name": "莉乃"}}, "terms": {"蒼穹の剣": {"zh_name": "苍穹之剑"}}}
        flagged = needs_critic_review(
            [p_ok, p_miss],
            {"P0001": "“莉乃，我们走。”", "P0002": "“把蓝天剑拔出来！”"},
            glossary=glossary,
        )
        self.assertNotIn("P0001", flagged)
        self.assertIn("P0002", flagged)


if __name__ == "__main__":
    unittest.main()
