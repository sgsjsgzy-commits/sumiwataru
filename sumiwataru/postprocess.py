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
    re.compile(r"的[^，。！？“”‘’\n]{1,6}的[^，。！？“”‘’\n]{1,6}的"),
    re.compile(r"进行了|做出了|感到了|给予了|陷入了[^。！？\n]+?的状态"),
    re.compile(r"(?:的话|的时候)(?:，|,|$)"),
    re.compile(r"这一事实|这个存在|那样的存在"),
)

_TRIPLE_DE_RE = TRANSLATIONESE_PATTERNS[0]
_PURE_KATAKANA_RE = re.compile(r"^[\u30A0-\u30FFー・]+$")
_PURE_HIRAGANA_RE = re.compile(r"^[\u3040-\u309Fー]+$")
_JP_PLURAL_PRONOUN_RE = re.compile(r"彼ら|彼女ら|それら|あいつら|こいつら")
_JP_PERSON_PRONOUN_RE = re.compile(r"私|俺|僕|あたし|彼|彼女")
_HE_PRONOUN_RE = re.compile(r"(?<!其)他")
_NOMINALIZATION_SHELL_RE = re.compile(
    r"进行了|做出了|感到了|给予了"
    r"|陷入了[^。！？\n]+?的状态"
    r"|有过[^。！？\n]+?的经历"
    r"|这一事实|这个存在|那样的存在"
    r"|并不是说[^。！？\n]+?而是"
    r"|之所以[^。！？\n]+?是因为"
)
_JP_CALQUE_RE = re.compile(
    r"[，,]是因为[^。！？\n]{3,32}[。！？]"
    r"|(?:^|[，。])(?:我|他|她)是(?:喜欢|讨厌|知道|明白|相信|觉得|希望|习惯|打算)[^，。！？“”]{1,12}的[。！？]"
    r"|睁开眼皮|闭上眼皮|垂下眼皮"
    r"|不知为何|换句话说|某种程度上|某种意义上|做到这里"
    r"|被(?:要求|告知|命令|强迫|拜托)[^，。！？\n]{1,14}"
)
_SIMILE_REPEAT_RE = re.compile(r"似的|的样子")
_CLICHE_VOCAB_RE = re.compile(
    r"一抹|几分(?!钟|钱|熟|之)|些许|悄然|俨然|不由得|眸底|眼底闪过|勾起唇角"
    r"|恍若|蓦然|陡然|一丝(?:笑意|苦笑|哀伤|涟漪)"
)
_CLAUSE_TAIL_RE = TRANSLATIONESE_PATTERNS[2]
_STIFF_LN_KILLER_RE = re.compile(
    r"(?:以|用)[^，。！？“”\n]{1,10}的(?:口吻|语气|声调)(?:说道|说|开口|回应)"
    r"|发出了?[“「‘][^”」’]{1,6}[”」’]的(?:声音|声响)"
    r"|发出了?(?:沙哑|低沉|尖锐|奇怪|轻微|干涩|怪异)的(?:声音|声响|笑声)"
    r"|[“「‘][^”」’]{1,6}[”」’]地发出"
    r"|老天爷啊|我的老天|瞧瞧你|该死的混蛋"
    r"|那一位(?=[，。、的])"
    r"|停步犹疑|翕动|犹疑|唯独|径直|旋即|遂即|颇为|甚是|竟自|方才|予以|加以|就此而言"
)

_JP_SOUP_CTX_RE = re.compile(r"味噌汁|スープ|鍋|汁|だし|ラーメン")
_ZH_SOUP_TRAP_RE = re.compile(r"汤水|热汤|温汤|滚汤|的汤")
_JP_FORCE_CTX_RE = re.compile(r"無理|強引|強いて")
_JP_FLOOR_CTX_RE = re.compile(r"床(?:に落ち|に座|を拭|に膝|が冷|に転|に倒|に崩|に散|を叩|を鳴|の上)")
_JP_BED_CTX_RE = re.compile(r"ベッド|布団")
_ZH_BED_TRAP_RE = re.compile(r"床上|床面|到床|在床")
_JP_STAIR_CTX_RE = re.compile(r"階段(?:を|の|に|から|で)")


