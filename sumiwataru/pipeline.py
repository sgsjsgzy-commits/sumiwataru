"""Concurrent multi-mode translation pipeline for 澄渡 · Sumiwataru."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import threading
import time
from tempfile import TemporaryDirectory
from typing import Any, Callable

from sumiwataru.config import get_temperature, load_config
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
    is_non_story_chapter,
    parse_chapter,
    parse_txt_book,
    repack_epub,
    unpack_epub,
)
from sumiwataru.llm_client import LLMClient, LLMTruncatedError
from sumiwataru.lore_search import KANA_RE, LoreResult, LoreSearcher
from sumiwataru.postprocess import (
    QAIssue,
    audit_book_consistency,
    check_paragraph_qa,
    clean_punctuation,
    collect_style_hints,
    critic_fix_is_acceptable,
    glossary_pairs,
    needs_critic_review,
    write_qa_report,
)
from sumiwataru.prompts import (
    build_book_consolidation_prompts,
    build_chapter_summary_prompts,
    build_critic_prompts,
    build_draft_prompts,
    build_fused_translate_prompts,
    build_glossary_extract_prompts,
    build_polish_prompts,
    paragraph_context,
    paragraph_lookahead,
    parse_chapter_summary_response,
    resolve_style_preset,
    split_text_for_extraction,
)
from sumiwataru.state import WorkState, _atomic_write_json


@dataclass
class TranslationEvent:
    kind: str
    message: str
    chapter_index: int = 0
    total_chapters: int = 0
    chapter_href: str = ""
    completed_chunks: int = 0
    total_chunks: int = 0
    chars_done: int = 0
    total_chars: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    sample_jp: str = ""
    sample_zh: str = ""
    active_workers: int = 0


@dataclass
class TranslationResult:
    status: str
    mode: str
    source_path: str
    source_type: str
    work_dir: str
    output_path: str | None = None
    glossary_path: str = ""
    qa_report_path: str | None = None
    book_meta: dict[str, Any] = field(default_factory=dict)
    completed_chapters: int = 0
    total_chapters: int = 0
    completed_chunks: int = 0
    total_chunks: int = 0
    chars_done: int = 0
    total_chars: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    translated_paragraphs: int = 0
    total_paragraphs: int = 0
    estimated_cost_usd: float = 0.0
    qa_issues: list[QAIssue] = field(default_factory=list)
    qa_issue_count: int = 0
    extract_calls: int = 0
    lore_queries: int = 0
    lore_official_found: int = 0
    draft_calls: int = 0
    polish_calls: int = 0
    fused_calls: int = 0
    critic_calls: int = 0
    elapsed_sec: float = 0.0
    stopped: bool = False

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["qa_issues"] = [asdict(i) for i in self.qa_issues]
        return data


class _RunStopped(Exception):
    """Internal control-flow signal when stop_event is triggered."""


def parse_chapter_selection(spec: str | None, total: int) -> set[int]:
    if not spec or not str(spec).strip():
        return set(range(1, total + 1))
    selected: set[int] = set()
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_s, end_s = part.split("-", 1)
            start_i = int(start_s.strip())
            end_i = int(end_s.strip())
            if start_i > end_i:
                start_i, end_i = end_i, start_i
            for idx in range(start_i, end_i + 1):
                if 1 <= idx <= total:
                    selected.add(idx)
        else:
            idx = int(part)
            if 1 <= idx <= total:
                selected.add(idx)
    return selected




def _resolve_models(models: dict[str, str] | None, cfg: dict[str, Any]) -> dict[str, str]:
    raw = dict(models or {})
    api_cfg = cfg.get("api", {})
    fallback = (
        raw.get("draft")
        or raw.get("polish")
        or api_cfg.get("default_model")
        or os.getenv("LLM_MODEL", "")
        or "deepseek-chat"
    )
    extract_m = raw.get("extract") or os.getenv("LLM_MODEL_EXTRACT", "") or fallback
    draft_m = raw.get("draft") or os.getenv("LLM_MODEL_DRAFT", "") or fallback
    polish_m = raw.get("polish") or os.getenv("LLM_MODEL_POLISH", "") or draft_m
    critic_m = raw.get("critic") or os.getenv("LLM_MODEL_CRITIC", "") or polish_m
    lore_m = raw.get("lore") or os.getenv("LLM_MODEL_LORE", "") or extract_m
    return {
        "extract": extract_m,
        "draft": draft_m,
        "polish": polish_m,
        "critic": critic_m,
        "lore": lore_m,
    }


def _normalize_selected_chapters(
    selected: set[int] | list[int] | str | None,
    total: int,
) -> set[int]:
    if selected is None:
        return set(range(1, total + 1))
    if isinstance(selected, str):
        return parse_chapter_selection(selected, total)
    return {int(x) for x in selected if 1 <= int(x) <= total}


class _CompositeCancelEvent:
    """Thread-safe event-like wrapper that triggers if either stop_event or abort_event is set."""

    def __init__(self, stop_event: threading.Event, abort_event: threading.Event) -> None:
        self.stop_event = stop_event
        self.abort_event = abort_event

    def is_set(self) -> bool:
        return self.stop_event.is_set() or self.abort_event.is_set()

    def wait(self, timeout: float | None = None) -> bool:
        if self.is_set():
            return True
        deadline = None if timeout is None else (time.monotonic() + timeout)
        while not self.is_set():
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                step = min(rem, 0.08)
            else:
                step = 0.08
            self.stop_event.wait(timeout=step)
        return True


class TranslationRunner:
    """High-concurrency, quality-gated light novel translation pipeline."""

    def __init__(
        self,
        cfg: dict[str, Any] | None = None,
        llm: LLMClient | None = None,
        models: dict[str, str] | None = None,
        stop_event: threading.Event | None = None,
        pause_event: threading.Event | None = None,
        progress_cb: Callable[[TranslationEvent], None] | None = None,
        lore_searcher: LoreSearcher | None = None,
        llm_client: LLMClient | None = None,
        profile: Any = None,
    ) -> None:
        self.cfg = cfg if cfg is not None else load_config()
        if llm is not None or llm_client is not None:
            self.llm = llm or llm_client  # type: ignore[assignment]
        elif profile is not None:
            pipe_cfg = self.cfg.get("pipeline", {})
            self.llm = LLMClient(
                api_key=getattr(profile, "api_key", ""),
                base_url=getattr(profile, "base_url", "https://api.deepseek.com/v1"),
                protocol=getattr(profile, "protocol", "openai"),
                max_retries=int(pipe_cfg.get("max_retries", 3)),
                timeout=float(getattr(profile, "timeout_sec", 90.0)),
                proxy=getattr(profile, "proxy", ""),
                rps=float(getattr(profile, "rps_limit", 0.0)),
            )
            if models is None and isinstance(getattr(profile, "models", None), dict):
                models = dict(profile.models)
        else:
            self.llm = LLMClient.from_config(self.cfg)
        self.models = _resolve_models(models, self.cfg)
        self.stop_event = stop_event or threading.Event()
        self.pause_event = pause_event or threading.Event()
        self._abort_event = threading.Event()
        self._cancel_signal = _CompositeCancelEvent(self.stop_event, self._abort_event)
        self.progress_cb = progress_cb
        self._injected_lore_searcher = lore_searcher

        self._lock = threading.Lock()
        self._active_workers = 0
        self._completed_chunks = 0
        self._total_chunks = 0
        self._chars_done = 0
        self._total_chars = 0
        self._total_chapters = 0

        # Call counters for telemetry & testing
        self.extract_calls = 0
        self.lore_queries = 0
        self.lore_official_found = 0
        self.draft_calls = 0
        self.polish_calls = 0
        self.fused_calls = 0
        self.critic_calls = 0

    def pause(self) -> None:
        self.pause_event.set()
        self._emit("paused", "翻译任务已暂停")

    def resume(self) -> None:
        self.pause_event.clear()
        self._emit("phase", "翻译任务已恢复")

    def stop(self) -> None:
        self.stop_event.set()
        self._emit("stopped", "正在停止翻译任务并保存断点…")

    def _emit(
        self,
        kind: str,
        message: str,
        *,
        chapter_index: int = 0,
        chapter_href: str = "",
        sample_jp: str = "",
        sample_zh: str = "",
    ) -> None:
        if self.progress_cb is None:
            return
        with self._lock:
            c_chunks = self._completed_chunks
            t_chunks = self._total_chunks
            c_chars = self._chars_done
            t_chars = self._total_chars
            t_chaps = self._total_chapters
            active = self._active_workers
        stats = self.llm.get_stats()
        evt = TranslationEvent(
            kind=kind,
            message=message,
            chapter_index=chapter_index,
            total_chapters=t_chaps,
            chapter_href=chapter_href,
            completed_chunks=c_chunks,
            total_chunks=t_chunks,
            chars_done=c_chars,
            total_chars=t_chars,
            prompt_tokens=stats.prompt_tokens,
            completion_tokens=stats.completion_tokens,
            sample_jp=sample_jp,
            sample_zh=sample_zh,
            active_workers=active,
        )
        try:
            self.progress_cb(evt)
        except Exception:
            pass

    def _check_pause_stop(self) -> None:
        if self._cancel_signal.is_set():
            raise _RunStopped()
        if self.pause_event.is_set():
            while self.pause_event.is_set():
                if self._cancel_signal.is_set():
                    raise _RunStopped()
                time.sleep(0.08)

    def _inc_worker(self, delta: int) -> None:
        with self._lock:
            self._active_workers = max(0, self._active_workers + delta)

    def _reset_counters(self) -> None:
        self._abort_event.clear()
        with self._lock:
            self._active_workers = 0
            self._completed_chunks = 0
            self._total_chunks = 0
            self._chars_done = 0
            self._total_chars = 0
            self._total_chapters = 0
            self.extract_calls = 0
            self.lore_queries = 0
            self.lore_official_found = 0
            self.draft_calls = 0
            self.polish_calls = 0
            self.fused_calls = 0
            self.critic_calls = 0

    def _format_glossary_adaptive(
        self,
        state: WorkState,
        filter_text: str,
        *,
        chapter_href: str | None = None,
    ) -> str:
        # Tiered injection gives active characters full voice cards and remaining entries a compact reference.
        return state.format_glossary_for_prompt(
            filter_text=filter_text or None,
            tiered=bool(filter_text),
            chapter_href=chapter_href,
        )

    @staticmethod
    def _load_extract_done(work_dir: Path) -> set[str]:
        marker = work_dir / "extract_done.json"
        if not marker.is_file() or not (work_dir / "glossary.json").is_file():
            return set()
        try:
            data = json.loads(marker.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return {str(x) for x in data}
        except Exception:
            pass
        return set()

    @staticmethod
    def _save_extract_done(work_dir: Path, done_hrefs: set[str]) -> None:
        _atomic_write_json(work_dir / "extract_done.json", sorted(done_hrefs))

    @staticmethod
    def _load_consolidation_done(work_dir: Path) -> bool:
        marker = work_dir / "consolidation_done.json"
        return marker.is_file() and (work_dir / "glossary.json").is_file()

    @staticmethod
    def _save_consolidation_done(work_dir: Path, report: dict[str, Any]) -> None:
        _atomic_write_json(work_dir / "consolidation_done.json", report)

    @staticmethod
    def _build_chapter_digests(chapters: list[ChapterDoc], *, max_total_chars: int = 10000) -> list[dict[str, str]]:
        if not chapters:
            return []
        per_ch = max(240, min(900, max_total_chars // max(1, len(chapters))))
        digests: list[dict[str, str]] = []
        for ch in chapters:
            paras = [p.text.strip() for p in ch.paragraphs if p.text.strip()]
            if not paras:
                continue
            head_budget = per_ch // 2
            mid_budget = per_ch // 4
            tail_budget = per_ch - head_budget - mid_budget

            def _take(seq: list[str], budget: int) -> str:
                acc: list[str] = []
                used = 0
                for line in seq:
                    if used and used + len(line) > budget:
                        break
                    acc.append(line[:budget])
                    used += len(line) + 1
                return "\n".join(acc)

            if sum(len(x) for x in paras) <= per_ch:
                excerpt = "\n".join(paras)
            else:
                head = _take(paras, head_budget)
                mid_idx = len(paras) // 2
                mid = _take(paras[mid_idx : mid_idx + 6], mid_budget)
                tail = _take(paras[-6:], tail_budget)
                parts = [p for p in (head, mid, tail) if p]
                excerpt = "\n...\n".join(dict.fromkeys(parts))
            digests.append({"href": ch.href, "title": ch.title, "excerpt": excerpt})
        return digests

    def _run_phase15_consolidate(
        self,
        story_chapters: list[ChapterDoc],
        state: WorkState,
        book_title: str,
        temp_extract: float,
        *,
        overwrite_style_profile: bool,
        term_conflicts: dict[str, list[str]],
        style_candidates: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Run Phase 1.5 whole-book consolidation + narrative skeleton synthesis with deterministic fallback."""
        self._check_pause_stop()
        self._emit("phase", f"Phase 1.5/2：统筹全书 {len(story_chapters)} 个正文章节的词表去重、文体定调与叙事骨架…")
        digests = self._build_chapter_digests(story_chapters)
        sys_p, usr_p = build_book_consolidation_prompts(
            book_title=book_title,
            chapter_digests=digests,
            raw_glossary=state.glossary,
            term_conflicts=term_conflicts,
            style_candidates=style_candidates,
        )
        payload: dict[str, Any] | None = None
        try:
            reply = self.llm.chat_json(
                model=self.models["extract"],
                system_prompt=sys_p,
                user_prompt=usr_p,
                temperature=temp_extract,
                stop_event=self._cancel_signal,
            )
            with self._lock:
                self.extract_calls += 1
            if isinstance(reply, dict):
                payload = reply
        except (_RunStopped, InterruptedError):
            raise
        except Exception as exc:  # noqa: BLE001
            self._emit("warning", f"Phase 1.5 全书统筹调用失败，降级执行确定性去重：{exc}")
            payload = None

        report = state.consolidate_glossary(
            payload,
            overwrite_style_profile=overwrite_style_profile,
        )
        self._save_consolidation_done(state.work_dir, report)
        return report

    def _extract_chapter_glossary(
        self,
        chapter: ChapterDoc,
        state: WorkState,
        book_title: str,
        temp_extract: float,
        existing_text: str,
    ) -> list[dict[str, Any]]:
        self._check_pause_stop()
        self._inc_worker(1)
        try:
            full_jp = "\n".join(p.text for p in chapter.paragraphs)
            windows = split_text_for_extraction(full_jp, window_chars=14000, overlap_chars=500)
            recent_summaries = state.format_recent_summaries(limit=3, up_to_href=chapter.href)
            results = []
            for window in windows:
                self._check_pause_stop()
                sys_p, usr_p = build_glossary_extract_prompts(
                    chapter_text=window,
                    existing_glossary_text=existing_text,
                    recent_summaries=recent_summaries,
                    book_title=book_title,
                )
                extracted = self.llm.chat_json(
                    model=self.models["extract"],
                    system_prompt=sys_p,
                    user_prompt=usr_p,
                    temperature=temp_extract,
                    stop_event=self._cancel_signal,
                )
                with self._lock:
                    self.extract_calls += 1
                results.append(extracted)
            self._emit(
                "extract",
                f"已提取第 {chapter.index} 章角色与术语 ({chapter.href})",
                chapter_index=chapter.index,
                chapter_href=chapter.href,
            )
            return results
        finally:
            self._inc_worker(-1)

    def _run_phase1_extract_and_lore(
        self,
        chapters: list[ChapterDoc],
        state: WorkState,
        book_title: str,
        mode: str,
        concurrency: int,
        force_extract: bool = False,
        has_pending_translation: bool = True,
    ) -> None:
        pipe_cfg = self.cfg.get("pipeline", {})
        search_cfg = self.cfg.get("search", {})
        enable_extract = force_extract or (
            mode != "fast" and bool(pipe_cfg.get("enable_glossary_extract", True))
        )
        enable_lore = (
            (force_extract or has_pending_translation)
            and mode != "fast"
            and bool(pipe_cfg.get("enable_web_lore_search", True))
            and bool(search_cfg.get("enabled", True))
        )

        enable_consolidation = mode != "fast" and bool(pipe_cfg.get("enable_book_consolidation", True))
        story_chapters = [ch for ch in chapters if not is_non_story_chapter(ch)]
        had_preexisting_style_profile = state.has_style_profile()
        newly_extracted = False
        term_candidates_by_jp: dict[str, list[str]] = {}
        style_candidates: list[dict[str, Any]] = []

        if enable_extract and story_chapters:
            done_hrefs = self._load_extract_done(state.work_dir)
            pending_chapters: list[ChapterDoc] = []
            for ch in story_chapters:
                if ch.href in done_hrefs:
                    continue
                cache = state.load_chapter_cache(ch.href)
                if ch.paragraphs and all((cache.get(p.pid) or {}).get("final") for p in ch.paragraphs):
                    done_hrefs.add(ch.href)
                    continue
                pending_chapters.append(ch)

            if pending_chapters:
                self._emit(
                    "phase",
                    f"Phase 1/2：并发扫描 {len(pending_chapters)} 个正文章节抽取角色与专有名词…",
                )
                temp_extract = get_temperature(self.cfg, "extract", 0.1)
                workers = max(1, min(concurrency, len(pending_chapters)))
                existing_text = state.format_glossary_for_prompt()
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    fut_map = {
                        pool.submit(
                            self._extract_chapter_glossary,
                            ch,
                            state,
                            book_title,
                            temp_extract,
                            existing_text,
                        ): ch
                        for ch in pending_chapters
                    }
                    # Commit in spine order so a slow early chapter still has first say on a name or voice.
                    for fut, ch in fut_map.items():
                        try:
                            for extracted in fut.result():
                                if isinstance(extracted, dict):
                                    if isinstance(extracted.get("style_profile"), dict):
                                        style_candidates.append(extracted["style_profile"])
                                    for t_jp, t_val in (extracted.get("terms") or {}).items():
                                        zh_cand = (
                                            t_val.strip()
                                            if isinstance(t_val, str)
                                            else str((t_val or {}).get("zh_name") or "").strip()
                                            if isinstance(t_val, dict)
                                            else ""
                                        )
                                        if t_jp and zh_cand:
                                            bucket = term_candidates_by_jp.setdefault(str(t_jp), [])
                                            if zh_cand not in bucket:
                                                bucket.append(zh_cand)
                                state.merge_extracted_glossary(extracted, chapter_href=ch.href)
                            done_hrefs.add(ch.href)
                            self._save_extract_done(state.work_dir, done_hrefs)
                            newly_extracted = True
                        except (_RunStopped, InterruptedError):
                            self._abort_event.set()
                            for f in fut_map:
                                f.cancel()
                            raise _RunStopped()
                        except Exception:
                            self._abort_event.set()
                            for f in fut_map:
                                f.cancel()
                            raise

            if enable_consolidation and (
                force_extract or newly_extracted or not self._load_consolidation_done(state.work_dir)
            ):
                temp_extract = get_temperature(self.cfg, "extract", 0.1)
                term_conflicts = {k: v for k, v in term_candidates_by_jp.items() if len(v) >= 2}
                self._run_phase15_consolidate(
                    story_chapters=story_chapters,
                    state=state,
                    book_title=book_title,
                    temp_extract=temp_extract,
                    overwrite_style_profile=not had_preexisting_style_profile,
                    term_conflicts=term_conflicts,
                    style_candidates=style_candidates,
                )

        self._check_pause_stop()

        if enable_lore:
            self._emit("phase", "Phase 1/2：优先联网核查官方角色/物品译名…")
            owns_searcher = self._injected_lore_searcher is None
            searcher = self._injected_lore_searcher or LoreSearcher(
                search_cfg=search_cfg,
                llm_client=self.llm,
                lore_model=self.models["lore"],
                state=state,
                stop_event=self._cancel_signal,
            )
            try:
                book_meta = state.glossary.get("book_meta") or {}
                zh_title = str(book_meta.get("zh_title") or "").strip()
                if book_title and not zh_title and KANA_RE.search(book_title):
                    try:
                        title_res = searcher.search_term(
                            book_title,
                            category="book",
                            book_title=book_title,
                        )
                        if title_res.status in ("official_found", "cached") and title_res.zh_name:
                            state.set_book_meta(zh_title=title_res.zh_name)
                    except Exception:
                        pass

                def _lore_cb(done_n: int, total_n: int, jp_term: str, res: LoreResult) -> None:
                    msg = f"联网检索 [{done_n}/{total_n}] {jp_term}"
                    if res.zh_name:
                        msg += f" -> {res.zh_name} ({res.source or res.status})"
                    self._emit("lore", msg)

                lore_results = searcher.batch_lookup_glossary(
                    state,
                    book_title=book_title,
                    progress_cb=_lore_cb,
                    max_workers=max(1, min(concurrency, 8)),
                )
                with self._lock:
                    self.lore_queries += len(lore_results)
                    self.lore_official_found += sum(
                        1
                        for r in lore_results.values()
                        if r.status in ("official_found", "cached") and r.zh_name
                    )
            finally:
                if owns_searcher:
                    searcher.close()

    def _translation_pass(
        self, stage: str, model: str, temperature: float,
        chapter: ChapterDoc, paragraphs: list[ParagraphItem],
        previous: list[tuple[str, str]], cache: dict[str, dict[str, Any]], state: WorkState,
        build_prompt: Callable[[list[ParagraphItem], list[str], list[str], list[str]], tuple[str, str]],
        *, next_paragraphs: list[ParagraphItem] | None = None, _depth: int = 0,
    ) -> dict[str, str]:
        """Retry absent/invalid paragraphs with fresh local context and bisect on truncation/stalls."""
        field_name = "polished" if stage == "polish" else stage
        result: dict[str, str] = {}
        punct_cfg = self.cfg.get("punctuation", {})
        for p in paragraphs:
            value = (cache.get(p.pid) or {}).get(field_name)
            if isinstance(value, str) and clean_punctuation(value, punct_cfg):
                result[p.pid] = value

        chapter_pos_by_pid = {p.pid: idx for idx, p in enumerate(chapter.paragraphs)}
        pipe_cfg = self.cfg.get("pipeline", {})
        ctx_limit = max(0, int(pipe_cfg.get("context_window_paragraphs", 5)))
        lookahead_limit = max(0, int(pipe_cfg.get("lookahead_paragraphs", 2)))
        attempts = 1 + max(0, int(pipe_cfg.get("max_retries", 3)))

        def _bisect_missing(missing_rows: list[ParagraphItem], reason: str) -> None:
            mid = len(missing_rows) // 2
            self._emit(
                "warning",
                f"{chapter.href} / {stage} {reason}，自动二分拆批（{len(missing_rows)} -> {mid}+{len(missing_rows) - mid} 段）",
                chapter_index=chapter.index,
                chapter_href=chapter.href,
            )
            left_res = self._translation_pass(
                stage, model, temperature, chapter, missing_rows[:mid], previous, cache, state,
                build_prompt, next_paragraphs=next_paragraphs, _depth=_depth + 1,
            )
            result.update(left_res)
            right_res = self._translation_pass(
                stage, model, temperature, chapter, missing_rows[mid:], previous, cache, state,
                build_prompt, next_paragraphs=next_paragraphs, _depth=_depth + 1,
            )
            result.update(right_res)

        for attempt in range(attempts):
            missing = [p for p in paragraphs if p.pid not in result]
            if not missing:
                break
            self._check_pause_stop()
            first_pos = chapter_pos_by_pid.get(missing[0].pid, 0)
            last_end = chapter_pos_by_pid.get(missing[-1].pid, first_pos) + 1
            ctx_jp, ctx_zh = paragraph_context(
                chapter.paragraphs, cache, first_pos, ctx_limit, previous, stage_field=field_name,
            )
            ctx_after = paragraph_lookahead(
                chapter.paragraphs, last_end, lookahead_limit, next_paragraphs,
            )
            system, prompt = build_prompt(missing, ctx_jp, ctx_zh, ctx_after)
            if attempt:
                missing_set = {m.pid for m in missing}
                seen_jp = set(ctx_jp)
                anchors: list[str] = []
                for row in missing[1:]:
                    row_pos = chapter_pos_by_pid.get(row.pid, 0)
                    if row_pos <= 0:
                        continue
                    prev_p = chapter.paragraphs[row_pos - 1]
                    if prev_p.pid in missing_set or prev_p.text in seen_jp:
                        continue
                    prev_entry = cache.get(prev_p.pid) or {}
                    prev_zh = (
                        result.get(prev_p.pid)
                        or prev_entry.get("final")
                        or prev_entry.get(field_name)
                    )
                    if prev_zh:
                        anchors.append(f"- 上句日文：{prev_p.text}\n  已译中文：{prev_zh}")
                        seen_jp.add(prev_p.text)
                        if len(anchors) >= 6:
                            break
                if anchors:
                    prompt += "\n【补译段落紧邻前文参考（仅作衔接，切勿输出这些已译段）】\n" + "\n".join(anchors)
                prompt += "\n上次响应有缺段或空值。本次只补齐上列段落，每个值均须为非空译文字符串。"
            try:
                reply = self.llm.chat_json(
                    model=model, system_prompt=system, user_prompt=prompt, temperature=temperature,
                    stop_event=self._cancel_signal,
                )
            except (_RunStopped, InterruptedError):
                raise
            except (LLMTruncatedError, ValueError, RuntimeError) as exc:
                is_split_worthy = isinstance(exc, (LLMTruncatedError, ValueError)) or (
                    "Failed to parse valid JSON" in str(exc)
                )
                if is_split_worthy and len(missing) > 1 and _depth < 4:
                    _bisect_missing(missing, "输出截断或 JSON 解析失败")
                    break
                raise
            with self._lock:
                if stage == "draft":
                    self.draft_calls += 1
                elif stage == "polish":
                    self.polish_calls += 1
                else:
                    self.fused_calls += 1
            updates = {}
            if isinstance(reply, dict):
                for p in missing:
                    value = reply.get(p.pid)
                    if isinstance(value, str) and clean_punctuation(value, punct_cfg):
                        result[p.pid] = value.strip()
                        updates[p.pid] = {"jp": p.text, field_name: result[p.pid]}
            if updates:
                cache.update(state.update_chapter_cache(chapter.href, updates, only_unfinished=True))
            elif attempt >= 1 and attempt + 1 < attempts and len(missing) > 1 and _depth < 4:
                _bisect_missing(missing, "连续重试无新段落成功")
                break
        missing_ids = [p.pid for p in paragraphs if p.pid not in result]
        if missing_ids:
            raise RuntimeError(
                f"{chapter.href} / {stage} 缺少有效译文：{', '.join(missing_ids)}。"
                "已保存有效段落，可从断点继续。"
            )
        return result

    def _translate_batch(
        self, chapter: ChapterDoc, batch: list[ParagraphItem], position: int,
        state: WorkState, cache: dict[str, dict[str, Any]], mode: str,
        previous: list[tuple[str, str]],
        next_paragraphs: list[ParagraphItem] | None = None,
        *,
        include_skeleton_fallback: bool = False,
    ) -> dict[str, str]:
        pipe = self.cfg.get("pipeline", {})
        style = self.cfg.get("style", {})
        punct = self.cfg.get("punctuation", {})
        ctx_jp, ctx_zh = paragraph_context(
            chapter.paragraphs, cache, position, int(pipe.get("context_window_paragraphs", 5)), previous,
        )
        ctx_after = paragraph_lookahead(
            chapter.paragraphs, position + len(batch), int(pipe.get("lookahead_paragraphs", 2)), next_paragraphs,
        )
        source = "\n".join([*ctx_jp, *(p.text for p in batch), *ctx_after])
        glossary = self._format_glossary_adaptive(state, source, chapter_href=chapter.href)
        summaries = (
            state.format_recent_summaries(
                up_to_href=chapter.href,
                relevant_text=source,
                include_skeleton_fallback=include_skeleton_fallback,
            )
            if mode != "fast"
            else ""
        )
        temp_draft = get_temperature(self.cfg, "draft", 0.25)
        temp_polish = get_temperature(self.cfg, "polish", 0.45)
        if mode == "precision":
            _, voice, _ = resolve_style_preset(style)
            draft = self._translation_pass(
                "draft", self.models["draft"], temp_draft, chapter, batch, previous, cache, state,
                lambda rows, c_jp, c_zh, c_after: build_draft_prompts(
                    rows, glossary, summaries, c_zh, voice, c_jp, context_after_jp=c_after,
                ),
                next_paragraphs=next_paragraphs,
            )
            polished = draft
            if pipe.get("enable_polish", True):
                polished = self._translation_pass(
                    "polish", self.models["polish"], temp_polish, chapter, batch, previous, cache, state,
                    lambda rows, c_jp, c_zh, c_after: build_polish_prompts(
                        rows, draft, glossary, c_zh, style, summaries, c_jp, context_after_jp=c_after,
                    ),
                    next_paragraphs=next_paragraphs,
                )
        else:
            fused_model = self.models["draft"] if mode == "fast" else self.models["polish"]
            draft = self._translation_pass(
                "fused", fused_model, temp_draft if mode == "fast" else temp_polish,
                chapter, batch, previous, cache, state,
                lambda rows, c_jp, c_zh, c_after: build_fused_translate_prompts(
                    rows, glossary, summaries, c_jp, c_zh, style, context_after_jp=c_after,
                ),
                next_paragraphs=next_paragraphs,
            )
            polished = draft

        final = {pid: clean_punctuation(value, punct) for pid, value in polished.items()}
        critic_mode = str(pipe.get("critic_mode", "targeted")).lower()
        review = []
        can_review = mode == "turbo" or (mode == "precision" and pipe.get("enable_polish", True))
        if can_review and pipe.get("enable_critic", True) and critic_mode != "off":
            if mode == "precision" or critic_mode == "all":
                review = list(final)
            else:
                review = needs_critic_review(
                    batch,
                    final,
                    glossary=state,
                    confirmed_only=True,
                    include_unlocked_characters=True,
                )
        if review:
            self._check_pause_stop()
            # Keep Critic concern generation aligned with needs_critic_review (confirmed entries + character consistency).
            names = glossary_pairs(state, confirmed_only=True, include_unlocked_characters=True)
            source_by_pid = {p.pid: p.text for p in batch}
            qa_concerns: dict[str, list[str]] = {}
            style_concerns: dict[str, list[str]] = {}
            prompt_concerns: dict[str, list[str]] = {}
            for p in batch:
                if p.pid not in review:
                    continue
                qa_list = [i.reason for i in check_paragraph_qa(chapter.href, p.pid, final[p.pid], p.text, names)]
                style_list = collect_style_hints(final[p.pid], p.text)
                qa_concerns[p.pid] = qa_list
                style_concerns[p.pid] = style_list
                prompt_concerns[p.pid] = [*qa_list, *style_list]
            system, prompt = build_critic_prompts(
                batch, final, glossary, style, recent_summaries=summaries, context_jp=ctx_jp,
                context_zh=ctx_zh, context_after_jp=ctx_after, review_pids=review, concerns=prompt_concerns,
            )
            try:
                response = self.llm.chat_json(
                    model=self.models["critic"], system_prompt=system, user_prompt=prompt,
                    temperature=get_temperature(self.cfg, "critic", 0.28), stop_event=self._cancel_signal,
                )
            except (_RunStopped, InterruptedError):
                raise
            except Exception as exc:  # noqa: BLE001
                self._emit(
                    "warning",
                    f"终审调用失败，保留润色定稿（{chapter.href}）：{exc}",
                    chapter_index=chapter.index,
                    chapter_href=chapter.href,
                )
                response = {}
            else:
                with self._lock:
                    self.critic_calls += 1
            fixes = response.get("fixes") if isinstance(response, dict) else None
            if isinstance(fixes, dict):
                for pid in review:
                    value = fixes.get(pid)
                    if isinstance(value, str) and (cleaned := clean_punctuation(value, punct)):
                        original = source_by_pid[pid]
                        after_qa = [
                            i.reason
                            for i in check_paragraph_qa(chapter.href, pid, cleaned, original, names)
                        ]
                        after_style_n = len(collect_style_hints(cleaned, original))
                        if not critic_fix_is_acceptable(
                            qa_concerns[pid],
                            after_qa,
                            len(style_concerns[pid]),
                            after_style_n,
                        ):
                            continue
                        final[pid] = cleaned
        updates = {
            p.pid: {"jp": p.text, "draft": draft[p.pid], "polished": polished[p.pid], "final": final[p.pid],
                    "source": "api"}
            for p in batch
        }
        cache.update(state.update_chapter_cache(chapter.href, updates, only_unfinished=True))
        return {p.pid: cache[p.pid]["final"] for p in batch}

    def _summarize_chapter(self, chapter: ChapterDoc, cache: dict[str, dict[str, Any]], state: WorkState) -> None:
        if is_non_story_chapter(chapter):
            return
        text = "\n".join(cache[p.pid]["final"] for p in chapter.paragraphs)
        notes = ""
        for window in split_text_for_extraction(text, window_chars=16000, overlap_chars=0):
            self._check_pause_stop()
            system, prompt = build_chapter_summary_prompts(window, notes)
            notes = self.llm.chat_text(
                model=self.models["extract"], system_prompt=system, user_prompt=prompt,
                temperature=0.2, stop_event=self._cancel_signal,
            ).strip()
            if not notes:
                raise RuntimeError(f"{chapter.href} 的章节摘要为空。译文已保存，可重试摘要。")
        clean_summary, dynamics = parse_chapter_summary_response(notes)
        state.record_chapter_summary(chapter.href, clean_summary)
        state.record_chapter_dynamics(
            chapter.href,
            address_shifts=dynamics.get("address_shifts"),
            recurring_quotes=dynamics.get("recurring_quotes"),
            new_characters=dynamics.get("new_characters"),
            new_terms=dynamics.get("new_terms"),
        )

    def run_chapters(
        self, chapters: list[ChapterDoc], state: WorkState, *, book_title: str = "",
        extract_only: bool = False, mode_override: str | None = None,
        concurrency_override: int | None = None, book_chapters: list[ChapterDoc] | None = None,
    ) -> dict[str, dict[str, str]]:
        """Translate dependent passages in reading order and independent chapters concurrently."""
        pipe = self.cfg.get("pipeline", {})
        mode = str(mode_override or pipe.get("mode", "turbo")).lower()
        if mode not in ("turbo", "precision", "fast"):
            mode = "turbo"
        concurrency = max(1, int(concurrency_override or pipe.get("concurrency", 6)))
        use_summaries = mode != "fast" and bool(pipe.get("enable_chapter_summary", True))
        parallel_continuity = mode != "fast" and bool(pipe.get("parallel_chapter_continuity", False))
        limit = max(0, int(pipe.get("context_window_paragraphs", 5)))
        spine = book_chapters if book_chapters is not None else chapters
        state.set_chapter_order([ch.href for ch in spine])
        predecessor: dict[str, ChapterDoc] = {}
        last_story_ch: ChapterDoc | None = None
        for ch in spine:
            if last_story_ch is not None:
                predecessor[ch.href] = last_story_ch
            if not is_non_story_chapter(ch):
                last_story_ch = ch
        self._reset_counters()
        self._total_chapters = len(chapters)
        chunk_max_chars = int(pipe.get("chunk_max_chars", 1600))
        chunk_max_paras = int(pipe.get("chunk_max_paragraphs", 0)) or None
        chunks = {
            ch.href: chunk_paragraphs(ch.paragraphs, chunk_max_chars, chunk_max_paras)
            for ch in chapters
        }
        caches = {ch.href: state.load_chapter_cache(ch.href) for ch in chapters}
        for ch in chapters:
            cache = caches[ch.href]
            for chunk in chunks[ch.href]:
                self._total_chunks += 1
                chars = sum(len(p.text) for p in chunk)
                self._total_chars += chars
                if all((cache.get(p.pid) or {}).get("final") for p in chunk):
                    self._completed_chunks += 1
                    self._chars_done += chars
        pending = self._total_chunks - self._completed_chunks
        self._run_phase1_extract_and_lore(
            chapters, state, book_title, mode, concurrency, force_extract=extract_only,
            has_pending_translation=bool(pending),
        )
        if extract_only:
            return {}
        workers = (
            min(concurrency, max(1, len(chapters)))
            if (parallel_continuity or not use_summaries)
            else 1
        )
        if parallel_continuity and workers > 1:
            self._emit(
                "phase",
                f"正文并发连贯精译（待译 {pending} 块，{workers} 并发携带全书叙事骨架与前章大纲/衔接参考）。",
            )
        elif use_summaries and concurrency > 1:
            self._emit(
                "phase",
                f"正文按章连贯精译（待译 {pending} 块；已开启跨章摘要衔接，开启并行连贯或关闭摘要可启用 {concurrency} 并发多章提速）。",
            )
        else:
            self._emit("phase", f"正文按段衔接，待译 {pending} 块，同时处理 {workers} 章。")
        summarized = {
            s["href"]
            for s in state.glossary["chapter_summaries"]
            if s.get("summary") and not s.get("stale")
        }

        def translate_chapter(ch: ChapterDoc) -> None:
            self._inc_worker(1)
            try:
                self._check_pause_stop()
                cache = caches[ch.href]
                previous: list[tuple[str, str]] = []
                prior = predecessor.get(ch.href)
                if (use_summaries or parallel_continuity) and prior and limit and not is_non_story_chapter(ch):
                    prior_cache = state.load_chapter_cache(prior.href)
                    has_prior_zh = any((prior_cache.get(p.pid) or {}).get("final") for p in prior.paragraphs[-limit:])
                    if has_prior_zh:
                        previous = [
                            (p.text, (prior_cache.get(p.pid) or {}).get("final") or "（此段暂无定稿）")
                            for p in prior.paragraphs[-limit:]
                        ]
                    elif parallel_continuity:
                        previous = [
                            (p.text, "（前章并行翻译中，此段仅作日文衔接参考）")
                            for p in prior.paragraphs[-limit:]
                        ]
                position = 0
                changed = False
                for idx, chunk in enumerate(chunks[ch.href], 1):
                    start = position
                    position += len(chunk)
                    # An editor may already have finished any subset of this chunk.
                    # Translate contiguous gaps so each one sees its immediate predecessor.
                    last_final = ""
                    offset = 0
                    while offset < len(chunk):
                        if (cache.get(chunk[offset].pid) or {}).get("final"):
                            offset += 1
                            continue
                        end = offset + 1
                        while end < len(chunk) and not (cache.get(chunk[end].pid) or {}).get("final"):
                            end += 1
                        batch = chunk[offset:end]
                        # Keep lookahead intra-chapter so chapter-end cliffhangers never leak next-chapter spoilers.
                        final = self._translate_batch(
                            ch, batch, start + offset, state, cache, mode, previous, next_paragraphs=None,
                            include_skeleton_fallback=parallel_continuity,
                        )
                        last_para = batch[-1]
                        last_final = final[last_para.pid]
                        offset = end
                    if last_final:
                        changed = True
                        with self._lock:
                            self._completed_chunks += 1
                            self._chars_done += sum(len(p.text) for p in chunk)
                        self._emit("chunk", f"第 {ch.index} 章第 {idx} 块完成", chapter_index=ch.index,
                                   chapter_href=ch.href, sample_jp=last_para.text[:160], sample_zh=last_final[:160])

                if (
                    use_summaries
                    and ch.paragraphs
                    and not is_non_story_chapter(ch)
                    and (changed or ch.href not in summarized)
                ):
                    self._summarize_chapter(ch, cache, state)
                if changed:
                    self._emit("chapter", f"第 {ch.index} 章翻译完成", chapter_index=ch.index, chapter_href=ch.href)
            finally:
                self._inc_worker(-1)

        try:
            if workers == 1:
                for chapter in chapters:
                    translate_chapter(chapter)
            else:
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    futures = [pool.submit(translate_chapter, ch) for ch in chapters]
                    try:
                        for future in as_completed(futures):
                            future.result()
                    except Exception:
                        self._abort_event.set()
                        for future in futures:
                            future.cancel()
                        raise
        except InterruptedError as exc:
            raise _RunStopped() from exc

        return {ch.href: {p.pid: caches[ch.href][p.pid]["final"] for p in ch.paragraphs} for ch in chapters}

    def run(
        self,
        input_path: str | Path,
        output_path: str | Path | None = None,
        work_dir: str | Path | None = None,
        *,
        selected_chapters: set[int] | list[int] | str | None = None,
        chapters: set[int] | list[int] | str | None = None,
        extract_only: bool = False,
        repack_only: bool = False,
        allow_partial: bool = False,
    ) -> TranslationResult:
        src = Path(input_path)
        if not src.is_file():
            raise FileNotFoundError(f"Input file not found: {src}")

        suffix = src.suffix.lower()
        if suffix not in (".txt", ".epub"):
            raise ValueError(f"仅支持 EPUB 和 TXT，收到 {suffix}")
        source_type = suffix[1:]
        work_p = Path(work_dir) if work_dir else (Path("work") / src.stem)
        work_p.mkdir(parents=True, exist_ok=True)
        out_p = Path(output_path) if output_path else (
            src.parent / f"{src.stem}_zh{'.txt' if source_type == 'txt' else '.epub'}"
        )
        if out_p.resolve() == src.resolve() and not extract_only:
            raise ValueError("输出路径与原书相同，请选择另一文件名。")
        state = WorkState(work_p)
        state.bind_source(src, bool(self.cfg.get("epub", {}).get("strip_furigana", True)))
        selection = selected_chapters if selected_chapters is not None else chapters
        with TemporaryDirectory(dir=work_p, prefix="run-") as folder:
            return self._run_book(
                src, source_type, state, out_p, Path(folder) / "epub", selection,
                extract_only, repack_only, allow_partial,
            )

    def _run_book(
        self, src: Path, source_type: str, state: WorkState, out_p: Path, extract_dir: Path,
        selection: set[int] | list[int] | str | None, extract_only: bool, repack_only: bool,
        allow_partial: bool,
    ) -> TranslationResult:
        t0 = time.perf_counter()
        work_p = state.work_dir
        epub_cfg = self.cfg.get("epub", {})
        pipe_cfg = self.cfg.get("pipeline", {})
        strip_furigana = bool(epub_cfg.get("strip_furigana", True))
        force_horizontal = bool(epub_cfg.get("force_horizontal", True))
        bilingual = bool(epub_cfg.get("bilingual", False))
        target_lang = str(epub_cfg.get("target_lang", "zh-CN"))
        mode = str(pipe_cfg.get("mode", "turbo") or "turbo").lower()

        self._emit("phase", f"正在加载{'TXT' if source_type == 'txt' else 'EPUB'}书籍：{src.name}")

        opf_path: Path | None = None
        all_chapters: list[ChapterDoc] = []

        if source_type == "epub":
            unpack_epub(src, extract_dir)
            opf_path, spine_items = get_spine_html_paths(extract_dir)
            book_meta = get_book_metadata(opf_path, extract_dir)
            for idx, (href, abs_path) in enumerate(spine_items, 1):
                ch = parse_chapter(idx, href, abs_path, strip_furigana=strip_furigana)
                if ch.paragraphs:
                    all_chapters.append(ch)
        else:
            book_meta = BookMetadata(title=src.stem, author="", language="ja", cover_path=None)
            all_chapters = [ch for ch in parse_txt_book(src, work_dir=work_p) if ch.paragraphs]

        selected_indices = _normalize_selected_chapters(selection, len(all_chapters))
        selected_docs = [ch for i, ch in enumerate(all_chapters, 1) if i in selected_indices]
        state.set_book_meta(
            title=book_meta.title,
            author=book_meta.author,
            language=book_meta.language,
        )
        state.set_chapter_order([ch.href for ch in all_chapters])

        if repack_only:
            final_maps: dict[str, dict[str, str]] = {}
            for ch in selected_docs:
                cache = state.load_chapter_cache(ch.href)
                final_maps[ch.href] = {
                    p.pid: str((cache.get(p.pid) or {}).get("final") or "")
                    for p in ch.paragraphs
                    if (cache.get(p.pid) or {}).get("final")
                }
            stopped = False
        else:
            stopped = False
            final_maps = {}
            try:
                final_maps = self.run_chapters(
                    selected_docs,
                    state,
                    book_title=book_meta.title,
                    extract_only=extract_only,
                    book_chapters=all_chapters,
                )
            except _RunStopped:
                stopped = True

        stats = self.llm.get_stats()
        book_meta_dict = dict(state.glossary.get("book_meta") or asdict(book_meta))

        if extract_only or stopped:
            return TranslationResult(
                status="stopped" if stopped else "extracted",
                mode=mode,
                source_path=str(src),
                source_type=source_type,
                work_dir=str(work_p),
                output_path=None,
                glossary_path=str(state.glossary_path),
                qa_report_path=None,
                book_meta=book_meta_dict,
                completed_chapters=0,
                total_chapters=len(selected_docs),
                completed_chunks=self._completed_chunks,
                total_chunks=self._total_chunks,
                chars_done=self._chars_done,
                total_chars=self._total_chars,
                prompt_tokens=stats.prompt_tokens,
                completion_tokens=stats.completion_tokens,
                total_tokens=stats.total_tokens,
                estimated_cost_usd=stats.estimated_cost_usd,
                extract_calls=self.extract_calls,
                lore_queries=self.lore_queries,
                lore_official_found=self.lore_official_found,
                draft_calls=self.draft_calls,
                polish_calls=self.polish_calls,
                fused_calls=self.fused_calls,
                critic_calls=self.critic_calls,
                elapsed_sec=round(time.perf_counter() - t0, 3),
                stopped=stopped,
            )

        all_issues: list[QAIssue] = []
        completed_chapters = 0
        names = glossary_pairs(state, confirmed_only=True)
        total_paras = sum(len(ch.paragraphs) for ch in selected_docs)
        done_paras = sum(len(fmap) for fmap in final_maps.values())
        if done_paras < total_paras and not allow_partial:
            raise ValueError(f"所选章节仍有 {total_paras - done_paras} 段待译，可选择导出试读本。")
        for ch in selected_docs:
            fmap = final_maps.get(ch.href) or {}
            if len(fmap) == len(ch.paragraphs):
                completed_chapters += 1
            for p in ch.paragraphs:
                zh = fmap.get(p.pid, "")
                all_issues.extend(check_paragraph_qa(ch.href, p.pid, zh, source_jp=p.text, confirmed_names=names))
            if source_type == "epub" and fmap:
                apply_translations_to_chapter(
                    chapter=ch,
                    translated_map=fmap,
                    bilingual=bilingual,
                    target_lang=target_lang,
                )

        all_issues.extend(audit_book_consistency(selected_docs, final_maps, glossary=state))

        self._emit("phase", f"正在生成输出文件：{out_p.name}")
        if source_type == "epub":
            if force_horizontal and opf_path is not None:
                convert_epub_to_horizontal(
                    extract_dir=extract_dir,
                    opf_path=opf_path,
                    target_lang=target_lang,
                )
            repack_epub(extract_dir, out_p)
        else:
            export_txt_book(all_chapters, final_maps, out_p, bilingual=bilingual)

        qa_path = write_qa_report(work_p, all_issues)
        stats = self.llm.get_stats()
        elapsed = round(time.perf_counter() - t0, 3)

        self._emit(
            "done",
            f"翻译完成！输出：{out_p}（疑似 QA 问题 {len(all_issues)} 处，耗时 {elapsed:.1f}s）",
        )

        return TranslationResult(
            status="ok" if done_paras == total_paras else "partial",
            mode=mode,
            source_path=str(src),
            source_type=source_type,
            work_dir=str(work_p),
            output_path=str(out_p),
            glossary_path=str(state.glossary_path),
            qa_report_path=str(qa_path),
            book_meta=book_meta_dict,
            completed_chapters=completed_chapters,
            total_chapters=len(selected_docs),
            total_paragraphs=total_paras,
            translated_paragraphs=done_paras,
            completed_chunks=self._completed_chunks,
            total_chunks=self._total_chunks,
            chars_done=self._chars_done,
            total_chars=self._total_chars,
            prompt_tokens=stats.prompt_tokens,
            completion_tokens=stats.completion_tokens,
            total_tokens=stats.total_tokens,
            estimated_cost_usd=stats.estimated_cost_usd,
            qa_issues=all_issues,
            qa_issue_count=len(all_issues),
            extract_calls=self.extract_calls,
            lore_queries=self.lore_queries,
            lore_official_found=self.lore_official_found,
            draft_calls=self.draft_calls,
            polish_calls=self.polish_calls,
            fused_calls=self.fused_calls,
            critic_calls=self.critic_calls,
            elapsed_sec=elapsed,
            stopped=False,
        )
