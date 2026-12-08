"""Zero-API-key subscribed AI agent workflow engine for Sumiwataru (澄渡).

Allows Antigravity, Claude Code, Codex, Cursor, OpenClaw, or CLI users to:
1. Unpack an EPUB or split a TXT book into chapters & chunks (`init_book_workspace`)
2. Look up official Chinese character/item/title translations online (`lookup_official_lore`)
3. Curate/lock glossary entries (`update_glossary_entries`)
4. Pull pending translation batches with pre-assembled glossary, rolling context,
   and literary preset prompts (`get_next_batch`)
5. Submit translated batches with deterministic punctuation cleanup, QA checks,
   and atomic checkpoints (`submit_translation_batch`)
6. Inspect progress (`get_workflow_status`) and pack final EPUB/TXT + QA report
   (`pack_translated_book`)
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import tempfile
from typing import Any

from sumiwataru.config import STYLE_PRESETS, load_config
from sumiwataru.epub_io import (
    BookMetadata,
    ChapterDoc,
    ParagraphItem,
    apply_translations_to_chapter,
    chunk_paragraphs,
    convert_epub_to_horizontal,
    export_txt_book,
    get_book_metadata,
    get_spine_html_paths,
    parse_chapter,
    parse_txt_book,
    repack_epub,
    unpack_epub,
)
from sumiwataru.lore_search import KANA_RE, LoreResult, LoreSearcher
from sumiwataru.postprocess import (
    QAIssue,
    check_paragraph_qa,
    clean_punctuation,
    collect_style_hints,
    glossary_pairs,
    write_qa_report,
)
from sumiwataru.prompts import build_fused_translate_prompts, paragraph_context, resolve_style_preset
from sumiwataru.state import WorkState, _atomic_write_json

MANIFEST_FILENAME = "manifest.json"




def _load_manifest(work_dir: Path | str) -> tuple[Path, dict[str, Any]]:
    wp = Path(work_dir).resolve()
    manifest_path = wp / MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"Workspace not initialized (missing {manifest_path}). Run init_book_workspace first."
        )
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "chapters" not in data:
        raise ValueError(f"Invalid manifest.json at {manifest_path}")
    return wp, data


def _load_chapter_paragraphs(work_dir: Path, chapter_entry: dict[str, Any]) -> list[ParagraphItem]:
    payload_rel = chapter_entry.get("payload_file", "")
    payload_path = work_dir / payload_rel
    if not payload_path.is_file():
        raise FileNotFoundError(f"Missing chapter payload file: {payload_path}")
    raw_items = json.loads(payload_path.read_text(encoding="utf-8"))
    return [
        ParagraphItem(
            pid=str(item["pid"]),
            text=str(item["text"]),
            tag_name=str(item.get("tag_name", "p")),
            has_inline_markup=bool(item.get("has_inline_markup", False)),
        )
        for item in raw_items
    ]


def _safe_payload_filename(index: int, href: str) -> str:
    safe_href = href.replace("/", "__").replace("\\", "__").replace(":", "_")
    return f"chapters/{index:04d}_{safe_href}.json"




def init_book_workspace(
    input_path: str | Path,
    work_dir: str | Path | None = None,
    preset: str = "lucid_grace",
    strip_furigana: bool = True,
    bilingual: bool = False,
    chunk_max_chars: int = 1600,
    chunk_max_paragraphs: int = 0,
) -> dict[str, Any]:
    """Unpack EPUB or split TXT book, extract metadata, chunk chapters, and build manifest.json."""
    src_path = Path(input_path).resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Input file not found: {src_path}")

    suffix = src_path.suffix.lower()
    if suffix not in (".epub", ".txt"):
        raise ValueError(f"Unsupported file type '{suffix}'. Only .epub and .txt are supported.")

    work_p = Path(work_dir).resolve() if work_dir else (src_path.parent / "work" / src_path.stem)
    work_p.mkdir(parents=True, exist_ok=True)
    state = WorkState(work_p)
    state.bind_source(src_path, strip_furigana)
    (work_p / "chapters").mkdir(parents=True, exist_ok=True)

    cfg = load_config()
    epub_cfg = cfg.get("epub") or {}
    pipe_cfg = cfg.get("pipeline") or {}
    force_horizontal = bool(epub_cfg.get("force_horizontal", True))
    target_lang = str(epub_cfg.get("target_lang", "zh-CN"))
    ctx_window = int(pipe_cfg.get("context_window_paragraphs", 8))
    chosen_preset = preset if preset in STYLE_PRESETS else "lucid_grace"

    chapters: list[ChapterDoc] = []
    extract_dir_str = ""
    opf_path_str = ""

    if suffix == ".epub":
        source_type = "epub"
        extract_dir = work_p / "epub_unpacked"
        unpack_epub(src_path, extract_dir)
        opf_path, spine_items = get_spine_html_paths(extract_dir)
        meta = get_book_metadata(opf_path, extract_dir)
        extract_dir_str = str(extract_dir)
        opf_path_str = str(opf_path)

        for idx, (href, abs_path) in enumerate(spine_items, 1):
            ch = parse_chapter(idx, href, abs_path, strip_furigana=strip_furigana)
            if ch.paragraphs:
                chapters.append(ch)
    else:
        source_type = "txt"
        meta = BookMetadata(title=src_path.stem, author="", language="ja", cover_path=None)
        parsed = parse_txt_book(src_path, work_dir=work_p)
        chapters = [ch for ch in parsed if ch.paragraphs]

    manifest_chapters: list[dict[str, Any]] = []
    total_paragraphs = 0
    total_chars = 0
    total_chunks = 0
    opening_snippets: list[str] = []
    opening_len = 0

    for ch in chapters:
        payload_rel = _safe_payload_filename(ch.index, ch.href)
        payload_abs = work_p / payload_rel
        para_dicts = [
            {
                "pid": p.pid,
                "text": p.text,
                "tag_name": p.tag_name,
                "has_inline_markup": p.has_inline_markup,
            }
            for p in ch.paragraphs
        ]
        _atomic_write_json(payload_abs, para_dicts)

        chunks = chunk_paragraphs(
            ch.paragraphs,
            max_chars=int(chunk_max_chars),
            max_paragraphs=(int(chunk_max_paragraphs) or None),
        )
        chunk_entries = [
            {
                "chunk_index": c_idx,
                "pids": [p.pid for p in chunk],
                "char_count": sum(len(p.text) for p in chunk),
            }
            for c_idx, chunk in enumerate(chunks)
        ]

        ch_chars = sum(len(p.text) for p in ch.paragraphs)
        total_paragraphs += len(ch.paragraphs)
        total_chars += ch_chars
        total_chunks += len(chunk_entries)

        if opening_len < 1600:
            for p in ch.paragraphs:
                if opening_len >= 1600:
                    break
                opening_snippets.append(p.text)
                opening_len += len(p.text) + 1

        manifest_chapters.append(
            {
                "index": ch.index,
                "href": ch.href,
                "title": ch.title,
                "file_path": str(ch.file_path),
                "payload_file": payload_rel,
                "total_paragraphs": len(ch.paragraphs),
                "total_chars": ch_chars,
                "chunks": chunk_entries,
            }
        )

    book_meta_dict = {
        "title": meta.title,
        "author": meta.author,
        "language": meta.language,
        "cover_path": str(meta.cover_path) if meta.cover_path else None,
    }

    manifest = {
        "version": 1,
        "source_path": str(src_path),
        "source_type": source_type,
        "work_dir": str(work_p),
        "extract_dir": extract_dir_str,
        "opf_path": opf_path_str,
        "book_meta": book_meta_dict,
        "settings": {
            "preset": chosen_preset,
            "strip_furigana": bool(strip_furigana),
            "force_horizontal": force_horizontal,
            "target_lang": target_lang,
            "bilingual": bool(bilingual),
            "chunk_max_chars": int(chunk_max_chars),
            "chunk_max_paragraphs": int(chunk_max_paragraphs),
            "context_window_paragraphs": ctx_window,
        },
        "chapters": manifest_chapters,
    }
    _atomic_write_json(work_p / MANIFEST_FILENAME, manifest)

    state.set_book_meta(title=meta.title, author=meta.author, language=meta.language)
    state.set_chapter_order([c["href"] for c in manifest_chapters])

    return {
        "status": "ok",
        "work_dir": str(work_p),
        "manifest_path": str(work_p / MANIFEST_FILENAME),
        "glossary_path": str(state.glossary_path),
        "source_path": str(src_path),
        "source_type": source_type,
        "book_meta": book_meta_dict,
        "preset": chosen_preset,
        "total_chapters": len(manifest_chapters),
        "total_chunks": total_chunks,
        "total_paragraphs": total_paragraphs,
        "total_jp_chars": total_chars,
        "chapters": [
            {
                "index": c["index"],
                "href": c["href"],
                "title": c["title"],
                "paragraphs": c["total_paragraphs"],
                "chunks": len(c["chunks"]),
                "chars": c["total_chars"],
            }
            for c in manifest_chapters
        ],
        "opening_preview": "\n".join(opening_snippets)[:1600],
    }


def lookup_official_lore(
    work_dir: str | Path,
    terms: list[str | dict[str, Any]] | None = None,
    max_workers: int = 6,
) -> dict[str, Any]:
    """Run online official Chinese translation lookup and merge confirmed entries into glossary.json."""
    work_p, manifest = _load_manifest(work_dir)
    state = WorkState(work_p)
    cfg = load_config()
    searcher = LoreSearcher(search_cfg=cfg.get("search"), state=state)

    book_meta = state.glossary.get("book_meta") or manifest.get("book_meta") or {}
    book_title = str(book_meta.get("title") or "")
    book_title_zh = str(book_meta.get("zh_title") or "")

    results: dict[str, LoreResult] = {}
    try:
        # Look up official Chinese title for the book itself if needed
        if terms is None and book_title and not book_title_zh and KANA_RE.search(book_title):
            title_res = searcher.search_term(book_title, category="book", book_title=book_title)
            results[book_title] = title_res
            if title_res.status in ("official_found", "cached") and title_res.zh_name:
                book_title_zh = title_res.zh_name
                state.set_book_meta(zh_title=book_title_zh)

        if terms is not None:
            parsed_terms: list[tuple[str, str, str]] = []
            for item in terms:
                if isinstance(item, str) and item.strip():
                    jp = item.strip()
                    default_cat = "character" if jp in (state.glossary.get("characters") or {}) else "term"
                    parsed_terms.append((jp, default_cat, ""))
                elif isinstance(item, dict) and str(item.get("jp_term", "")).strip():
                    jp = str(item["jp_term"]).strip()
                    default_cat = "character" if jp in (state.glossary.get("characters") or {}) else "term"
                    cat = str(item.get("category") or default_cat)
                    hint = str(item.get("search_hint") or "")
                    parsed_terms.append((jp, cat, hint))

            if parsed_terms:
                workers = max(1, min(int(max_workers), len(parsed_terms)))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    fut_map = {
                        pool.submit(
                            searcher.search_term,
                            jp,
                            category=cat,
                            book_title=book_title,
                            search_hint=hint,
                        ): (jp, cat)
                        for jp, cat, hint in parsed_terms
                    }
                    for fut in as_completed(fut_map):
                        jp, cat = fut_map[fut]
                        try:
                            res = fut.result()
                        except Exception as exc:
                            res = LoreResult(jp_term=jp, zh_name="", status="error", snippet=str(exc)[:200])
                        results[jp] = res
                        if res.status in ("official_found", "cached") and res.zh_name:
                            searcher._apply_result_to_state(state, jp, cat, res)
        else:
            batch_res = searcher.batch_lookup_glossary(
                state,
                book_title=book_title,
                max_workers=max_workers,
            )
            results.update(batch_res)
    finally:
        searcher.close()

    status_counts = {"official_found": 0, "cached": 0, "not_found": 0, "error": 0}
    formatted_results: dict[str, Any] = {}
    for jp, r in results.items():
        status_counts[r.status] = status_counts.get(r.status, 0) + 1
        formatted_results[jp] = {
            "zh_name": r.zh_name,
            "status": r.status,
            "source": r.source,
            "evidence_url": r.evidence_url,
            "snippet": r.snippet,
            "candidates": [asdict(c) for c in r.candidates[:3]],
        }

    return {
        "status": "ok",
        "work_dir": str(work_p),
        "book_title": book_title,
        "book_title_zh": book_title_zh,
        "queried_count": len(results),
        "official_found_count": status_counts["official_found"],
        "cached_count": status_counts["cached"],
        "not_found_count": status_counts["not_found"],
        "error_count": status_counts["error"],
        "results": formatted_results,
        "glossary_path": str(state.glossary_path),
    }


def update_glossary_entries(
    work_dir: str | Path,
    characters: dict[str, Any] | None = None,
    terms: dict[str, Any] | None = None,
    lock: bool = True,
    style_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Insert or update character sheets, terms, and optional book style_profile in glossary.json."""
    work_p, _ = _load_manifest(work_dir)
    state = WorkState(work_p)

    updated_chars = 0
    updated_terms = 0
    updated_profile = False

    if isinstance(style_profile, dict) and style_profile:
        state.update_style_profile(style_profile, overwrite=True)
        updated_profile = True

    if isinstance(characters, dict):
        for jp_name, val in characters.items():
            jp = str(jp_name).strip()
            if not jp:
                continue
            payload: dict[str, Any] = (
                {"zh_name": val} if isinstance(val, str) else (dict(val) if isinstance(val, dict) else {})
            )
            if "locked" not in payload:
                payload["locked"] = bool(lock)
            if not payload.get("source"):
                payload["source"] = "user" if payload["locked"] else "ai"
            if not payload.get("confidence"):
                payload["confidence"] = "high"
            state.upsert_character(jp, payload, force=True)
            updated_chars += 1

    if isinstance(terms, dict):
        for jp_term, val in terms.items():
            jp = str(jp_term).strip()
            if not jp:
                continue
            payload = (
                {"zh_name": val} if isinstance(val, str) else (dict(val) if isinstance(val, dict) else {})
            )
            if "locked" not in payload:
                payload["locked"] = bool(lock)
            if not payload.get("source"):
                payload["source"] = "user" if payload["locked"] else "ai"
            if not payload.get("confidence"):
                payload["confidence"] = "high"
            state.upsert_term(jp, payload, force=True)
            updated_terms += 1

    return {
        "status": "ok",
        "work_dir": str(work_p),
        "updated_characters": updated_chars,
        "updated_terms": updated_terms,
        "updated_style_profile": updated_profile,
        "total_characters": len(state.glossary.get("characters") or {}),
        "total_terms": len(state.glossary.get("terms") or {}),
        "style_profile": state.glossary.get("style_profile") or {},
        "glossary_path": str(state.glossary_path),
    }


