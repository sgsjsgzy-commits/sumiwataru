# Quality Guidelines

> Executable contracts, cross-layer invariants, and testing standards for Sumiwataru (`sumiwataru/`).

---

## Scenario: Whole-Book Continuity, Phase 1.5 Consolidation & Cross-Layer Sync

### 1. Scope / Trigger
- Applies whenever modifying `epub_io.py`, `state.py`, `prompts.py`, `pipeline.py`, `postprocess.py`, `agent_workflow.py`, `mcp_server.py`, `translate_epub.py`, `config.yaml`, `SKILL.md`, or `docs/AGENT_WORKFLOW.md`.

### 2. Key Signatures
- `sumiwataru.epub_io.classify_chapter_kind(chapter_or_href, title="", paragraphs=None) -> str`
  - Returns one of `"story" | "toc" | "caution" | "colophon" | "reference" | "frontmatter"`.
- `sumiwataru.epub_io.is_non_story_chapter(chapter_or_href, title="", paragraphs=None) -> bool`
- `WorkState.consolidate_glossary(consolidation=None, *, overwrite_style_profile=True) -> dict[str, Any]`
- `WorkState.update_narrative_skeleton(skeleton, *, overwrite=False) -> dict[str, Any]`
- `WorkState.record_chapter_dynamics(chapter_href, *, address_shifts=None, recurring_quotes=None, new_characters=None, new_terms=None) -> None`
- `WorkState.format_recent_summaries(limit=3, up_to_href=None, relevant_text="", *, include_skeleton_fallback=False) -> str`
- `WorkState.format_glossary_for_prompt(filter_text=None, *, tiered=False, compact_limit=40, chapter_href=None) -> str`
- `sumiwataru.postprocess.audit_book_consistency(chapters, final_maps, glossary=None) -> list[QAIssue]`
- `sumiwataru.agent_workflow.scan_book_entities(work_dir, *, top_k=30) -> dict[str, Any]`

### 3. Contracts
- **Non-story pages**: `caution`/`toc`/`colophon`/`reference`/`frontmatter` pages MUST still be translated into the output EPUB/TXT, but MUST be excluded from Phase 1 extraction, Phase 1.5 story sampling, and `chapter_summaries` rolling windows.
- **Glossary v2 backward compatibility (`glossary.json`)**:
  - Keep `schema_version: 2`. Optional fields (`narrative_skeleton`, character `relationship_stages`) default cleanly when loading legacy workspaces.
  - Entries with `locked=True` or `source in ("user", "official_web")` MUST NEVER have their `zh_name` overwritten by AI extraction, Phase 1.5 consolidation, or post-chapter dynamic updates.
  - Deterministic deduplication MUST NOT merge an ambiguous surname (e.g., `真田`) when multiple distinct canonical characters share that surname (`真田秋也`, `真田美咲`).
- **Anti-spoiler visibility**: `relationship_stages`, `foreshadowing_items`, `recurring_quotes`, and `address_shifts` tagged with `from_href`/`first_href`/`href` MUST only render when that chapter is `<= current_href` in `chapter_order` (including normalized basename matching; fail-closed when `chapter_order` is active and `entry_href` cannot be resolved).
- **Literary quality & positive-first prompt hygiene**:
  - Default translation prompts (`build_fused_translate_prompts`, `build_polish_prompts`) and `agent_workflow.get_next_batch` MUST render positive-only few-shot examples (`max_contrastive=0`, stripping `bad` keys in Agent/MCP output) to avoid negative priming.
  - Default chunking & context budget (`chunk_max_chars=1600`, `context_window_paragraphs=5`, `lookahead_paragraphs=2`, `compact_limit=18`, `temperature_critic=0.28`) MUST preserve scene continuity and healthy target-text signal-to-noise ratio.
  - `postprocess.py` style regexes MUST NOT flag normal literary Chinese expressions (`唯独`, `径直`, `不知为何`, `几分`, `些许`, `不由得`, `悄然`, natural passive phrases); Critic glossary scope in `pipeline.py` uses `confirmed_only=True, include_unlocked_characters=True` so unlocked AI term guesses never force-overwrite natural prose.
- **Prompt mock-routing safety**:
  - Phase 1.5 consolidation prompts (`build_book_consolidation_prompts`) MUST NOT contain `"抽取"`, `"提炼"`, `"终审"`, `'"characters"'`, `'"fixes"'`, or `[Pxxxx]` markers.
  - `build_chapter_summary_prompts` MUST keep `"概括以下章节"` in `user_prompt` and MUST NOT include `"终审"` in `system_prompt`. `parse_chapter_summary_response` MUST accept plain text, tagged lines, and JSON seamlessly.
- **Parallel continuity default**: `pipeline.parallel_chapter_continuity` defaults to `False` (preserving strict sequential chapter summaries when `enable_chapter_summary=True`). Setting it to `True` (or `--parallel-chapters`) enables concurrent chapters carrying `narrative_skeleton`, prior outline fallbacks, and prior-tail bridge context.
- **Cross-layer sync**:
  - `config.yaml` `style.presets` MUST stay byte/value-identical to `STYLE_PRESETS` in `sumiwataru/config.py`.
  - Every MCP tool in `sumiwataru/mcp_server.py:TOOLS_SPEC` MUST be documented in `docs/AGENT_WORKFLOW.md` and all three identical `SKILL.md` files (`skills/`, `.claude/skills/`, `.agents/skills/`).

### 4. Validation & Error Matrix
- Phase 1.5 LLM error (non-cancel) -> emit `"warning"`, degrade to deterministic `consolidate_glossary(None)`, do not abort book translation.
- Missing `style_profile` in Agent workflow -> non-blocking warning in `init_book_workspace`, `scan_book_entities`, `get_workflow_status`, and `get_next_batch`.
- Pre-pack cross-chapter drift (TOC vs heading, honorific split, `『…』` split, unlocked glossary drift) -> appended to `QAIssue` list and written to `qa_report.md` in both `pipeline.py` and `agent_workflow.py`.

### 5. Good / Base / Bad Cases
- **Good**: `p-caution.xhtml`, `p-toc.xhtml`, `p-colophon.xhtml`, and `p-017.xhtml` (`引用文献`) are classified non-story, translated to output, and kept out of `style_profile` & `chapter_summaries`.
- **Base**: Legacy v2 `glossary.json` without `narrative_skeleton` or `relationship_stages` loads cleanly without errors.
- **Bad**: Injecting Chapter 4's relationship twist into Chapter 1's prompt, or silently overwriting `official_web` `zh_name` during consolidation.

### 6. Tests Required
- Run `python -m pytest -q` (must pass 100% including `test_core_modules.py`, `test_book_continuity.py`, `test_agent_mcp.py`, `test_pipeline_perf.py`, `test_docs_packaging.py`, `test_p0_*`, `test_p1_*`, `test_p2_*`).

### 7. Wrong vs Correct
#### Wrong
```python
# Injecting later-chapter notes straight into baseline notes spoils Chapter 1
cur["notes"] = cur["notes"] + "；" + late_chapter_twist
```

#### Correct
```python
# Store chapter-scoped developments with from_href and filter by chapter_order at prompt build time
cur["relationship_stages"].append({"from_href": chapter_href, "note": late_chapter_twist})
```
