"""Concurrent multi-mode translation pipeline for 澄渡 · Sumiwataru."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import threading
import time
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
    parse_chapter,
    parse_txt_book,
    repack_epub,
    unpack_epub,
)
from sumiwataru.llm_client import LLMClient
from sumiwataru.lore_search import KANA_RE, LoreResult, LoreSearcher
from sumiwataru.postprocess import (
    QAIssue,
    check_paragraph_qa,
    clean_punctuation,
    needs_critic_review,
)
from sumiwataru.prompts import (
    build_chapter_summary_prompts,
    build_critic_prompts,
    build_draft_prompts,
    build_fused_translate_prompts,
    build_glossary_extract_prompts,
    build_polish_prompts,
    resolve_style_preset,
    split_text_for_extraction,
)
from sumiwataru.state import WorkState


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


def write_qa_report(work_dir: Path | str, issues: list[QAIssue]) -> Path:
    work_p = Path(work_dir)
    work_p.mkdir(parents=True, exist_ok=True)
    report_path = work_p / "qa_report.md"
    lines = ["# 译文自动质检报告 (QA Report)\n"]
    if not issues:
        lines.append("未检测到残留假名、日式直角引号或未闭合双引号。\n")
    else:
        lines.append(f"共检测到 **{len(issues)}** 处建议复核的段落：\n")
        for issue in issues:
            lines.append(
                f"- `{issue.chapter_href}` / `{issue.pid}` — **{issue.reason}**：{issue.text_preview}"
            )
    report_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report_path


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

    def _format_glossary_adaptive(self, state: WorkState, filter_text: str) -> str:
        with state._lock:
            chars = state.glossary.get("characters") or {}
            terms = state.glossary.get("terms") or {}
            total_entries = len(chars) + len(terms)
        # Keep full glossary when compact so characters referred by surname/alias stay visible.
        if total_entries <= 80:
            return state.format_glossary_for_prompt(filter_text=None)
        return state.format_glossary_for_prompt(filter_text=filter_text)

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
        marker = work_dir / "extract_done.json"
        tmp = work_dir / ".extract_done.tmp"
        tmp.write_text(json.dumps(sorted(done_hrefs), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, marker)

    def _extract_chapter_glossary(
        self,
        chapter: ChapterDoc,
        state: WorkState,
        book_title: str,
        temp_extract: float,
    ) -> None:
        self._check_pause_stop()
        self._inc_worker(1)
        try:
            full_jp = "\n".join(p.text for p in chapter.paragraphs)
            windows = split_text_for_extraction(full_jp, window_chars=14000, overlap_chars=500)
            recent_summaries = state.format_recent_summaries(limit=3, up_to_href=chapter.href)
            for window in windows:
                self._check_pause_stop()
                existing_text = state.format_glossary_for_prompt()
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
                state.merge_extracted_glossary(extracted)
            self._emit(
                "extract",
                f"已提取第 {chapter.index} 章角色与术语 ({chapter.href})",
                chapter_index=chapter.index,
                chapter_href=chapter.href,
            )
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

        if enable_extract and chapters:
            done_hrefs = self._load_extract_done(state.work_dir)
            pending_chapters: list[ChapterDoc] = []
            for ch in chapters:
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
                    f"Phase 1/2：并发扫描 {len(pending_chapters)} 章抽取角色与专有名词…",
                )
                temp_extract = get_temperature(self.cfg, "extract", 0.1)
                workers = max(1, min(concurrency, len(pending_chapters)))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    fut_map = {
                        pool.submit(
                            self._extract_chapter_glossary,
                            ch,
                            state,
                            book_title,
                            temp_extract,
                        ): ch
                        for ch in pending_chapters
                    }
                    for fut in as_completed(fut_map):
                        ch = fut_map[fut]
                        try:
                            fut.result()
                            done_hrefs.add(ch.href)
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
                self._save_extract_done(state.work_dir, done_hrefs)

        self._check_pause_stop()

        if enable_lore:
            self._emit("phase", "Phase 1/2：优先联网核查官方角色/物品译名…")
            owns_searcher = self._injected_lore_searcher is None
            searcher = self._injected_lore_searcher or LoreSearcher(
                search_cfg=search_cfg,
                llm_client=self.llm,
                lore_model=self.models["lore"],
                state=state,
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

    def _translate_single_chunk(
        self,
        chapter: ChapterDoc,
        chunk_idx: int,
        chunk: list[ParagraphItem],
        all_paragraphs: list[ParagraphItem],
        first_pos: int,
        state: WorkState,
        ch_cache: dict[str, dict[str, Any]],
        ch_lock: threading.Lock,
        remaining_tracker: dict[str, int],
        mode: str,
    ) -> None:
        self._check_pause_stop()
        self._inc_worker(1)
        try:
            pipe_cfg = self.cfg.get("pipeline", {})
            punct_cfg = self.cfg.get("punctuation", {})
            style_cfg = self.cfg.get("style", {})

            ctx_size = int(pipe_cfg.get("context_window_paragraphs", 5))
            enable_polish = bool(pipe_cfg.get("enable_polish", True))
            enable_critic = bool(pipe_cfg.get("enable_critic", True))
            critic_mode = str(pipe_cfg.get("critic_mode", "targeted") or "targeted").lower()
            enable_summary = bool(pipe_cfg.get("enable_chapter_summary", True))

            temp_draft = get_temperature(self.cfg, "draft", 0.25)
            temp_polish = get_temperature(self.cfg, "polish", 0.42)
            temp_critic = get_temperature(self.cfg, "critic", 0.15)
            _, voice_desc, _ = resolve_style_preset(style_cfg)

            ctx_slice = all_paragraphs[max(0, first_pos - ctx_size) : first_pos]
            ctx_jp = [p.text for p in ctx_slice]
            with ch_lock:
                ctx_zh = [
                    str((ch_cache.get(p.pid) or {}).get("final") or "")
                    for p in ctx_slice
                    if (ch_cache.get(p.pid) or {}).get("final")
                ]
                cached_chunk = {p.pid: dict(ch_cache.get(p.pid) or {}) for p in chunk}

            recent_summaries = (
                state.format_recent_summaries(limit=3, up_to_href=chapter.href)
                if mode != "fast"
                else ""
            )
            filter_blob = "\n".join([*ctx_jp, *(p.text for p in chunk)])
            glossary_text = self._format_glossary_adaptive(state, filter_blob)

            draft_map: dict[str, str] = {}
            polished_map: dict[str, str] = {}

            if mode == "precision":
                # Pass 1: Draft
                if all(cached_chunk[p.pid].get("draft") for p in chunk):
                    for p in chunk:
                        draft_map[p.pid] = str(cached_chunk[p.pid]["draft"])
                else:
                    sys_p, usr_p = build_draft_prompts(
                        paragraphs=chunk,
                        glossary_text=glossary_text,
                        recent_summaries=recent_summaries,
                        context_zh=ctx_zh,
                        voice_desc=voice_desc,
                        context_jp=ctx_jp,
                    )
                    draft_res = self.llm.chat_json(
                        model=self.models["draft"],
                        system_prompt=sys_p,
                        user_prompt=usr_p,
                        temperature=temp_draft,
                        stop_event=self._cancel_signal,
                    )
                    with self._lock:
                        self.draft_calls += 1
                    for p in chunk:
                        draft_map[p.pid] = str(draft_res.get(p.pid) or "").strip() or p.text
                    with ch_lock:
                        for p in chunk:
                            entry = ch_cache.setdefault(p.pid, {})
                            entry["jp"] = p.text
                            entry["draft"] = draft_map[p.pid]
                        state.save_chapter_cache(chapter.href, ch_cache)

                self._check_pause_stop()

                # Pass 2: Polish
                if enable_polish:
                    if all(cached_chunk[p.pid].get("polished") for p in chunk):
                        for p in chunk:
                            polished_map[p.pid] = str(cached_chunk[p.pid]["polished"])
                    else:
                        sys_p, usr_p = build_polish_prompts(
                            paragraphs=chunk,
                            draft_map=draft_map,
                            glossary_text=glossary_text,
                            context_zh=ctx_zh,
                            style_cfg=style_cfg,
                        )
                        polish_res = self.llm.chat_json(
                            model=self.models["polish"],
                            system_prompt=sys_p,
                            user_prompt=usr_p,
                            temperature=temp_polish,
                            stop_event=self._cancel_signal,
                        )
                        with self._lock:
                            self.polish_calls += 1
                        for p in chunk:
                            polished_map[p.pid] = str(
                                polish_res.get(p.pid) or draft_map[p.pid]
                            ).strip()
                        with ch_lock:
                            for p in chunk:
                                ch_cache.setdefault(p.pid, {})["polished"] = polished_map[p.pid]
                            state.save_chapter_cache(chapter.href, ch_cache)
                else:
                    polished_map = dict(draft_map)

                cleaned_map = {
                    p.pid: clean_punctuation(polished_map[p.pid], punct_cfg) for p in chunk
                }

                # Pass 2.5: Critic (precision runs Critic on all chunks unless disabled)
                if enable_polish and enable_critic and critic_mode != "off":
                    self._check_pause_stop()
                    sys_p, usr_p = build_critic_prompts(
                        paragraphs=chunk,
                        polished_map=cleaned_map,
                        glossary_text=glossary_text,
                        style_cfg=style_cfg,
                    )
                    critic_res = self.llm.chat_json(
                        model=self.models["critic"],
                        system_prompt=sys_p,
                        user_prompt=usr_p,
                        temperature=temp_critic,
                        stop_event=self._cancel_signal,
                    )
                    with self._lock:
                        self.critic_calls += 1
                    fixes = critic_res.get("fixes") or {}
                    if isinstance(fixes, dict):
                        for pid, fixed_text in fixes.items():
                            if pid in cleaned_map and isinstance(fixed_text, str) and fixed_text.strip():
                                cleaned_map[pid] = clean_punctuation(fixed_text, punct_cfg)

                for p in chunk:
                    draft_map.setdefault(p.pid, polished_map[p.pid])
            else:
                # 'turbo' or 'fast': single fused literary translation pass
                sys_p, usr_p = build_fused_translate_prompts(
                    paragraphs=chunk,
                    glossary_text=glossary_text,
                    recent_summaries=recent_summaries,
                    context_before_jp=ctx_jp,
                    context_before_zh=ctx_zh,
                    style_cfg=style_cfg,
                )
                fused_model = self.models["draft"] if mode == "fast" else (
                    self.models["draft"] or self.models["polish"]
                )
                fused_temp = temp_draft if mode == "fast" else temp_polish
                fused_res = self.llm.chat_json(
                    model=fused_model,
                    system_prompt=sys_p,
                    user_prompt=usr_p,
                    temperature=fused_temp,
                    stop_event=self._cancel_signal,
                )
                with self._lock:
                    self.fused_calls += 1

                for p in chunk:
                    raw_zh = str(fused_res.get(p.pid) or "").strip() or p.text
                    draft_map[p.pid] = raw_zh
                    polished_map[p.pid] = raw_zh

                cleaned_map = {
                    p.pid: clean_punctuation(polished_map[p.pid], punct_cfg) for p in chunk
                }

                # Quality-gated targeted Critic in turbo mode
                if mode == "turbo" and enable_critic and critic_mode != "off":
                    run_critic = False
                    if critic_mode == "all":
                        run_critic = True
                    elif critic_mode == "targeted":
                        flagged = needs_critic_review(chunk, cleaned_map, glossary=state)
                        run_critic = len(flagged) > 0
                    if run_critic:
                        self._check_pause_stop()
                        sys_p, usr_p = build_critic_prompts(
                            paragraphs=chunk,
                            polished_map=cleaned_map,
                            glossary_text=glossary_text,
                            style_cfg=style_cfg,
                        )
                        critic_res = self.llm.chat_json(
                            model=self.models["critic"],
                            system_prompt=sys_p,
                            user_prompt=usr_p,
                            temperature=temp_critic,
                            stop_event=self._cancel_signal,
                        )
                        with self._lock:
                            self.critic_calls += 1
                        fixes = critic_res.get("fixes") or {}
                        if isinstance(fixes, dict):
                            for pid, fixed_text in fixes.items():
                                if (
                                    pid in cleaned_map
                                    and isinstance(fixed_text, str)
                                    and fixed_text.strip()
                                ):
                                    cleaned_map[pid] = clean_punctuation(fixed_text, punct_cfg)

            # Atomic checkpoint save
            chapter_completed_now = False
            with ch_lock:
                for p in chunk:
                    ch_cache[p.pid] = {
                        "jp": p.text,
                        "draft": draft_map.get(p.pid, cleaned_map[p.pid]),
                        "polished": polished_map.get(p.pid, cleaned_map[p.pid]),
                        "final": cleaned_map[p.pid],
                    }
                state.save_chapter_cache(chapter.href, ch_cache)
                remaining_tracker[chapter.href] = max(0, remaining_tracker[chapter.href] - 1)
                chapter_completed_now = remaining_tracker[chapter.href] == 0

            chunk_chars = sum(len(p.text) for p in chunk)
            with self._lock:
                self._completed_chunks += 1
                self._chars_done += chunk_chars

            sample_p = chunk[-1]
            self._emit(
                "chunk",
                f"Ch {chapter.index:02d} chunk {chunk_idx + 1} 完成 ({chapter.href})",
                chapter_index=chapter.index,
                chapter_href=chapter.href,
                sample_jp=sample_p.text[:160],
                sample_zh=cleaned_map[sample_p.pid][:160],
            )

            if chapter_completed_now:
                if enable_summary and mode != "fast":
                    try:
                        with ch_lock:
                            zh_full = "\n".join(
                                str((ch_cache.get(p.pid) or {}).get("final") or "")
                                for p in all_paragraphs
                            )
                        sum_sys, sum_usr = build_chapter_summary_prompts(zh_full)
                        summary = self.llm.chat_text(
                            model=self.models["extract"],
                            system_prompt=sum_sys,
                            user_prompt=sum_usr,
                            temperature=0.2,
                            stop_event=self._cancel_signal,
                        )
                        state.record_chapter_summary(chapter.href, summary)
                    except (_RunStopped, InterruptedError):
                        raise
                    except Exception:
                        pass

                self._emit(
                    "chapter",
                    f"第 {chapter.index} 章翻译完成 ({chapter.href})",
                    chapter_index=chapter.index,
                    chapter_href=chapter.href,
                )
        finally:
            self._inc_worker(-1)

    def run_chapters(
        self,
        chapters: list[ChapterDoc],
        state: WorkState,
        *,
        book_title: str = "",
        extract_only: bool = False,
        mode_override: str | None = None,
        concurrency_override: int | None = None,
    ) -> dict[str, dict[str, str]]:
        """Execute Phase 1 + Phase 2 on pre-parsed ChapterDoc items and return {href: {pid: zh}}."""
        pipe_cfg = self.cfg.get("pipeline", {})
        mode = str(mode_override or pipe_cfg.get("mode", "turbo") or "turbo").lower()
        if mode not in ("turbo", "precision", "fast"):
            mode = "turbo"
        concurrency = max(1, int(concurrency_override or pipe_cfg.get("concurrency", 6)))
        chunk_max_chars = int(pipe_cfg.get("chunk_max_chars", 2200))

        self._reset_counters()
        with self._lock:
            self._total_chapters = len(chapters)

        # Prepare chunks & check checkpoint cache upfront (<5ms)
        pending_jobs: list[tuple[ChapterDoc, int, list[ParagraphItem], int]] = []
        ch_caches: dict[str, dict[str, dict[str, Any]]] = {}
        ch_locks: dict[str, threading.Lock] = {}
        remaining_tracker: dict[str, int] = {}

        total_chunks = 0
        total_chars = 0
        cached_chunks = 0
        cached_chars = 0

        for ch in chapters:
            cache = state.load_chapter_cache(ch.href)
            ch_caches[ch.href] = cache
            ch_locks[ch.href] = threading.Lock()
            chunks = chunk_paragraphs(ch.paragraphs, max_chars=chunk_max_chars)
            pid_pos = {p.pid: i for i, p in enumerate(ch.paragraphs)}
            ch_pending = 0
            for c_idx, chunk in enumerate(chunks):
                c_chars = sum(len(p.text) for p in chunk)
                total_chunks += 1
                total_chars += c_chars
                if all((cache.get(p.pid) or {}).get("final") for p in chunk):
                    cached_chunks += 1
                    cached_chars += c_chars
                else:
                    ch_pending += 1
                    first_pos = pid_pos[chunk[0].pid] if chunk else 0
                    pending_jobs.append((ch, c_idx, chunk, first_pos))
            remaining_tracker[ch.href] = ch_pending

        with self._lock:
            self._total_chunks = total_chunks
            self._total_chars = total_chars
            self._completed_chunks = cached_chunks
            self._chars_done = cached_chars

        # Phase 1: extraction + online official lore verification
        self._run_phase1_extract_and_lore(
            chapters=chapters,
            state=state,
            book_title=book_title,
            mode=mode,
            concurrency=concurrency,
            force_extract=extract_only,
            has_pending_translation=bool(pending_jobs),
        )
        if extract_only:
            return {}

        if cached_chunks:
            self._emit(
                "phase",
                f"已从断点秒级恢复 {cached_chunks}/{total_chunks} 个分块，待翻译 {len(pending_jobs)} 个分块",
            )
        else:
            self._emit(
                "phase",
                f"Phase 2/2 ({mode})：并发翻译 {len(pending_jobs)} 个分块（并发线程={concurrency}）…",
            )

        if pending_jobs:
            workers = max(1, min(concurrency, len(pending_jobs)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [
                    pool.submit(
                        self._translate_single_chunk,
                        ch,
                        c_idx,
                        chunk,
                        ch.paragraphs,
                        first_pos,
                        state,
                        ch_caches[ch.href],
                        ch_locks[ch.href],
                        remaining_tracker,
                        mode,
                    )
                    for ch, c_idx, chunk, first_pos in pending_jobs
                ]
                for fut in as_completed(futures):
                    try:
                        fut.result()
                    except (_RunStopped, InterruptedError):
                        self._abort_event.set()
                        for pending_fut in futures:
                            pending_fut.cancel()
                        raise _RunStopped()
                    except Exception:
                        self._abort_event.set()
                        for pending_fut in futures:
                            pending_fut.cancel()
                        raise

        final_maps: dict[str, dict[str, str]] = {}
        for ch in chapters:
            cache = ch_caches[ch.href]
            final_maps[ch.href] = {
                p.pid: str((cache.get(p.pid) or {}).get("final") or "")
                for p in ch.paragraphs
                if (cache.get(p.pid) or {}).get("final")
            }
        return final_maps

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
    ) -> TranslationResult:
        t0 = time.perf_counter()
        src = Path(input_path)
        if not src.is_file():
            raise FileNotFoundError(f"Input file not found: {src}")

        suffix = src.suffix.lower()
        source_type = "txt" if suffix == ".txt" else "epub"
        work_p = Path(work_dir) if work_dir else (Path("work") / src.stem)
        work_p.mkdir(parents=True, exist_ok=True)
        out_p = Path(output_path) if output_path else (
            src.parent / f"{src.stem}_zh{'.txt' if source_type == 'txt' else '.epub'}"
        )

        epub_cfg = self.cfg.get("epub", {})
        pipe_cfg = self.cfg.get("pipeline", {})
        strip_furigana = bool(epub_cfg.get("strip_furigana", True))
        force_horizontal = bool(epub_cfg.get("force_horizontal", True))
        bilingual = bool(epub_cfg.get("bilingual", False))
        target_lang = str(epub_cfg.get("target_lang", "zh-CN"))
        mode = str(pipe_cfg.get("mode", "turbo") or "turbo").lower()

        self._emit("phase", f"正在加载{'TXT' if source_type == 'txt' else 'EPUB'}书籍：{src.name}")

        opf_path: Path | None = None
        extract_dir = work_p / "epub_unpacked"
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

        sel_spec = selected_chapters if selected_chapters is not None else chapters
        selected_indices = _normalize_selected_chapters(sel_spec, len(all_chapters))
        selected_docs = [ch for i, ch in enumerate(all_chapters, 1) if i in selected_indices]
        if not selected_docs and all_chapters and sel_spec is None:
            selected_docs = list(all_chapters)

        state = WorkState(work_p)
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
        for ch in selected_docs:
            fmap = final_maps.get(ch.href) or {}
            if not fmap:
                continue
            completed_chapters += 1
            for p in ch.paragraphs:
                zh = fmap.get(p.pid, "")
                if zh:
                    all_issues.extend(
                        check_paragraph_qa(ch.href, p.pid, zh, source_jp=p.text)
                    )
            if source_type == "epub":
                apply_translations_to_chapter(
                    chapter=ch,
                    translated_map=fmap,
                    bilingual=bilingual,
                    target_lang=target_lang,
                )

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
            status="ok",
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