def _count_pending(manifest: dict[str, Any], state: WorkState) -> tuple[int, int, int, int]:
    """Return (done_chunks, total_chunks, done_paras, total_paras)."""
    done_chunks = 0
    total_chunks = 0
    done_paras = 0
    total_paras = 0
    for ch in manifest.get("chapters") or []:
        cache = state.load_chapter_cache(ch["href"])
        total_paras += int(ch.get("total_paragraphs", 0))
        chunks = ch.get("chunks") or []
        total_chunks += len(chunks)
        for chunk in chunks:
            pids = chunk.get("pids") or []
            chunk_done = sum(1 for pid in pids if (cache.get(pid) or {}).get("final"))
            done_paras += chunk_done
            if pids and chunk_done == len(pids):
                done_chunks += 1
    return done_chunks, total_chunks, done_paras, total_paras


def get_next_batch(
    work_dir: str | Path,
    batch_chunks: int = 1,
    chapter_href: str | None = None,
) -> dict[str, Any]:
    """Fetch next pending chunk(s) with glossary, summaries, rolling context, and style guide."""
    work_p, manifest = _load_manifest(work_dir)
    state = WorkState(work_p)
    chapters = manifest.get("chapters") or []
    state.set_chapter_order([c["href"] for c in chapters])

    if chapter_href is not None:
        selected_chapters = [c for c in chapters if c["href"] == chapter_href]
        if not selected_chapters:
            valid = [c["href"] for c in chapters]
            raise ValueError(f"Unknown chapter_href '{chapter_href}'. Valid chapters: {valid}")
    else:
        selected_chapters = chapters

    target_chapter: dict[str, Any] | None = None
    target_cache: dict[str, dict[str, Any]] = {}
    selected_chunks: list[dict[str, Any]] = []
    remaining_pending_in_chapter_after = 0

    limit_chunks = max(1, int(batch_chunks))

    for ch in selected_chapters:
        cache = state.load_chapter_cache(ch["href"])
        pending_in_ch = [
            chunk
            for chunk in (ch.get("chunks") or [])
            if any(not (cache.get(pid) or {}).get("final") for pid in (chunk.get("pids") or []))
        ]
        if pending_in_ch:
            target_chapter = ch
            target_cache = cache
            selected_chunks = pending_in_ch[:limit_chunks]
            remaining_pending_in_chapter_after = max(0, len(pending_in_ch) - len(selected_chunks))
            break

    done_chunks, total_chunks, done_paras, total_paras = _count_pending(manifest, state)
    remaining_chunks = total_chunks - done_chunks
    remaining_paras = total_paras - done_paras

    if target_chapter is None:
        return {
            "status": "completed",
            "done": True,
            "has_more": False,
            "work_dir": str(work_p),
            "completed_chunks": done_chunks,
            "total_chunks": total_chunks,
            "completed_paragraphs": done_paras,
            "total_paragraphs": total_paras,
            "remaining_chunks": remaining_chunks,
            "remaining_paragraphs": remaining_paras,
            "message": "本章已完成，可继续领取其他章节。" if remaining_paras else "全书翻译完成，可导出成书。",
        }

    all_paras = _load_chapter_paragraphs(work_p, target_chapter)
    para_by_pid = {p.pid: p for p in all_paras}
    pid_to_pos = {p.pid: idx for idx, p in enumerate(all_paras)}

    batch_pids: list[str] = []
    for chunk in selected_chunks:
        batch_pids.extend(chunk.get("pids") or [])

    pending_pids = [pid for pid in batch_pids if not (target_cache.get(pid) or {}).get("final")]
    first_pos = pid_to_pos[pending_pids[0]]
    batch_paras = []
    for offset, pid in enumerate(pending_pids):
        if pid_to_pos[pid] != first_pos + offset:
            break
        batch_paras.append(para_by_pid[pid])
    included = {p.pid for p in batch_paras}

    settings = manifest.get("settings") or {}
    ctx_size = int(settings.get("context_window_paragraphs", 8))
    previous = []
    chapter_pos = chapters.index(target_chapter)
    if chapter_pos and first_pos < ctx_size:
        prior = chapters[chapter_pos - 1]
        prior_cache = state.load_chapter_cache(prior["href"])
        previous = [(p.text, (prior_cache.get(p.pid) or {}).get("final") or "（此段暂无定稿）")
                    for p in _load_chapter_paragraphs(work_p, prior)[-ctx_size:]]
    context_before_jp, context_before_zh = paragraph_context(all_paras, target_cache, first_pos, ctx_size, previous)

    cfg = load_config()
    style_cfg = dict(cfg.get("style") or {})
    preset_id = str(settings.get("preset") or style_cfg.get("active_preset") or "lucid_grace")
    style_cfg["active_preset"] = preset_id

    preset_name, voice_guide, few_shot_examples = resolve_style_preset(style_cfg)
    batch_jp_blob = "\n".join([*context_before_jp, *(p.text for p in batch_paras)])
    total_glossary_entries = len(state.glossary.get("characters") or {}) + len(state.glossary.get("terms") or {})
    glossary_text = state.format_glossary_for_prompt(
        filter_text=None if total_glossary_entries <= 80 else batch_jp_blob
    )
    recent_summaries = state.format_recent_summaries(up_to_href=target_chapter["href"], relevant_text=batch_jp_blob)

    sys_prompt, user_prompt = build_fused_translate_prompts(
        paragraphs=batch_paras,
        glossary_text=glossary_text,
        recent_summaries=recent_summaries,
        context_before_jp=context_before_jp,
        context_before_zh=context_before_zh,
        style_cfg=style_cfg,
    )

    is_last_chunk = remaining_pending_in_chapter_after == 0 and len(batch_paras) == len(pending_pids)
    return {
        "status": "pending",
        "done": False,
        "has_more": True,
        "work_dir": str(work_p),
        "chapter_index": target_chapter["index"],
        "chapter_href": target_chapter["href"],
        "chapter_title": target_chapter["title"],
        "chunk_indices": [c["chunk_index"] for c in selected_chunks if included.intersection(c["pids"])],
        "is_last_chunk_of_chapter": is_last_chunk,
        "paragraphs": [
            {
                "pid": p.pid,
                "text": p.text,
                "tag_name": p.tag_name,
                "has_inline_markup": p.has_inline_markup,
            }
            for p in batch_paras
        ],
        "glossary_text": glossary_text,
        "recent_summaries": recent_summaries,
        "context_before_jp": context_before_jp,
        "context_before_zh": context_before_zh,
        "style": {
            "preset_id": preset_id,
            "preset_name": preset_name,
            "principles": voice_guide,
            "few_shot_examples": few_shot_examples,
        },
        "expected_output_schema": {
            "type": "object",
            "description": "Mapping of paragraph ID -> Simplified Chinese translation string.",
            "required_pids": [p.pid for p in batch_paras],
            "summary_recommended": is_last_chunk,
        },
        "system_prompt": sys_prompt,
        "user_prompt": user_prompt,
        "progress": {
            "completed_chunks": done_chunks,
            "total_chunks": total_chunks,
            "remaining_chunks": remaining_chunks,
            "completed_paragraphs": done_paras,
            "total_paragraphs": total_paras,
            "remaining_paragraphs": remaining_paras,
        },
    }


