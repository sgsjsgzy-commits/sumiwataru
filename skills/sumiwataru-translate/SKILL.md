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
| 1. Init book | `init_book` | `agent init <input_path> [-w <work_dir>] [--preset <id>] [--bilingual] [--no-strip-furigana] [--chunk-max-chars 2200]` |
| 2. Official lore lookup | `lookup_official_lore` | `agent lookup-lore -w <work_dir> [--terms ...] [--terms-json <json>] [--max-workers 6]` |
| 2b. Lock glossary | `update_glossary` | `agent update-glossary -w <work_dir> [--characters-json <json\|path>] [--terms-json <json\|path>] [--no-lock]` |
| 3a. Fetch chunk | `get_next_translation_batch` | `agent next -w <work_dir> [--batch-chunks 1] [--chapter-href <href>]` |
| 3b. Submit chunk | `submit_translation_batch` | `agent submit -w <work_dir> --chapter-href <href> (--translations <json\|-> \| --translations-file <path\|->) [--summary <text> \| --summary-file <path>]` |
| 4a. Check status | `get_book_status` | `agent status -w <work_dir>` |
| 4b. Pack book | `pack_translated_book` | `agent pack -w <work_dir> [-o <output_path>]` |

Available literary style presets (`--preset`): `lucid_grace` (default, 清澄灵气流), `crisp_modern` (清爽现代流), `literary_cinematic` (文学电影感), `snappy_banter` (轻快吐槽流).

---

## Mandatory 4-Step Execution Workflow

### Step 1 — Initialize the Book Workspace
1. Run `init_book` (or `python translate_epub.py agent init <input_path> -w work/<book_name>`).
2. Inspect the returned `work_dir`, `book_meta`, `chapters`, `total_chunks`, `total_jp_chars`, and `opening_preview`.
3. If `chapters` already have progress on resume, verify via `get_book_status` / `agent status` before overwriting anything.

### Step 2 — Extract Glossary & Verify Official Lore FIRST
**Never invent character names, book titles, or established fantasy terms before checking official sources.**

1. Inspect the extracted chapter JSON files under `<work_dir>/chapters/` (or sample early/key chapters) to identify:
   - **Characters**: Japanese name, probable gender, first-person pronoun (`俺` / `僕` / `私` / `あたし`), speech style/tone, and honorific/relationship notes.
   - **Uncertain terms**: skills, magic, items, titles, organizations, places, katakana coinages, and the book title itself.
2. Seed uncertain entries or pass candidate lists into `lookup_official_lore` (or `agent lookup-lore -w <work_dir>`). This concurrently queries **Bangumi**, **Wikipedia (`ja -> zh` langlinks & `zhwiki`)**, **Moegirlpedia**, and **Bing/DuckDuckGo** and caches results in `lore_cache.json`.
3. If any key work title or character returns `not_found` and you have your own web-search tool, run a quick web search (`"<book_title>" "<jp_term>" 中文 译名`) to verify whether a licensed publisher or anime/wiki translation already exists.
4. Only fall back to creative Chinese naming when no official or widely accepted translation exists.
5. Persist and lock confirmed names via `update_glossary` (`lock: true`) with `characters` and `terms` objects (including `zh_name`, `gender`, `first_person`, `speech_style`, `category`, `notes`, `source`, `evidence_url`).

### Step 3 — Translate Batches with 清澄灵气流 Principles & Self-Audit QA
Loop until `get_next_translation_batch` returns `done: true` (`has_more: false`):

1. **Fetch batch**: Call `get_next_translation_batch` (`batch_chunks: 1` or `2` depending on context size). Notice the payload already provides:
   - `paragraphs`: list of `{pid, text, tag_name, has_inline_markup}`
   - `glossary_text`: filtered locked character voice sheets and terms
   - `recent_summaries` includes the three most recent available summaries and up to two earlier matches for returning characters or terms. Use the viewpoint character's knowledge at the time of the scene.
   - `context_before_jp` / `context_before_zh` pair the preceding paragraphs in reading order, including the previous chapter's ending. Use them to resolve a speaker change, a change of address, or a recurring phrase.
   - `style`: active preset principles and few-shot examples
   - `expected_output_schema.required_pids` and `is_last_chunk_of_chapter`
2. **Translate with quality and fidelity** (default **清澄灵气流 `lucid_grace`**):
   - **落笔见人见境**：先在心里把画面、光影与微动作演活，再挑出最轻、最准、最有余韵的中文动词。
   - **顺着汉语呼吸**：化开日语长定语，让短句与流水句自然衔接；主语融进动作与视线流转里，换人时再轻轻点出。
   - **听声辨人**：让每句对白带着角色自己的年龄、体温与分寸，清脆鲜活，一听便知是谁开口。
   - **形活而神定**：文笔比原稿更透亮灵动，但所有情绪浓度、细节与伏笔都稳稳扎在原文里。
3. **Strict formatting rules**:
   - Return a 1:1 mapping for **every** `pid` in `required_pids`. Never omit, merge, split, or rename any `pid`.
   - Enforce every locked `glossary_text` translation consistently.
   - Use Simplified Chinese curved quotes `“”` for dialogue, `‘’` for nested quotes inside dialogue, and `《》` for work titles outside dialogue. Do not leave Japanese `「」` or `『』` brackets.
   - When `is_last_chunk_of_chapter` is `true`, pass a concise Chinese `summary` recording key events, changes of address, unresolved promises, and who holds a recurring object. Refresh the summary when revising a finished chapter.
4. **Submit & self-audit QA**:
   - Call `submit_translation_batch` (or `agent submit` with `--translations-file`).
   - Inspect `qa_issue_count` and `qa_issues`. Review possible glossary deviations, dialogue punctuation, changed durations, residual kana, untranslated lines, and abnormal length ratios against the Japanese.
   - If any flagged `pid` is an actual defect (e.g., untranslated kana, missing quote, wrong glossary term), immediately re-submit the corrected `{pid: fixed_text}` to overwrite that checkpoint cleanly.

### Step 4 — Final Status Verification & Pack Output
1. Call `get_book_status` (or `agent status`) and confirm `remaining_paragraphs == 0`.
2. Call `pack_translated_book` (or `agent pack -w <work_dir> [-o <output_path>]`).
   - Writes translations back while preserving inline `<img>`, `<svg>`, `<br>`, and `<em>` tags.
   - Converts vertical Japanese EPUB CSS/OPF (`writing-mode: vertical-rl`, `page-progression-direction="rtl"`) to clean horizontal Simplified Chinese (`horizontal-tb`, `ltr`, `zh-CN`), repacks with uncompressed `mimetype` first, or exports clean UTF-8 `.txt`.
   - Generates `<work_dir>/qa_report.md`. For an explicitly requested unfinished preview, use `allow_partial: true` (CLI `--allow-partial`). The report lists every untranslated paragraph.
3. Report to the user: final `output_path`, `qa_report_path`, `qa_issue_count`, completion stats, and any official lore findings locked in `glossary.json`.
