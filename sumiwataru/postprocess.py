"""澄渡 · Sumiwataru — Deterministic punctuation cleanup, paragraph QA checks, and quality gate for targeted Critic."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .epub_io import ParagraphItem, atomic_output

KANA_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF]")
JP_CONTENT_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
CORNER_BRACKET_RE = re.compile(r"[「」『』]")
STANDALONE_MONOLOGUE_PAREN_RE = re.compile(r"^[（(](.+)[）)]$")
JP_SELF_CORRECTION = re.compile(r"(?:…+|―+|—+)[\s、]*(?:いえ|いや|ううん)[、。]")
ZH_SELF_CORRECTION = re.compile(r"…|——|[.]{2,}|我是说|不对|不[，、。]|不是|不该|改口|应该说|不如说")
JP_UNCERTAINTY = re.compile(r"かもしれ(?:ない|なかった|ません)|ような気が(?:した|する)")
ZH_CERTAINTY = re.compile(r"肯定|无疑|必定|毫无疑问|显然|一定[会是要]")
ZH_UNCERTAINTY = re.compile(r"也许|或许|可能|说不定|没准|大概|兴许|似乎|仿佛|好像|未必|不一定|不敢肯定")

TRANSLATIONESE_PATTERNS = (
    re.compile(r"的[^，。！？\n]{1,6}的[^，。！？\n]{1,6}的"),
    re.compile(r"进行了|做出了|感到了|给予了|陷入了.+?的状态"),
    re.compile(r"(?:的话|的时候)(?:，|,|$)"),
    re.compile(r"这一事实|这个存在|那样的存在"),
)

_DIGITS = dict(zip("零一二三四五六七八九", range(10)), 两=2, 〇=0)
_SCALES = {"十": 10, "百": 100, "千": 1000}
_DURATION = re.compile(
    r"(?<![\d.点半数几幾何十百千万])([0-9]{1,9}|[零〇一二两三四五六七八九十百千]{1,12})"
    r"\s*(秒|分間|分钟|分鐘|時間|小时|小時)"
)
_UNITS = {"秒": "秒", "分間": "分钟", "分钟": "分钟", "分鐘": "分钟",
          "時間": "小时", "小时": "小时", "小時": "小时"}


def _duration_counts(text: str) -> dict[str, Counter]:
    values: dict[str, Counter] = {}
    for numeral, unit in _DURATION.findall(unicodedata.normalize("NFKC", text)):
        if numeral.isascii():
            number = int(numeral)
        elif any(char in _SCALES for char in numeral):
            number = digit = 0
            for char in numeral:
                if char in _SCALES:
                    number += (digit or 1) * _SCALES[char]
                    digit = 0
                else:
                    digit = _DIGITS[char]
            number += digit
        else:
            number = int("".join(str(_DIGITS[char]) for char in numeral))
        values.setdefault(_UNITS[unit], Counter())[number] += 1
    return values


@dataclass
class QAIssue:
    chapter_href: str
    pid: str
    reason: str
    text_preview: str


def write_qa_report(work_dir: Path | str, issues: list[QAIssue]) -> Path:
    path = Path(work_dir) / "qa_report.md"
    lines = ["# 译文自动质检报告", "", f"共 {len(issues)} 项待复核。", ""]
    for issue in issues:
        lines.append(f"- `{issue.chapter_href}` / `{issue.pid}`　{issue.reason}　{issue.text_preview}")
    with atomic_output(path) as temp:
        temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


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


def _quote_edges(text: str, pairs: dict[str, str]) -> tuple[list[str], list[str], bool]:
    """Find quotes continuing across the paragraph's left or right edge."""
    endings = {end: start for start, end in pairs.items()}
    left, right = [], []
    crossed = False
    for char in text:
        if char in pairs:
            right.append(char)
        elif char in endings:
            if not right:
                left.append(endings[char])
            elif right.pop() != endings[char]:
                crossed = True
    return left, right, crossed


def check_paragraph_qa(
    chapter_href: str,
    pid: str,
    text: str,
    source_jp: str = "",
    confirmed_names: Iterable[tuple[str, str]] = (),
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

    src = (source_jp or "").strip()
    quote_pairs = {"“": "”", "‘": "’"}
    left, right, crossed = _quote_edges(cleaned, quote_pairs)
    src_quotes = src.translate(str.maketrans("「」『』", "“”‘’"))
    if crossed or ((left or right) and (left, right, False) != _quote_edges(src_quotes, quote_pairs)):
        issues.append(
            QAIssue(
                chapter_href,
                pid,
                "中文引号未闭合或嵌套顺序异常",
                preview,
            )
        )

    if src:
        if JP_SELF_CORRECTION.search(src) and not ZH_SELF_CORRECTION.search(cleaned):
            issues.append(QAIssue(chapter_href, pid, "请核对人物改口时的停顿与称呼", preview))
        if JP_UNCERTAINTY.search(src) and ZH_CERTAINTY.search(cleaned) and not ZH_UNCERTAINTY.search(cleaned):
            issues.append(QAIssue(chapter_href, pid, "原文含推测，译文可能把推测写成了断言", preview))
        if "「" in src and "」" in src and "“" not in cleaned and '"' not in cleaned:
            issues.append(QAIssue(chapter_href, pid, "原文对白的引号可能遗漏", preview))
        compact = cleaned.replace(" ", "").replace("　", "")
        for jp, zh in confirmed_names:
            if jp in src and zh.replace(" ", "").replace("　", "") not in compact:
                issues.append(QAIssue(chapter_href, pid, f"请核对锁定译名 {jp} → {zh}", preview))
        source_times = _duration_counts(src)
        if source_times:
            target_times = _duration_counts(cleaned)
            for unit in source_times.keys() & target_times.keys():
                if source_times[unit] != target_times[unit]:
                    issues.append(QAIssue(chapter_href, pid, f"请核对时长（{unit}）", preview))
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


def glossary_pairs(glossary: Any, *, confirmed_only: bool = False) -> list[tuple[str, str]]:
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
                if confirmed_only and not (val.get("locked") or val.get("source") in ("user", "official_web")):
                    continue
                zh_name = str(val.get("zh_name") or "").strip()
            elif isinstance(val, str) and not confirmed_only:
                zh_name = val.strip()
            else:
                zh_name = ""
            if zh_name:
                pairs.append((jp_key, zh_name))
    return pairs


def needs_critic_review(
    paragraphs: Iterable[ParagraphItem],
    translated_map: dict[str, str],
    glossary: Any = None,
) -> list[str]:
    """Fast deterministic quality gate returning PIDs that merit LLM Critic review."""
    names = glossary_pairs(glossary)
    flagged_pids: list[str] = []

    for p in paragraphs:
        zh = (translated_map.get(p.pid) or "").strip()
        if not zh:
            flagged_pids.append(p.pid)
            continue

        # 1. Deterministic QA errors
        if check_paragraph_qa("", p.pid, zh, source_jp=p.text, confirmed_names=names):
            flagged_pids.append(p.pid)
            continue

        # Translationese / complexity signals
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