def _jp_term_present(jp: str, src: str) -> bool:
    """Check whether jp appears in src as a standalone kana word (avoiding e.g. アキ matching アキレス腱)."""
    if not jp or jp not in src:
        return False
    if _PURE_KATAKANA_RE.match(jp):
        return bool(re.search(rf"(?<![\u30A0-\u30FFー]){re.escape(jp)}(?![\u30A0-\u30FFー])", src))
    if _PURE_HIRAGANA_RE.match(jp):
        return bool(re.search(rf"(?<![\u3040-\u309Fー]){re.escape(jp)}(?![\u3040-\u309Fー])", src))
    return True


def _detect_false_friends(zh: str, src: str) -> list[str]:
    """Detect high-confidence Japanese->Chinese false-friend mistranslations."""
    if not zh or not src:
        return []
    found: list[str] = []
    if "お湯" in src and not _JP_SOUP_CTX_RE.search(src) and _ZH_SOUP_TRAP_RE.search(zh):
        found.append("疑似日汉假朋友误译（お湯 通常指热水/浴水，而非汤水）")
    if "手紙" in src and "手纸" in zh:
        found.append("疑似日汉假朋友误译（手紙 指信件，而非手纸）")
    if "勉強" in src and "勉强" in zh and not _JP_FORCE_CTX_RE.search(src):
        found.append("疑似日汉假朋友误译（勉強 通常指学习，请核对语境）")
    if "汽車" in src and "自動車" not in src and "汽车" in zh:
        found.append("疑似日汉假朋友误译（汽車 在日语中指蒸汽火车/列车）")
    if "大丈夫" in src and "大丈夫" in zh:
        found.append("疑似日汉假朋友误译（大丈夫 指没关系/没事）")
    if _JP_FLOOR_CTX_RE.search(src) and not _JP_BED_CTX_RE.search(src) and _ZH_BED_TRAP_RE.search(zh):
        found.append("疑似日汉假朋友误译（床 ゆか 指地板，而非睡床）")
    if _JP_STAIR_CTX_RE.search(src) and "阶段" in zh:
        found.append("疑似日汉假朋友误译（階段 指楼梯，而非阶段）")
    return found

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
            if _jp_term_present(jp, src) and zh.replace(" ", "").replace("　", "") not in compact:
                issues.append(QAIssue(chapter_href, pid, f"请核对锁定译名 {jp} → {zh}", preview))
        for ff_reason in _detect_false_friends(cleaned, src):
            issues.append(QAIssue(chapter_href, pid, ff_reason, preview))
        source_times = _duration_counts(src)
        if source_times:
            target_times = _duration_counts(cleaned)
            for unit in source_times.keys() & target_times.keys():
                if source_times[unit] != target_times[unit]:
                    issues.append(QAIssue(chapter_href, pid, f"请核对时长（{unit}）", preview))
        if len(src) >= 4 and cleaned == src and (KANA_RE.search(src) or len(src) >= 16):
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


