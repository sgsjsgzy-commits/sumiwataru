---
name: sumiwataru-translate
description: Translate whole Japanese light novels (.epub or .txt) into Simplified Chinese using Sumiwataru's (澄渡 · Sumiwataru) zero-API-key MCP server or agent CLI—prioritizing online official lore verification (Bangumi, Wikipedia, Moegirlpedia), applying 清澄灵气流 literary style, auditing QA flags, and packing horizontal Chinese EPUB/TXT output.
---

# Sumiwataru Whole-Book Light Novel Translation Skill

Use this skill whenever the user wants you (their subscribed AI agent) to translate a Japanese light novel (`.epub` or `.txt`) into high-quality Simplified Chinese using **澄渡 · Sumiwataru** **without requiring an external LLM API key**.

You may drive the workflow through either:
- **MCP Tools** (`sumiwataru` / `sumiwataru-mcp`, launched via `python -m sumiwataru.mcp_server` or `python translate_epub.py mcp`) — **preferred** when the `sumiwataru` MCP server is connected.
- **Agent CLI** (`python translate_epub.py agent ...`) — fallback whenever MCP tools are not registered in the current session.

---

## Interface Reference

| Stage | MCP Tool (`sumiwataru`) | Agent CLI (`python translate_epub.py agent ...`) |
| --- | --- | --- |
| 1. Init book | `init_book` | `agent init <input_path> [-w <work_dir>] [--preset <id>] [--bilingual] [--no-strip-furigana] [--chunk-max-chars 1600] [--chunk-max-paragraphs 0]` |
| 1b. Pre-scan entities | `scan_book_entities` | `agent scan-entities -w <work_dir> [--top-k 30]` |
| 2. Official lore lookup | `lookup_official_lore` | `agent lookup-lore -w <work_dir> [--terms ...] [--terms-json <json>] [--max-workers 6]` |
| 2b. Lock glossary | `update_glossary` | `agent update-glossary -w <work_dir> [--characters-json <json\|path>] [--terms-json <json\|path>] [--style-profile-json <json\|path>] [--narrative-skeleton-json <json\|path>] [--no-lock]` |
| 3a. Fetch chunk | `get_next_translation_batch` | `agent next -w <work_dir> [--batch-chunks 1] [--chapter-href <href>]` |
| 3b. Submit chunk | `submit_translation_batch` | `agent submit -w <work_dir> --chapter-href <href> (--translations <json\|-> \| --translations-file <path\|->) [--summary <text> \| --summary-file <path>]` |
| 4a. Check status | `get_book_status` | `agent status -w <work_dir>` |
| 4b. Pack book | `pack_translated_book` | `agent pack -w <work_dir> [-o <output_path>]` |

Available literary style presets (`--preset`): `lucid_grace` (default, 清澄灵气流 · 清透灵动 · 呼吸留白), `crisp_modern` (清爽现代流), `literary_cinematic` (文学电影感), `snappy_banter` (轻快吐槽流).

---

## Mandatory 4-Step Execution Workflow

### Step 1 — Initialize the Book Workspace
1. Run `init_book` (or `python translate_epub.py agent init <input_path> -w work/<book_name>`).
2. Inspect the returned `work_dir`, `book_meta`, `chapters`, `total_chunks`, `total_jp_chars`, and `opening_preview`.
3. If `chapters` already have progress on resume, verify via `get_book_status` / `agent status` before overwriting anything.

### Step 2 — Extract Glossary & Verify Official Lore FIRST
**Never invent character names, book titles, or established fantasy terms before checking official sources.**

1. Run `scan_book_entities` (or `agent scan-entities -w <work_dir>`) first to quickly surface ranked `character_candidates`, `term_candidates`, `first_person_pronouns`, `non_story_chapters` (`toc`/`caution`/`colophon`/`reference`), and opening `chapter_samples` (also inspect chapter JSONs if needed) to identify:
   - **Book Style Profile (`style_profile`)**: genre & atmosphere (`genre_tone`), main POV & monologue voice (`narrative_pov`), dialogue/banter rhythm (`dialogue_rhythm`), mutual address rules (`address_rules`), and recurring motifs or wordplay (`motifs_and_wordplay`). Do not start story translation while `style_profile_missing` / warnings are active.
   - **Characters**: Japanese name, common short names/nicknames (`aliases`, e.g. `愛川素直` -> `["素直", "愛川"]`), probable gender, first-person pronoun (`俺` / `僕` / `私` / `あたし`), speech style/tone, and honorific/relationship notes (use `relationship_stages` for later-chapter shifts so early chapters stay spoiler-free).
   - **Uncertain terms & optional `narrative_skeleton`**: skills, magic, items, titles, organizations, places, katakana coinages, the book title itself, plus chapter POV shifts / foreshadowing items / recurring quotes.
2. Seed uncertain entries or pass candidate lists into `lookup_official_lore` (or `agent lookup-lore -w <work_dir>`). This concurrently queries **Bangumi** (novel + anime character fallback), **Wikipedia (`ja -> zh` langlinks & `zhwiki` with `variant=zh-cn`)**, **Moegirlpedia**, and **Bing/DuckDuckGo** and caches results in `lore_cache.json`.
3. If any key work title or character returns `not_found` and you have your own web-search tool, run a quick web search (`"<book_title>" "<jp_term>" 中文 译名`) to verify whether a licensed publisher or anime/wiki translation already exists.
4. Only fall back to creative Chinese naming when no official or widely accepted translation exists.
5. Persist and lock confirmed names and the book voice bible via `update_glossary` (`lock: true`) with `characters`, `terms`, and `style_profile` objects.

