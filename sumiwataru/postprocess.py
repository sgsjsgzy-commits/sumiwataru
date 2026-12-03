"""澄渡 · Sumiwataru — Deterministic punctuation cleanup, paragraph QA checks, and quality gate for targeted Critic."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from .epub_io import ParagraphItem

KANA_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF]")
JP_CONTENT_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
CORNER_BRACKET_RE = re.compile(r"[「」『』]")
STANDALONE_MONOLOGUE_PAREN_RE = re.compile(r"^[（(](.+)[）)]$")

TRANSLATIONESE_PATTERNS = (
    re.compile(r"的[^，。！？\n]{1,6}的[^，。！？\n]{1,6}的"),
    re.compile(r"进行了|做出了|感到了|给予了|陷入了.+?的状态"),
    re.compile(r"(?:的话|的时候)(?:，|,|$)"),
    re.compile(r"这一事实|这个存在|那样的存在"),
)


@dataclass
class QAIssue:
    chapter_href: str
    pid: str
    reason: str
    text_preview: str


def _convert_double_corners_context_aware(text: str) -> str:
    result: list[str] = []
    in_double_quote = False
    for ch in text:
        if ch == "“":
            in_double_quote = True
            result.append(ch)
        elif ch == "”":
            in_double_quote = False
            result.append(ch)
        elif ch == "『":
            result.append("‘" if in_double_quote else "《")
        elif ch == "』":
            result.append("’" if in_double_quote else "》")
        else:
            result.append(ch)
    return "".join(result)


def _normalize_straight_double_quotes(text: str) -> str:
    if '"' not in text or text.count('"') % 2 != 0:
        return text
    out: list[str] = []
    open_q = True
    for ch in text:
        if ch == '"':
            out.append("“" if open_q else "”")
            open_q = not open_q
        else:
            out.append(ch)
    return "".join(out)


def clean_punctuation(text: str, punct_cfg: dict[str, Any] | None = None) -> str:
    """Deterministic post-processing for Japanese->Chinese punctuation and typography."""
    cfg = punct_cfg or {}
    out = (text or "").strip()
    if not out:
        return ""

    if cfg.get("strip_leading_fullwidth_space", True):
        out = re.sub(r"^[\u3000\s]+", "", out)

    if cfg.get("convert_corner_brackets", True):
        out = out.replace("「", "“").replace("」", "”")

        mode = cfg.get("double_corner_mode", "book_title")
        if mode == "book_title":
            out = _convert_double_corners_context_aware(out)
        else:
            out = out.replace("『", "‘").replace("』", "’")

        out = _normalize_straight_double_quotes(out)

    if cfg.get("monologue_paren_mode", "strip") == "strip":
        m = STANDALONE_MONOLOGUE_PAREN_RE.match(out)
        if m:
            inner = m.group(1).strip()
            if "(" not in inner and "（" not in inner:
                out = inner

    if cfg.get("normalize_ellipsis_and_dash", True):
        out = re.sub(r"[・･]{3,}", "……", out)
        out = re.sub(r"\.{3,}", "……", out)
        out = re.sub(r"…+", "……", out)
        out = re.sub(r"[―─—]{2,}", "——", out)
        out = re.sub(r"(?<!—)―(?!—)", "——", out)
        out = re.sub(r"([！？])。", r"\1", out)
        out = re.sub(r"\s+([，。！？；：、”’》）])", r"\1", out)
        out = re.sub(r"([“‘《（])\s+", r"\1", out)

    if cfg.get("fix_mixed_halfwidth_punct", True):
        out = re.sub(r"([\u4E00-\u9FFF”’）])!", r"\1！", out)
        out = re.sub(r"([\u4E00-\u9FFF”’）])\?", r"\1？", out)
        out = re.sub(r"([\u4E00-\u9FFF”’）]),", r"\1，", out)
        out = re.sub(r"([\u4E00-\u9FFF”’）]);", r"\1；", out)
        out = re.sub(r"([\u4E00-\u9FFF”’）]):", r"\1：", out)

    return out


def check_paragraph_qa(
    chapter_href: str,
    pid: str,
    text: str,
    source_jp: str = "",
) -> list[QAIssue]:
    """Flag leftover Japanese kana, residual corner brackets, unbalanced quotes, empty/untranslated text, or length anomalies."""
    issues: list[QAIssue] = []
    cleaned = (text or "").strip()
    preview = cleaned[:80] + ("…" if len(cleaned) > 80 else "")

    if not cleaned:
        issues.append(QAIssue(chapter_href, pid, "译文为空", ""))
        return issues

    kana_matches = KANA_RE.findall(cleaned)
    if len(kana_matches) >= 3 or (len(cleaned) > 0 and len(kana_matches) / len(cleaned) > 0.08):
        issues.append(
            QAIssue(chapter_href, pid, f"疑似残留日文假名({len(kana_matches)}字)", preview)
        )

    if CORNER_BRACKET_RE.search(cleaned):
        issues.append(QAIssue(chapter_href, pid, "残留日式直角引号「」/『』", preview))

    if cleaned.count("“") != cleaned.count("”"):
        issues.append(
            QAIssue(
                chapter_href,
                pid,
                f"中文双引号未闭合(“:{cleaned.count('“')} / ”:{cleaned.count('”')})",
                preview,
            )
        )

    src = (source_jp or "").strip()
    if src:
        if len(src) >= 4 and cleaned == src and JP_CONTENT_RE.search(src):
            issues.append(QAIssue(chapter_href, pid, "疑似未翻译（与原文一致）", preview))
        elif len(src) >= 24:
            ratio = len(cleaned) / max(len(src), 1)
            if ratio < 0.22 or ratio > 3.2:
                issues.append(
                    QAIssue(
                        chapter_href,
                        pid,
                        f"译文长度比例异常(ratio={ratio:.2f})",
                        preview,
                    )
                )

    return issues


def _extract_glossary_pairs(glossary: Any) -> list[tuple[str, str]]:
    """Extract (jp_key, zh_name) pairs from WorkState or glossary dict."""
    if glossary is None:
        return []
    raw = getattr(glossary, "glossary", glossary)
    if not isinstance(raw, dict):
        return []

    pairs: list[tuple[str, str]] = []
    for section in ("characters", "terms"):
        entries = raw.get(section) or {}
        if not isinstance(entries, dict):
            continue
        for jp_key, val in entries.items():
            if not jp_key or len(jp_key) < 2:
                continue
            if isinstance(val, dict):
                zh_name = str(val.get("zh_name") or "").strip()
            elif isinstance(val, str):
                zh_name = val.strip()
            else:
                zh_name = ""
            if zh_name and zh_name != jp_key:
                pairs.append((jp_key, zh_name))
    return pairs


def needs_critic_review(
    paragraphs: Iterable[ParagraphItem],
    translated_map: dict[str, str],
    glossary: Any = None,
) -> list[str]:
    """Fast deterministic quality gate returning PIDs that merit LLM Critic review."""
    glossary_pairs = _extract_glossary_pairs(glossary)
    flagged_pids: list[str] = []

    for p in paragraphs:
        zh = (translated_map.get(p.pid) or "").strip()
        if not zh:
            flagged_pids.append(p.pid)
            continue

        # 1. Deterministic QA errors
        if check_paragraph_qa("", p.pid, zh, source_jp=p.text):
            flagged_pids.append(p.pid)
            continue

        # 2. Glossary adherence check
        glossary_miss = False
        zh_compact = zh.replace(" ", "").replace("　", "")
        for jp_key, zh_name in glossary_pairs:
            if jp_key in p.text:
                zh_target = zh_name.replace(" ", "").replace("　", "")
                if zh_target and zh_target not in zh_compact:
                    glossary_miss = True
                    break
        if glossary_miss:
            flagged_pids.append(p.pid)
            continue

        # 3. Dialogue bracket drop check
        if "「" in p.text and "」" in p.text and "“" not in zh and '"' not in zh:
            flagged_pids.append(p.pid)
            continue

        # 4. Translationese / complexity signals
        signals = 0
        for pat in TRANSLATIONESE_PATTERNS:
            if pat.search(zh):
                signals += 1
        if len(zh) <= 120 and (zh.count("他") + zh.count("她")) >= 4:
            signals += 1
        if len(zh) >= 20 and zh.count("的") >= 6 and (zh.count("的") / len(zh)) > 0.12:
            signals += 1
        if len(p.text) >= 160 and (zh.count("的") >= 5 or (zh.count("他") + zh.count("她")) >= 3):
            signals += 1

        if signals >= 2:
            flagged_pids.append(p.pid)

    return flagged_pids