def submit_translation_batch(
    work_dir: str | Path,
    chapter_href: str,
    translations: dict[str, str],
    summary: str | None = None,
) -> dict[str, Any]:
    """Validate PIDs, clean punctuation, run QA checks, and save atomic checkpoint."""
    if not isinstance(translations, dict) or not translations:
        raise ValueError("translations must be a non-empty dict of {pid: chinese_text}.")

    work_p, manifest = _load_manifest(work_dir)
    chapters = manifest.get("chapters") or []
    ch_entry = next((c for c in chapters if c["href"] == chapter_href), None)
    if ch_entry is None:
        valid = [c["href"] for c in chapters]
        raise ValueError(f"Unknown chapter_href '{chapter_href}'. Valid chapters: {valid}")

    all_paras = _load_chapter_paragraphs(work_p, ch_entry)
    orig_by_pid = {p.pid: p.text for p in all_paras}

    cfg = load_config()
    punct_cfg = cfg.get("punctuation") or {}
    state = WorkState(work_p)
    state.set_chapter_order([c["href"] for c in chapters])
    names = glossary_pairs(state, confirmed_only=True)
    updates = {}
    accepted_pids: list[str] = []
    unknown_pids: list[str] = []
    cleaned_map: dict[str, str] = {}
    qa_issues: list[QAIssue] = []
    style_hints: list[dict[str, Any]] = []

    for raw_pid, raw_text in translations.items():
        pid = str(raw_pid).strip()
        if pid not in orig_by_pid:
            unknown_pids.append(pid)
            continue
        cleaned = clean_punctuation(raw_text, punct_cfg) if isinstance(raw_text, str) else ""
        if not cleaned:
            raise ValueError(f"{chapter_href} / {pid} 需要非空译文字符串。")
        issues = check_paragraph_qa(chapter_href, pid, cleaned, source_jp=orig_by_pid[pid], confirmed_names=names)
        qa_issues.extend(issues)
        hints = collect_style_hints(cleaned, orig_by_pid[pid])
        if hints:
            preview = cleaned[:80] + ("…" if len(cleaned) > 80 else "")
            style_hints.append({"pid": pid, "hints": hints, "text_preview": preview})

        updates[pid] = {"jp": orig_by_pid[pid], "draft": cleaned, "polished": cleaned,
                        "final": cleaned, "source": "agent"}
        accepted_pids.append(pid)
        cleaned_map[pid] = cleaned

    if not accepted_pids:
        raise ValueError(
            f"None of the submitted PIDs matched chapter '{chapter_href}'. Unknown PIDs: {unknown_pids}"
        )

    cache = state.update_chapter_cache(chapter_href, updates)

    ch_done_paras = sum(1 for p in all_paras if (cache.get(p.pid) or {}).get("final"))
    if ch_done_paras == len(all_paras) and summary and str(summary).strip():
        state.record_chapter_summary(chapter_href, str(summary).strip())

    done_chunks, total_chunks, done_paras, total_paras = _count_pending(manifest, state)
    pct = round(100.0 * done_paras / max(total_paras, 1), 2)

    return {
        "status": "ok",
        "work_dir": str(work_p),
        "chapter_href": chapter_href,
        "accepted_count": len(accepted_pids),
        "accepted_pids": accepted_pids,
        "unknown_pids": unknown_pids,
        "cleaned_translations": cleaned_map,
        "qa_issues": [asdict(iss) for iss in qa_issues],
        "qa_issue_count": len(qa_issues),
        "style_hints": style_hints,
        "style_hint_count": len(style_hints),
        "chapter_completed_paragraphs": ch_done_paras,
        "chapter_total_paragraphs": len(all_paras),
        "remaining_chunks": total_chunks - done_chunks,
        "remaining_paragraphs": total_paras - done_paras,
        "book_progress_pct": pct,
    }