### Step 3 — Translate Batches with 清澄灵气流 Principles & Self-Audit QA
Loop until `get_next_translation_batch` returns `done: true` (`has_more: false`):

1. **Fetch batch**: Call `get_next_translation_batch` (`batch_chunks: 1` or `2` depending on context size). Notice the payload already provides:
   - `paragraphs`: list of `{pid, text, tag_name, has_inline_markup, scene_break_before}` (scene-bounded chunks, ~24–33 paragraphs each)
   - `glossary_text`: whole-book `style_profile` + tiered character voice sheets (full cards for active cast + compact quick-ref for remaining cast/locked terms)
   - `recent_summaries` includes the three most recent available summaries and up to two earlier matches for returning characters or terms. Use the viewpoint character's knowledge at the time of the scene.
   - `context_before_jp` / `context_before_zh` pair up to 5 preceding paragraphs in reading order, including the previous chapter's ending. Use them to resolve a speaker change, a change of address, or a recurring phrase.
   - `context_after_jp` provides up to 2 read-only following Japanese paragraphs (never translate or output them) to anticipate trailing speaker reveals or tone shifts.
   - `style`: active preset principles and positive (`日文 / 活译`) few-shot examples
   - `expected_output_schema.required_pids` and `is_last_chunk_of_chapter`
2. **Translate with quality and fidelity** (default **清澄灵气流 `lucid_grace` — 简·信·达·雅 × 呼吸留白**):
   - **简 · 留白轻盈**：主语融进动作与视线流转里，承前省去多余代词，器物与五官不写“它/它们”；自然化开累赘长定语与僵硬解释壳，让句面清透得一口气顺读到底。
   - **信 · 贴耳在场与零假朋友**：沿视角人物当下的视线、呼吸与知情边界落笔，借敬语松紧、授受方向、改口停顿与未说出口的半句话传出心理距离；严防日汉假朋友（`お湯`=热水而非汤水、`床(ゆか)`=地板而非睡床、`手紙`=信件而非手纸、`勉強`=学习、`階段`=楼梯、`目蓋を開く`=睁眼而非睁开眼皮）。
   - **达 · 见人见境与呼吸节拍**：先在心里把画面、光影与微动作演活，再挑出最轻、最准、最有余韵的中文动词；短句与流水句错落成韵，守住单行停顿与翻页余味，摒弃生硬舞台腔。
   - **雅 · 听声辨人与清透体温**：让每句对白带着角色自己的年龄、体温与分寸，遮名可辨；文笔比原稿更透亮灵动，平静的句子可以平静地收住，不沾浮夸伪文艺套词，也不写成干瘪口水白话。
3. **Strict formatting rules**:
   - Return a 1:1 mapping for **every** `pid` in `required_pids`. Never omit, merge, split, or rename any `pid`.
   - Enforce every locked `glossary_text` translation consistently.
   - Use Simplified Chinese curved quotes `“”` for dialogue, `‘’` for nested quotes inside dialogue, and `《》` for work titles outside dialogue. Do not leave Japanese `「」` or `『』` brackets.
   - When `is_last_chunk_of_chapter` is `true`, pass a concise Chinese `summary` recording key events, changes of address, unresolved promises, and who holds a recurring object. Refresh the summary when revising a finished chapter.
4. **Submit & self-audit QA + Style Hints**:
   - Call `submit_translation_batch` (or `agent submit` with `--translations-file`).
   - Inspect **`qa_issue_count` / `qa_issues`** (hard defects: glossary deviations with kana boundary protection, JP→CN false friends such as `お湯→汤水` / `床→睡床` / `手紙→手纸`, dialogue punctuation/unclosed quotes, changed durations, self-correction or uncertainty drift, residual kana, untranslated lines, abnormal length ratios) and **`style_hint_count` / `style_hints`** (dense `的` chains, unnatural `它们`/pronoun clutter, genuine Japanese syntax calques such as `，是因为……` / `我是……的` / `睁开眼皮`, repetitive `似的/的样子`, nominalized shells, consecutive `……的话/……的时候`, overwrought clichés, and dead stage/dubbing-ese).
   - Fix every true defect in `qa_issues`, and only revise `style_hints` when the sentence genuinely sounds stiff or translationese—preserve vivid, graceful prose rather than flattening it. Re-submit `{pid: fixed_text}` to overwrite that checkpoint cleanly (refreshing `summary` when revising a finished chapter).

### Step 4 — Final Status Verification & Pack Output
1. Call `get_book_status` (or `agent status`) and confirm `remaining_paragraphs == 0`.
2. Call `pack_translated_book` (or `agent pack -w <work_dir> [-o <output_path>]`).
   - Writes translations back while preserving inline `<img>`, `<svg>`, `<br>`, and `<em>` tags.
   - Converts vertical Japanese EPUB CSS/OPF (`writing-mode: vertical-rl`, `page-progression-direction="rtl"`) to clean horizontal Simplified Chinese (`horizontal-tb`, `ltr`, `zh-CN`), repacks with uncompressed `mimetype` first, or exports clean UTF-8 `.txt`.
   - Generates `<work_dir>/qa_report.md`. For an explicitly requested unfinished preview, use `allow_partial: true` (CLI `--allow-partial`). The report lists every untranslated paragraph.
3. Report to the user: final `output_path`, `qa_report_path`, `qa_issue_count`, completion stats, and any official lore findings locked in `glossary.json`.