def _analyze_style(text: str, source_jp: str = "") -> tuple[list[str], dict[str, Any]]:
    """Inspect a translated paragraph for translationese, JP calques, clichés, and stiff-tone flaw classes."""
    zh = (text or "").strip()
    src = (source_jp or "").strip()
    if not zh:
        return [], {
            "tamen_misuse": False,
            "nominalization": False,
            "jp_calque": False,
            "de_count": 0,
            "he_she_sum": 0,
            "dense_de_legacy": False,
            "clause_tail": False,
            "clause_tail_count": 0,
            "stiff_ln_killer": False,
        }

    de_count = zh.count("的")
    wo_count = zh.count("我")
    he_count = len(_HE_PRONOUN_RE.findall(zh))
    she_count = zh.count("她")
    he_she_sum = he_count + she_count

    hints: list[str] = []

    dense_de_short = 16 <= len(zh) <= 55 and de_count >= 4 and (de_count / len(zh)) >= 0.11
    if (
        _TRIPLE_DE_RE.search(zh)
        or (len(zh) >= 24 and de_count >= 6 and (de_count / len(zh)) > 0.13)
        or dense_de_short
    ):
        hints.append("“的”字链过密（疑似日式长定语堆叠），建议拆分短句或省去冗余“的”")

    tamen_misuse = "它们" in zh and not bool(_JP_PLURAL_PRONOUN_RE.search(src))
    if tamen_misuse:
        hints.append("器物/五官疑似生硬使用“它们”，建议省去代词或改用具体指代")
    elif zh.count("它") >= 3:
        hints.append("单段“它”字出现过频，建议顺应中文省略或改用具象名词")

    src_intentional_anaphora = len(_JP_PERSON_PRONOUN_RE.findall(src)) >= 3
    if not src_intentional_anaphora and (
        (len(zh) <= 65 and max(wo_count, he_count, she_count) >= 4)
        or (
            len(zh) <= 120
            and (
                max(wo_count, he_count, she_count) >= 5
                or (len(zh) <= 90 and he_she_sum >= 4)
                or he_she_sum >= 5
            )
        )
    ):
        hints.append("人称代词（我/他/她）密集扎堆，建议承前省主语以显利落")

    nominalization = bool(_NOMINALIZATION_SHELL_RE.search(zh))
    if nominalization:
        hints.append("疑似日式名词化或欧化套壳句式（如“进行了/这一事实/之所以……是因为”），建议改写为直接动作句")

    jp_calque = bool(_JP_CALQUE_RE.search(zh))
    if jp_calque:
        hints.append("疑似日式语序直译（如“，是因为……/我是……的/睁开眼皮/不知为何/被要求”），建议改按中文轻小说自然语序重顺")

    if len(_SIMILE_REPEAT_RE.findall(zh)) >= 2:
        hints.append("比况词（“似的/的样子”）同段复沓，建议改用精准动词或具象白描")

    if len(_CLICHE_VOCAB_RE.findall(zh)) >= 2:
        hints.append("伪文艺套词堆砌（如“一抹/几分/悄然/不由得/勾起唇角”），建议删净虚词改以具体细节落笔")

    clause_tail_count = len(_CLAUSE_TAIL_RE.findall(zh))
    if clause_tail_count >= 2:
        hints.append("同段连续套用“……的话/……的时候”，建议化为轻快流水短句以还原轻小说节奏")

    stiff_ln_killer = bool(_STIFF_LN_KILLER_RE.search(zh))
    if stiff_ln_killer:
        hints.append(
            "疑似死板舞台腔、译制片腔或老气书面词（如“用……的口吻说道/发出……的声音/那一位/翕动/予以”），建议改用鲜活微动作与贴合角色年龄的轻小说语感"
        )

    meta = {
        "tamen_misuse": tamen_misuse,
        "nominalization": nominalization,
        "jp_calque": jp_calque,
        "de_count": de_count,
        "he_she_sum": he_she_sum,
        "dense_de_legacy": len(zh) >= 20 and de_count >= 6 and (de_count / len(zh)) > 0.12,
        "clause_tail": clause_tail_count >= 1,
        "clause_tail_count": clause_tail_count,
        "stiff_ln_killer": stiff_ln_killer,
    }
    return hints, meta


def collect_style_hints(text: str, source_jp: str = "") -> list[str]:
    """Return actionable Chinese literary style improvement hints for a paragraph."""
    hints, _ = _analyze_style(text, source_jp)
    return hints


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

        # 1. Deterministic QA errors (including JP->CN false friends)
        if check_paragraph_qa("", p.pid, zh, source_jp=p.text, confirmed_names=names):
            flagged_pids.append(p.pid)
            continue

        # 2. Structural translationese, JP calques, and multi-signal style review gate
        hints, meta = _analyze_style(zh, p.text)
        long_src_dense = len(p.text) >= 160 and (meta["de_count"] >= 5 or meta["he_she_sum"] >= 3)
        other_signal = meta["clause_tail"] or long_src_dense or meta["dense_de_legacy"]

        if (
            meta["tamen_misuse"]
            or meta["stiff_ln_killer"]
            or meta["jp_calque"]
            or meta["clause_tail_count"] >= 2
            or len(hints) >= 2
            or (meta["nominalization"] and other_signal)
            or (long_src_dense and (bool(hints) or meta["dense_de_legacy"] or meta["clause_tail"]))
            or (meta["dense_de_legacy"] and meta["clause_tail"])
        ):
            flagged_pids.append(p.pid)

    return flagged_pids