def get_workflow_status(work_dir: str | Path) -> dict[str, Any]:
    """Return full workspace progress, glossary stats, and QA issue counts."""
    work_p, manifest = _load_manifest(work_dir)
    state = WorkState(work_p)
    chapters = manifest.get("chapters") or []

    chapter_statuses: list[dict[str, Any]] = []
    total_qa_issues = 0
    names = glossary_pairs(state, confirmed_only=True)
    done_chunks = 0
    total_chunks = 0
    done_paras = 0
    total_paras = 0

    for ch in chapters:
        href = ch["href"]
        all_paras = _load_chapter_paragraphs(work_p, ch)
        cache = state.load_chapter_cache(href)

        ch_done_paras = 0
        ch_issues = 0
        for p in all_paras:
            zh = str((cache.get(p.pid) or {}).get("final") or "")
            if zh:
                ch_done_paras += 1
                ch_issues += len(check_paragraph_qa(href, p.pid, zh, source_jp=p.text, confirmed_names=names))

        chunks = ch.get("chunks") or []
        ch_done_chunks = sum(
            1
            for c in chunks
            if (c.get("pids") or [])
            and all((cache.get(pid) or {}).get("final") for pid in c["pids"])
        )

        done_chunks += ch_done_chunks
        total_chunks += len(chunks)
        done_paras += ch_done_paras
        total_paras += len(all_paras)
        total_qa_issues += ch_issues

        chapter_statuses.append(
            {
                "index": ch["index"],
                "href": href,
                "title": ch["title"],
                "done_paragraphs": ch_done_paras,
                "total_paragraphs": len(all_paras),
                "done_chunks": ch_done_chunks,
                "total_chunks": len(chunks),
                "qa_issue_count": ch_issues,
            }
        )

    chars = state.glossary.get("characters") or {}
    terms = state.glossary.get("terms") or {}
    official_count = sum(
        1 for entry in (*chars.values(), *terms.values()) if isinstance(entry, dict) and entry.get("source") == "official_web"
    )
    locked_count = sum(
        1 for entry in (*chars.values(), *terms.values()) if isinstance(entry, dict) and entry.get("locked")
    )
    uncertain_count = len(state.get_uncertain_entries())
    pct = round(100.0 * done_paras / max(total_paras, 1), 2)

    return {
        "status": "ok",
        "work_dir": str(work_p),
        "source_path": manifest.get("source_path", ""),
        "source_type": manifest.get("source_type", ""),
        "book_meta": state.glossary.get("book_meta") or manifest.get("book_meta") or {},
        "settings": manifest.get("settings") or {},
        "completed_chunks": done_chunks,
        "total_chunks": total_chunks,
        "remaining_chunks": total_chunks - done_chunks,
        "completed_paragraphs": done_paras,
        "total_paragraphs": total_paras,
        "remaining_paragraphs": total_paras - done_paras,
        "progress_pct": pct,
        "qa_issue_count": total_qa_issues,
        "glossary": {
            "characters_count": len(chars),
            "terms_count": len(terms),
            "official_web_count": official_count,
            "locked_count": locked_count,
            "uncertain_count": uncertain_count,
        },
        "chapters": chapter_statuses,
    }


