"""Tests for Sumiwataru core config, WorkState v2/v4-migration, prompts, and postprocess QA."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

import yaml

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
from sumiwataru.epub_io import ParagraphItem, chunk_paragraphs
from sumiwataru.postprocess import check_paragraph_qa, clean_punctuation, collect_style_hints, needs_critic_review
from sumiwataru.prompts import (
    NARRATIVE_GUIDE,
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

    def test_config_yaml_style_presets_synced_and_rich_few_shot(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        yaml_raw = yaml.safe_load((repo_root / "config.yaml").read_text(encoding="utf-8"))
        cfg = load_config()

        self.assertEqual(yaml_raw["style"]["presets"], STYLE_PRESETS)
        self.assertEqual(cfg["style"]["presets"], STYLE_PRESETS)
        self.assertEqual(
            set(STYLE_PRESETS.keys()),
            {"lucid_grace", "crisp_modern", "literary_cinematic", "snappy_banter"},
        )
        for preset_id, preset in STYLE_PRESETS.items():
            self.assertGreaterEqual(len(preset["principles"]), 4, preset_id)
            self.assertGreaterEqual(len(preset["few_shot_examples"]), 5, preset_id)
            for ex in preset["few_shot_examples"]:
                self.assertTrue(str(ex.get("jp", "")).strip(), preset_id)
                self.assertTrue(str(ex.get("zh", "")).strip(), preset_id)
                self.assertEqual(
                    check_paragraph_qa("", "P0001", ex["zh"], ex["jp"]),
                    [],
                    f"QA issue in {preset_id} few_shot: {ex['zh']}",
                )
                self.assertEqual(
                    collect_style_hints(ex["zh"], ex["jp"]),
                    [],
                    f"Style hint in {preset_id} few_shot: {ex['zh']}",
                )

    def test_prompts_craft_criteria_and_mock_routing_keywords(self) -> None:
        for kw in ("简", "信", "达", "雅", "承前省主语", "它/它们", "轻小说"):
            self.assertIn(kw, NARRATIVE_GUIDE)
        self.assertTrue(any(k in NARRATIVE_GUIDE for k in ("声纹", "声口")))
        self.assertTrue(any(k in NARRATIVE_GUIDE for k in ("微动作", "分镜")))
        self.assertTrue(any(k in NARRATIVE_GUIDE for k in ("单行", "卡点")))

        paras = [ParagraphItem("P0001", "机の上の封筒を手に取り、そっと開いた。", "p")]

        sys_ext, usr_ext = build_glossary_extract_prompts("本文テスト", "", "", book_title="テスト作品")
        self.assertIn("提炼", sys_ext)
        self.assertNotIn("终审", sys_ext)
        self.assertIn('"characters"', usr_ext)
        self.assertIn("uncertain", usr_ext)

        sys_fused, _ = build_fused_translate_prompts(paras, "", "", [], [], "lucid_grace")
        self.assertIn("一次成稿", sys_fused)
        self.assertNotIn("初译", sys_fused)
        self.assertNotIn("终审", sys_fused)
        self.assertIn("承前省略", sys_fused)
        self.assertIn("它/它们", sys_fused)
        self.assertIn("轻小说", sys_fused)
        for kw in ("简", "信", "达", "雅"):
            self.assertIn(kw, sys_fused)
        self.assertTrue(any(k in sys_fused for k in ("声纹", "脑内", "微动作", "单行")))

        sys_draft, _ = build_draft_prompts(paras, "", "", [], "简·信·达·雅")
        self.assertIn("初译", sys_draft)
        self.assertNotIn("一次成稿", sys_draft)
        self.assertNotIn("终审", sys_draft)
        self.assertIn("承前省略", sys_draft)
        self.assertIn("它/它们", sys_draft)
        self.assertIn("轻小说", sys_draft)
        self.assertTrue(any(k in sys_draft for k in ("吐槽", "尾音", "拟声", "单行")))

        sys_polish, _ = build_polish_prompts(paras, {"P0001": "拿起桌上的信封，轻轻拆开。"}, "", [], "lucid_grace")
        self.assertNotIn("一次成稿", sys_polish)
        self.assertNotIn("终审", sys_polish)
        self.assertIn("它/它们", sys_polish)
        self.assertIn("轻小说", sys_polish)
        for kw in ("简", "信", "达", "雅"):
            self.assertIn(kw, sys_polish)
        self.assertTrue(any(k in sys_polish for k in ("声纹", "微动作", "少年")))

        sys_critic, usr_critic = build_critic_prompts(
            paras,
            {"P0001": "拿起桌上的信封，轻轻拆开。"},
            "",
            "lucid_grace",
            review_pids=["P0001"],
            concerns={"P0001": ["文风提示：示例"]},
        )
        self.assertIn("终审", sys_critic)
        self.assertIn('"fixes"', usr_critic)
        self.assertIn("文风提示：示例", usr_critic)
        self.assertIn("轻小说", sys_critic)
        for kw in ("简", "信", "达", "雅"):
            self.assertIn(kw, sys_critic)
        self.assertTrue(any(k in sys_critic for k in ("口吻", "声音", "老气", "吐槽", "单行")))

        sys_sum, usr_sum = build_chapter_summary_prompts("第一章 内容")
        self.assertNotIn("终审", sys_sum)
        self.assertIn("概括以下章节", usr_sum)

    def test_collect_style_hints_detection_and_zero_false_positives(self) -> None:
        self.assertTrue(
            collect_style_hints(
                "桌上的杯子和书包，它们都落了一层灰。",
                "机の上のコップとかばんは埃をかぶっていた。",
            )
        )
        self.assertTrue(collect_style_hints("白色的窗帘的微弱的光的影子落在地板上。"))
        self.assertTrue(collect_style_hints("我也有过在雨夜里独自迷路的经历。"))
        self.assertTrue(collect_style_hints("她像猫似的蜷在沙发上，一副快睡着了的样子。"))
        self.assertTrue(collect_style_hints("他眼底闪过一抹笑意，悄然勾起唇角。"))

        stiff_and_clause_cases = [
            (
                "猫を追い払うようにしっしと片手を振る。",
                "她挥着一只手发出“去去”的声音。",
            ),
            (
                "「もういい」と彼女は冷たく言った。",
                "她用冷淡的口吻说道：“够了。”",
            ),
            (
                "ゾンビに追われたときも、家族に置いていかれたときも、サメに襲われたときも、彼は頬をかいていた。",
                "被僵尸追的时候，被家人丢下的时候，被鲨鱼袭击的时候，他都在挠脸。",
            ),
        ]
        for idx, (src_jp, bad_zh) in enumerate(stiff_and_clause_cases, 1):
            self.assertTrue(collect_style_hints(bad_zh, src_jp), f"Expected style hints on: {bad_zh}")
            self.assertEqual(check_paragraph_qa("", f"S{idx:03d}", bad_zh, src_jp), [])
            self.assertEqual(
                needs_critic_review([ParagraphItem(f"S{idx:03d}", src_jp, "p")], {f"S{idx:03d}": bad_zh}),
                [f"S{idx:03d}"],
                f"Expected needs_critic_review trigger on: {bad_zh}",
            )

        for clean_zh in (
            "“爱蜜莉雅握紧了苍穹之剑。”",
            "“爱蜜莉雅拿起了苍穹之剑。”(P0001)",
            "“莉乃，我们走。”",
            "“再等五秒。”",
            "嘴上说着才没有在意，眼神却诚实得要命。这人哪来的自信觉得自己藏得住啊。",
            "“别、别误会了！只是刚好顺路多买了一份而已，不吃就拿去喂猫吧！”",
            "指尖刚勾住袖口，又在半空顿了顿，终究只是把掌心的手机按亮又摁灭。",
        ):
            self.assertEqual(collect_style_hints(clean_zh), [], f"False positive on: {clean_zh}")

        duel_jp = (
            "「動くな」背伸びして襟元を整える彼女の指先が鎖骨をかすめ、一瞬だけ止まる。"
            "「ボタン、掛け違えてる」目の前のつむじを見下ろして喉を鳴らしつつ、彼は「寝ぼけてたんだよ」と強がった。彼女は小さく鼻を鳴らした。"
        )
        duel_zh = (
            "“别动。”她踮脚替他理平领口，指尖擦过锁骨时顿了半拍，“扣子系歪了。”"
            "他低头看着近在咫尺的发旋，喉结滚了滚，却嘴硬地回了一句：“昨晚睡迷糊了才这样——再说，这不挺好吗？”"
            "她轻轻哼了一声，指尖顺势在衣襟上拍了两下才收回。"
        )
        self.assertGreaterEqual(len(duel_zh), 95)
        self.assertLessEqual(len(duel_zh), 120)
        self.assertEqual(duel_zh.count("他"), 2)
        self.assertEqual(duel_zh.count("她"), 2)
        self.assertEqual(collect_style_hints(duel_zh, duel_jp), [])
        self.assertEqual(
            needs_critic_review([ParagraphItem("D0001", duel_jp, "p")], {"D0001": duel_zh}),
            [],
        )

        palm_path = Path(__file__).resolve().parent.parent / "docs" / "examples" / "palm-bilingual.txt"
        palm_lines = [line.strip() for line in palm_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        self.assertGreaterEqual(len(palm_lines), 8)
        self.assertEqual(len(palm_lines) % 2, 0)
        for idx in range(0, len(palm_lines), 2):
            jp_line, zh_line = palm_lines[idx], palm_lines[idx + 1]
            self.assertEqual(collect_style_hints(zh_line, jp_line), [], f"False positive on palm sample: {zh_line}")
            self.assertEqual(
                needs_critic_review([ParagraphItem(f"P{idx:04d}", jp_line, "p")], {f"P{idx:04d}": zh_line}),
                [],
                f"Critic false positive on palm sample: {zh_line}",
            )

    def test_scene_chunking_style_profile_alias_recall_and_false_friend_qa(self) -> None:
        # 1. Dual-cap chunk_paragraphs caps dialogue-heavy bursts instead of creating 85-paragraph blocks
        dialogue_burst = [ParagraphItem(f"P{i:04d}", f"「一言{i}」", "p") for i in range(1, 86)]
        chunks = chunk_paragraphs(dialogue_burst, max_chars=1600)
        self.assertGreaterEqual(len(chunks), 3)
        self.assertTrue(all(len(c) <= 35 for c in chunks))
        self.assertEqual([p.pid for c in chunks for p in c], [p.pid for p in dialogue_burst])

        # 2. WorkState style_profile & partial/alias character matching prevent voice-sheet loss
        with tempfile.TemporaryDirectory() as tmp:
            state = WorkState(Path(tmp) / "work")
            state.merge_extracted_glossary(
                {
                    "style_profile": {
                        "genre_tone": "校园青春恋爱·透明微酸",
                        "narrative_pov": "第一人称少女贴身独白",
                        "address_rules": ["素直→小直：平语带刺"],
                        "motifs_and_wordplay": ["浮上/沈む呼应海与睡床"],
                    },
                    "characters": {
                        "愛川素直": {
                            "zh_name": "爱川素直",
                            "aliases": ["素直"],
                            "gender": "女",
                            "first_person": "あたし",
                            "speech_style": "任性冷淡、短句带刺",
                        },
                        "真田秋也": {
                            "zh_name": "真田秋也",
                            "gender": "男",
                            "first_person": "俺",
                            "speech_style": "寡言稳重、克制温柔",
                        },
                    },
                }
            )
            # Only short surname/given name appear in batch text — both voice sheets must still be recalled
            prompt_glossary = state.format_glossary_for_prompt(filter_text="素直は真田くんに微笑んだ。")
            self.assertIn("校园青春恋爱·透明微酸", prompt_glossary)
            self.assertIn("爱川素直", prompt_glossary)
            self.assertIn("真田秋也", prompt_glossary)
            self.assertIn("任性冷淡、短句带刺", prompt_glossary)

        # 3. Katakana boundary protects アキレス腱 from false-flagging locked name アキ -> 秋
        names = [("アキ", "秋")]
        self.assertEqual(
            check_paragraph_qa("ch1.xhtml", "P0001", "鞋跟顶着我的跟腱。", "アキレス腱に当たる。", names),
            [],
        )
        miss_aki = check_paragraph_qa("ch1.xhtml", "P0002", "“我们走吧。”", "「アキ、行こう」", names)
        self.assertTrue(any("アキ → 秋" in i.reason for i in miss_aki))

        # 4. Pure-Kanji heading/date does not false-flag as untranslated
        self.assertEqual(check_paragraph_qa("ch1.xhtml", "P0003", "引用文献", "引用文献"), [])
        self.assertEqual(
            check_paragraph_qa("ch1.xhtml", "P0004", "二〇二二年十二月　榛名丼", "二〇二二年十二月　榛名丼"),
            [],
        )

        # 5. JP->CN false friends are caught by hard QA and trigger Critic
        ff_cases = [
            ("耳の穴にじわじわと、生温かいお湯が入り込んでくる気がした。", "只觉得耳朵眼里正一点点渗进温热的汤水。"),
            ("机の上に手紙が置いてあった。", "桌上放着一卷手纸。"),
            ("冷たい床に座り込んだ。", "一屁股坐到冰凉的床上。"),
        ]
        for idx, (src_jp, bad_zh) in enumerate(ff_cases, 1):
            qa = check_paragraph_qa("ch1.xhtml", f"F{idx:03d}", bad_zh, src_jp)
            self.assertTrue(any("假朋友" in i.reason for i in qa), f"Expected false-friend QA on: {bad_zh}")
            self.assertEqual(
                needs_critic_review([ParagraphItem(f"F{idx:03d}", src_jp, "p")], {f"F{idx:03d}": bad_zh}),
                [f"F{idx:03d}"],
            )

        # 6. Japanese syntax calques & stiff classical words caught, while intentional anaphora is spared
        calque_cases = [
            ("膜が張ったように見えるのは、ベッドに横になっている彼女の視界が、まだ明瞭じゃないからだ。", "眼前像是蒙了一层薄膜，是因为横躺在床上的那一位，视野还没能清明过来。"),
            ("ぱちりと目蓋を開く。", "我啪地睁开眼皮。"),
            ("素直と違って、私は読書が好きなのだ。", "和素直不同，我是喜欢读书的。"),
            ("口を動かしているクラスメイトたち。", "同龄的同学们翕动着嘴巴。"),
        ]
        for idx, (src_jp, bad_zh) in enumerate(calque_cases, 1):
            self.assertTrue(collect_style_hints(bad_zh, src_jp), f"Expected style hint on: {bad_zh}")
            self.assertEqual(
                needs_critic_review([ParagraphItem(f"C{idx:03d}", src_jp, "p")], {f"C{idx:03d}": bad_zh}),
                [f"C{idx:03d}"],
            )

        # Intentional emotional anaphora in source Japanese must not false-flag pronoun clutter
        anaphora_jp = "「私と動物園に行くために。私と遊園地に行くために。私とお祭りに行くために。私と映画館に行くために」"
        anaphora_zh = "“为了和我去动物园。为了和我去游乐园。为了和我逛祭典。为了和我去看电影。”"
        self.assertEqual(collect_style_hints(anaphora_zh, anaphora_jp), [])

        # 7. Default fused/polish prompts use positive-only few-shot (zero negative priming)
        _, usr_fused = build_fused_translate_prompts(
            [ParagraphItem("P0001", "「おはよう」", "p")], "", "", [], [], "lucid_grace"
        )
        self.assertNotIn("避坑：", usr_fused)
        self.assertIn("活译：", usr_fused)

        # 8. Natural literary Chinese vocabulary must not false-flag style hints or Critic
        for literary_zh in (
            "雨声渐渐退远，唯独指尖残留的凉意，显得格外真切。",
            "她径直朝窗边走去，不知为何心里泛起几分不安。",
            "微风悄然拂过颊边，我被拜托保管这把钥匙，不由得放轻了脚步。",
            "从某种程度上说，这或许也是件好事。",
        ):
            self.assertEqual(collect_style_hints(literary_zh), [], f"False positive on literary Chinese: {literary_zh}")
            self.assertEqual(
                needs_critic_review([ParagraphItem("L0001", "テスト文。", "p")], {"L0001": literary_zh}),
                [],
                f"Critic false positive on literary Chinese: {literary_zh}",
            )

        # 9. Critic glossary scope enforces unlocked characters but skips unlocked AI generic terms
        ai_gloss = {
            "characters": {"リノ": {"zh_name": "莉乃", "source": "ai", "locked": False}},
            "terms": {"スクールバッグ": {"zh_name": "学校书包", "source": "ai", "locked": False}},
        }
        self.assertEqual(
            needs_critic_review(
                [ParagraphItem("T0001", "スクールバッグを抱えた。", "p")],
                {"T0001": "她抱紧了书包。"},
                glossary=ai_gloss,
                confirmed_only=True,
                include_unlocked_characters=True,
            ),
            [],
        )
        self.assertEqual(
            needs_critic_review(
                [ParagraphItem("T0002", "リノが笑った。", "p")],
                {"T0002": "丽娜笑了。"},
                glossary=ai_gloss,
                confirmed_only=True,
                include_unlocked_characters=True,
            ),
            ["T0002"],
        )


if __name__ == "__main__":
    unittest.main()