def pack_translated_book(
    work_dir: str | Path,
    output_path: str | Path | None = None,
    *, allow_partial: bool = False,
) -> dict[str, Any]:
    """Write checkpointed translations back into EPUB/TXT, generate qa_report.md, and repack."""
    work_p, manifest = _load_manifest(work_dir)
    state = WorkState(work_p)
    cfg = load_config()
    settings = manifest.get("settings") or {}
    epub_cfg = cfg.get("epub") or {}

    source_path = Path(manifest["source_path"])
    source_type = manifest.get("source_type", "epub")
    strip_furigana = bool(settings.get("strip_furigana", epub_cfg.get("strip_furigana", True)))
    force_horizontal = bool(settings.get("force_horizontal", epub_cfg.get("force_horizontal", True)))
    bilingual = bool(settings.get("bilingual", epub_cfg.get("bilingual", False)))
    target_lang = str(settings.get("target_lang", epub_cfg.get("target_lang", "zh-CN")))

    if output_path is not None:
        out_p = Path(output_path).resolve()
    else:
        ext = ".txt" if source_type == "txt" else ".epub"
        out_p = source_path.parent / f"{source_path.stem}_zh{ext}"
    out_p.parent.mkdir(parents=True, exist_ok=True)

    all_issues: list[QAIssue] = []
    final_maps: dict[str, dict[str, str]] = {}
    total_paras = 0
    done_paras = 0
    names = glossary_pairs(state, confirmed_only=True)

    for ch in manifest.get("chapters") or []:
        href = ch["href"]
        paras = _load_chapter_paragraphs(work_p, ch)
        cache = state.load_chapter_cache(href)
        fmap: dict[str, str] = {}
        total_paras += len(paras)
        for p in paras:
            zh = str((cache.get(p.pid) or {}).get("final") or "").strip()
            if zh:
                fmap[p.pid] = zh
                done_paras += 1
                all_issues.extend(check_paragraph_qa(href, p.pid, zh, source_jp=p.text, confirmed_names=names))
            elif allow_partial:
                all_issues.extend(check_paragraph_qa(href, p.pid, "", source_jp=p.text))
        final_maps[href] = fmap

    if done_paras < total_paras and not allow_partial:
        raise ValueError(f"仍有 {total_paras - done_paras} 段待译。继续翻译，或使用 --allow-partial 导出预览。")
    if out_p == source_path.resolve():
        raise ValueError("输出路径与原书相同，请选择另一文件名。")
    if source_type == "epub":
        extract_dir = Path(manifest["extract_dir"])
        if not extract_dir.is_dir():
            raise FileNotFoundError(f"Unpacked EPUB directory not found: {extract_dir}")

        # Stage a fresh copy so repeated pack calls stay idempotent
        with tempfile.TemporaryDirectory(prefix="pack-", dir=work_p) as folder:
            staging_dir = Path(folder)
            shutil.copytree(extract_dir, staging_dir, dirs_exist_ok=True)

            opf_path, spine_items = get_spine_html_paths(staging_dir)
            for idx, (href, abs_path) in enumerate(spine_items, 1):
                fmap = final_maps.get(href)
                if not fmap:
                    continue
                ch_doc = parse_chapter(idx, href, abs_path, strip_furigana=strip_furigana)
                if ch_doc.paragraphs:
                    apply_translations_to_chapter(
                        ch_doc,
                        fmap,
                        bilingual=bilingual,
                        target_lang=target_lang,
                    )

            if force_horizontal:
                convert_epub_to_horizontal(staging_dir, opf_path, target_lang=target_lang)

            repack_epub(staging_dir, out_p)
    else:
        chapter_docs: list[ChapterDoc] = []
        for ch in manifest.get("chapters") or []:
            paras = _load_chapter_paragraphs(work_p, ch)
            chapter_docs.append(
                ChapterDoc(
                    index=int(ch["index"]),
                    href=str(ch["href"]),
                    title=str(ch["title"]),
                    file_path=Path(ch["file_path"]),
                    soup=None,
                    elements=[],
                    paragraphs=paras,
                )
            )
        export_txt_book(chapter_docs, final_maps, out_p, bilingual=bilingual)

    qa_report_path = write_qa_report(work_p, all_issues)
    pct = round(100.0 * done_paras / max(total_paras, 1), 2)

    return {
        "status": "ok" if done_paras == total_paras else "partial",
        "work_dir": str(work_p),
        "output_path": str(out_p),
        "qa_report_path": str(qa_report_path),
        "qa_issue_count": len(all_issues),
        "translated_paragraphs": done_paras,
        "total_paragraphs": total_paras,
        "completion_pct": pct,
    }
