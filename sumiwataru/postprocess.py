"""澄渡 · Sumiwataru — Deterministic punctuation cleanup, paragraph QA checks, and quality gate for targeted Critic."""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .epub_io import ChapterDoc, ParagraphItem, TXT_CHAPTER_HEADING_RE, atomic_output, classify_chapter_kind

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
    r"|做到这里"
)
_SIMILE_REPEAT_RE = re.compile(r"似的|的样子")
_CLICHE_VOCAB_RE = re.compile(
    r"一抹|俨然|眸底|眼底闪过|勾起唇角"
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
    r"|停步犹疑|翕动|旋即|遂即|竟自|予以|加以|就此而言"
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
    r"\s*(秒钟|秒鐘|秒|分間|分钟|分鐘|時間|(?:个|個)?小时|(?:个|個)?小時)(?!半)"
)
_HALF_DURATION = re.compile(
    r"(?<![\d一二两三四五六七八九十百千个個])半\s*(?:个|個)?(小时|小時|分钟|分鐘)"
)
_UNITS = {
    "秒": "秒", "秒钟": "秒", "秒鐘": "秒",
    "分間": "分钟", "分钟": "分钟", "分鐘": "分钟",
    "時間": "小时", "小时": "小时", "小時": "小时",
    "个小时": "小时", "个小時": "小时", "個小时": "小时", "個小時": "小时",
}
_UNIT_SECONDS = {"秒": 1, "分钟": 60, "小时": 3600}

_SINGLE_CHAR_COMMON_WORDS: dict[str, tuple[str, ...]] = {
    "秋": ("秋天", "秋季", "秋风", "秋意", "秋日", "中秋", "立秋", "深秋", "初秋", "晚秋", "金秋", "春秋", "千秋", "秋千"),
    "春": ("春天", "春季", "春风", "春日", "青春", "立春", "新春", "阳春", "早春"),
    "夏": ("夏天", "夏季", "夏日", "盛夏", "初夏", "仲夏", "立夏", "华夏"),
    "冬": ("冬天", "冬季", "冬日", "寒冬", "深冬", "初冬", "立冬", "过冬"),
    "直": ("一直", "直接", "直到", "简直", "笔直", "径直", "直率", "率直", "正直", "直视", "直觉", "直奔", "直截"),
    "真": ("真的", "真正", "真实", "认真", "天真", "纯真", "当真", "果真", "逼真", "写真"),
    "明": ("明白", "明天", "明明", "明亮", "明显", "聪明", "说明", "证明", "透明", "天明", "分明"),
}
_JP_DIMINUTIVE_SUFFIX_RE = re.compile(r"(?:ちゃん|くん|君|たん|っち)")


def _duration_counts(text: str) -> dict[str, Counter]:
    norm = unicodedata.normalize("NFKC", text)
    values: dict[str, Counter] = {}
    for numeral, unit in _DURATION.findall(norm):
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
    for half_unit in _HALF_DURATION.findall(norm):
        if half_unit in ("小时", "小時"):
            values.setdefault("分钟", Counter())[30] += 1
        else:
            values.setdefault("秒", Counter())[30] += 1
    return values


def _total_duration_seconds(counts: dict[str, Counter]) -> int:
    return sum(
        number * freq * _UNIT_SECONDS[unit]
        for unit, ctr in counts.items()
        for number, freq in ctr.items()
    )


def _locked_name_issue(jp: str, zh: str, src: str, compact_zh: str) -> str | None:
    zh_compact = zh.replace(" ", "").replace("　", "")
    if not zh_compact:
        return None
    if zh_compact not in compact_zh:
        return f"请核对锁定译名 {jp} → {zh}"
    if len(zh_compact) == 1:
        masked = compact_zh
        for word in _SINGLE_CHAR_COMMON_WORDS.get(zh_compact, ()):
            masked = masked.replace(word, "##")
        if zh_compact not in masked:
            return f"请核对锁定译名 {jp} → {zh}"
        # Flag bare JP name drifting to "阿X/小X" when no diminutive suffix follows JP in source.
        bare_occurs = False
        for m in re.finditer(re.escape(jp), src):
            tail = src[m.end() : m.end() + 4]
            if not _JP_DIMINUTIVE_SUFFIX_RE.match(tail):
                bare_occurs = True
                break
        if bare_occurs:
            stripped_affix = masked.replace(f"阿{zh_compact}", "##").replace(f"小{zh_compact}", "##")
            if zh_compact not in stripped_affix:
                return f"请核对锁定译名 {jp} → {zh}（疑似混用“阿/小{zh_compact}”）"
    return None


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
            if _jp_term_present(jp, src):
                lock_err = _locked_name_issue(jp, zh, src, compact)
                if lock_err:
                    issues.append(QAIssue(chapter_href, pid, lock_err, preview))
        for ff_reason in _detect_false_friends(cleaned, src):
            issues.append(QAIssue(chapter_href, pid, ff_reason, preview))
        source_times = _duration_counts(src)
        if source_times:
            target_times = _duration_counts(cleaned)
            same_total = bool(target_times) and (
                _total_duration_seconds(source_times) == _total_duration_seconds(target_times)
            )
            for unit, src_ctr in source_times.items():
                if unit in target_times:
                    if src_ctr != target_times[unit] and not same_total:
                        issues.append(QAIssue(chapter_href, pid, f"请核对时长（{unit}）", preview))
                elif not same_total:
                    issues.append(QAIssue(chapter_href, pid, f"请核对时长（{unit}）", preview))
        if len(src) >= 4 and cleaned == src and (KANA_RE.search(src) or len(src) >= 16):
            issues.append(QAIssue(chapter_href, pid, "疑似未翻译（与原文一致）", preview))
        elif len(src) >= 24:
            ratio = len(cleaned) / max(len(src), 1)
            min_ratio = 0.28 if len(src) >= 40 else 0.22
            if ratio < min_ratio or ratio > 3.2:
                issues.append(
                    QAIssue(
                        chapter_href,
                        pid,
                        f"译文长度比例异常(ratio={ratio:.2f})",
                        preview,
                    )
                )
        elif len(src) >= 12:
            ratio = len(cleaned) / max(len(src), 1)
            if len(src) >= 16 and len(cleaned) <= 2:
                issues.append(QAIssue(chapter_href, pid, "疑似严重漏译（译文过短）", preview))
            elif ratio > 3.2 and len(cleaned) >= 42:
                issues.append(
                    QAIssue(
                        chapter_href,
                        pid,
                        f"译文长度比例异常(ratio={ratio:.2f})",
                        preview,
                    )
                )

    return issues


def glossary_pairs(
    glossary: Any,
    *,
    confirmed_only: bool = False,
    include_unlocked_characters: bool = False,
) -> list[tuple[str, str]]:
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
                is_confirmed = bool(val.get("locked") or val.get("source") in ("user", "official_web"))
                if confirmed_only and not is_confirmed:
                    if not (include_unlocked_characters and section == "characters"):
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

    dense_de_short = 16 <= len(zh) <= 55 and de_count >= 5 and (de_count / len(zh)) >= 0.14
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
        hints.append("疑似日式语序直译（如“，是因为……/我是……的/睁开眼皮/做到这里”），建议改按中文轻小说自然语序重顺")

    if len(_SIMILE_REPEAT_RE.findall(zh)) >= 2:
        hints.append("比况词（“似的/的样子”）同段复沓，建议改用精准动词或具象白描")

    if len(_CLICHE_VOCAB_RE.findall(zh)) >= 2:
        hints.append("浮夸套词堆砌（如“一抹/眸底/眼底闪过/勾起唇角”），建议删净虚词改以具体细节落笔")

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


_KANA_ISSUE_RE = re.compile(r"^疑似残留日文假名\((\d+)字\)$")
_RATIO_ISSUE_RE = re.compile(r"^译文长度比例异常\(ratio=([0-9.]+)\)$")


def qa_issue_signature(reason: str) -> tuple[str, float | None]:
    """Normalize a QA issue reason into (category_key, optional_numeric_severity)."""
    m = _KANA_ISSUE_RE.match(reason)
    if m:
        return "疑似残留日文假名", float(m.group(1))
    m = _RATIO_ISSUE_RE.match(reason)
    if m:
        ratio = float(m.group(1))
        dist = max(0.22 - ratio, ratio - 3.2, 0.0)
        return "译文长度比例异常", dist
    return reason, None


def critic_fix_is_acceptable(
    before_qa: Iterable[str],
    after_qa: Iterable[str],
    before_style_count: int,
    after_style_count: int,
) -> bool:
    """Reject Critic rewrites that add/worsen QA issues while allowing partial improvements."""
    before_list = list(before_qa)
    after_list = list(after_qa)
    if len(after_list) > len(before_list):
        return False

    before_map: dict[str, float | None] = {}
    for reason in before_list:
        cat, sev = qa_issue_signature(reason)
        prev = before_map.get(cat)
        if prev is None or (sev is not None and sev > prev):
            before_map[cat] = sev

    for reason in after_list:
        cat, sev = qa_issue_signature(reason)
        if cat not in before_map:
            return False
        before_sev = before_map[cat]
        if sev is not None and before_sev is not None and sev > before_sev + 1e-6:
            return False

    if not before_list and after_style_count > before_style_count:
        return False
    return True


def needs_critic_review(
    paragraphs: Iterable[ParagraphItem],
    translated_map: dict[str, str],
    glossary: Any = None,
    *,
    confirmed_only: bool = False,
    include_unlocked_characters: bool = False,
) -> list[str]:
    """Fast deterministic quality gate returning PIDs that merit LLM Critic review."""
    names = glossary_pairs(
        glossary,
        confirmed_only=confirmed_only,
        include_unlocked_characters=include_unlocked_characters,
    )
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


_TITLE_TRIM_RE = re.compile(r"[\s　:：\-—─―·・.．、。!！?？「」『』《》【】\[\]()（）]+")
_TOC_TRAILING_PAGE_RE = re.compile(r"[\s　.．・…\-—]+(?:[0-9０-９]{1,4})$")
_CHAPTER_PREFIX_RE = re.compile(
    r"^(第[一二三四五六七八九十百千万〇零0-9０-９]+[章話部節幕巻回篇]|"
    r"プロローグ|エピローグ|序章|終章|幕間|あとがき|外伝|番外編)"
)
_HONORIFIC_SCAN_RE = re.compile(
    r"([\u4E00-\u9FFF々\u30A0-\u30FFー]{1,6})(先輩|くん|さん|ちゃん|お姉さん|姉さん|お兄さん|兄さん|先生)"
)
_GENERIC_HONORIFIC_BASES = {
    "皆", "みな", "奥", "お客", "客", "店員", "お父", "お母", "父", "母", "お姉", "お兄",
    "姉", "兄", "おじ", "おば", "お爺", "お婆", "彼", "彼女", "誰", "自分", "相手",
    "先輩", "後輩", "先生", "生徒", "友達", "友人", "家族", "大人", "子供", "子ども",
    "一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "何", "別", "他", "今",
}
_HONORIFIC_ZH_BUCKETS: dict[str, tuple[tuple[str, str], ...]] = {
    "先輩": (("学长", "{b}学长"), ("学姐", "{b}学姐"), ("前辈", "{b}前辈")),
    "くん": (("君", "{b}君"), ("同学", "{b}同学"), ("阿X", "阿{b}"), ("小X", "小{b}")),
    "さん": (("小姐", "{b}小姐"), ("先生", "{b}先生"), ("同学", "{b}同学"), ("桑", "{b}桑")),
    "ちゃん": (("酱", "{b}酱"), ("小X", "小{b}"), ("阿X", "阿{b}")),
    "姉さん": (("姐姐", "{b}姐姐"), ("大姐", "{b}大姐"), ("姐", "{b}姐")),
    "お姉さん": (("姐姐", "{b}姐姐"), ("大姐", "{b}大姐"), ("姐", "{b}姐")),
    "兄さん": (("哥哥", "{b}哥哥"), ("大哥", "{b}大哥"), ("哥", "{b}哥")),
    "お兄さん": (("哥哥", "{b}哥哥"), ("大哥", "{b}大哥"), ("哥", "{b}哥")),
    "先生": (("老师", "{b}老师"), ("医生", "{b}医生"), ("先生", "{b}先生")),
}
_JP_BOOK_QUOTE_RE = re.compile(r"『([^『』\n]{2,20})』")
_ZH_BOOK_QUOTE_RE = re.compile(r"[《‘]([^《》‘’\n]{2,24})[》’]")


def _norm_title_jp(text: str) -> str:
    cleaned = _TOC_TRAILING_PAGE_RE.sub("", (text or "").strip())
    return _TITLE_TRIM_RE.sub("", cleaned)


def _norm_title_zh(text: str) -> str:
    return _TITLE_TRIM_RE.sub("", (text or "").strip())


def _extract_primary_heading(chapter: ChapterDoc) -> ParagraphItem | None:
    for p in chapter.paragraphs[:5]:
        if p.tag_name in ("h1", "h2", "h3"):
            return p
    for p in chapter.paragraphs[:3]:
        if TXT_CHAPTER_HEADING_RE.match(p.text.strip()):
            return p
    if chapter.paragraphs and len(chapter.paragraphs[0].text.strip()) <= 40:
        return chapter.paragraphs[0]
    return None


def _build_zh_base_map(glossary: Any) -> dict[str, set[str]]:
    raw = getattr(glossary, "glossary", glossary) if glossary is not None else {}
    if not isinstance(raw, dict):
        return {}
    mapping: dict[str, set[str]] = {}
    for jp_key, val in (raw.get("characters") or {}).items():
        if not isinstance(val, dict):
            continue
        zh = str(val.get("zh_name") or "").strip()
        if not zh:
            continue
        zh_stems: set[str] = {zh}
        compact_zh = re.sub(r"[\s　]+", "", zh)
        if len(compact_zh) == 4 and re.match(r"^[\u4E00-\u9FFF]+$", compact_zh):
            zh_stems.update({compact_zh[:2], compact_zh[2:]})
        elif len(compact_zh) == 3 and re.match(r"^[\u4E00-\u9FFF]+$", compact_zh):
            zh_stems.update({compact_zh[:2], compact_zh[1:]})
        jp_keys = {jp_key.strip(), re.sub(r"[\s　]+", "", jp_key.strip())}
        compact_jp = re.sub(r"[\s　]+", "", jp_key.strip())
        if len(compact_jp) == 4 and re.match(r"^[\u4E00-\u9FFF]+$", compact_jp):
            jp_keys.update({compact_jp[:2], compact_jp[2:]})
        elif len(compact_jp) == 3 and re.match(r"^[\u4E00-\u9FFF]+$", compact_jp):
            jp_keys.add(compact_jp[:2])
        for alias in val.get("aliases") or []:
            if isinstance(alias, str) and alias.strip():
                jp_keys.add(alias.strip())
        for jk in jp_keys:
            if jk:
                mapping.setdefault(jk, set()).update(zh_stems)
    return mapping


def audit_book_consistency(
    chapters: list[ChapterDoc],
    final_maps: dict[str, dict[str, str]],
    glossary: Any = None,
) -> list[QAIssue]:
    """Pre-pack whole-book consistency audit: TOC vs chapter headings, cross-chapter honorifics, 『…』 terms, and glossary drift."""
    if not chapters or not final_maps:
        return []

    issues: list[QAIssue] = []
    toc_chapters: list[ChapterDoc] = []
    body_chapters: list[ChapterDoc] = []
    for ch in chapters:
        kind = classify_chapter_kind(ch)
        if kind == "toc":
            toc_chapters.append(ch)
        elif kind == "story":
            body_chapters.append(ch)

    # 1. TOC vs body chapter heading consistency
    if toc_chapters and body_chapters:
        heading_by_jp: dict[str, tuple[str, str, str, str]] = {}
        heading_by_prefix: dict[str, list[tuple[str, str, str, str]]] = {}
        for ch in body_chapters:
            fmap = final_maps.get(ch.href) or {}
            hp = _extract_primary_heading(ch)
            if hp is None:
                continue
            zh_h = str(fmap.get(hp.pid) or "").strip()
            if not zh_h:
                continue
            norm_jp = _norm_title_jp(hp.text)
            if not norm_jp:
                continue
            rec = (ch.href, hp.pid, hp.text.strip(), zh_h)
            heading_by_jp.setdefault(norm_jp, rec)
            pm = _CHAPTER_PREFIX_RE.match(norm_jp)
            if pm:
                heading_by_prefix.setdefault(pm.group(1), []).append(rec)

        for toc_ch in toc_chapters:
            toc_map = final_maps.get(toc_ch.href) or {}
            for p in toc_ch.paragraphs:
                toc_zh = str(toc_map.get(p.pid) or "").strip()
                if not toc_zh:
                    continue
                norm_toc_jp = _norm_title_jp(p.text)
                if not norm_toc_jp:
                    continue
                matched = heading_by_jp.get(norm_toc_jp)
                if matched is None:
                    pm = _CHAPTER_PREFIX_RE.match(norm_toc_jp)
                    if pm and len(heading_by_prefix.get(pm.group(1), [])) == 1:
                        cand = heading_by_prefix[pm.group(1)][0]
                        if _norm_title_jp(cand[2]) == norm_toc_jp or (
                            len(norm_toc_jp) > len(pm.group(1))
                            and norm_toc_jp[len(pm.group(1)):] in _norm_title_jp(cand[2])
                        ):
                            matched = cand
                if matched is None:
                    continue
                body_href, body_pid, _, body_zh = matched
                if _norm_title_zh(toc_zh) != _norm_title_zh(body_zh):
                    issues.append(
                        QAIssue(
                            chapter_href=toc_ch.href,
                            pid=p.pid,
                            reason=f"跨章目录标题不一致：目录译为「{toc_zh}」，正文 {body_href}/{body_pid} 译为「{body_zh}」",
                            text_preview=toc_zh[:60],
                        )
                    )

    # 2. Cross-chapter honorific/address rendering drift (e.g. 真田先輩 -> 真田学长 vs 真田前辈)
    zh_base_map = _build_zh_base_map(glossary)
    # key: (base_jp, jp_suffix) -> dict[bucket_label, (chapter_href, pid, sample_rendering)]
    hon_observations: dict[tuple[str, str], dict[str, tuple[str, str, str]]] = {}
    hon_chapters: dict[tuple[str, str], set[str]] = {}

    # 3. Cross-chapter 『…』 bracketed term rendering drift
    quote_observations: dict[str, dict[str, tuple[str, str]]] = {}

    for ch in body_chapters:
        fmap = final_maps.get(ch.href) or {}
        for p in ch.paragraphs:
            zh = str(fmap.get(p.pid) or "").strip()
            if not zh:
                continue
            jp = p.text

            for m in _HONORIFIC_SCAN_RE.finditer(jp):
                base_jp, jp_suf = m.group(1), m.group(2)
                if base_jp in _GENERIC_HONORIFIC_BASES:
                    continue
                if len(base_jp) == 1 and not (base_jp in zh_base_map or re.match(r"^[\u4E00-\u9FFF]$", base_jp)):
                    continue
                cand_zh_bases = set(zh_base_map.get(base_jp) or set())
                if re.match(r"^[\u4E00-\u9FFF々]+$", base_jp):
                    cand_zh_bases.add(base_jp)
                if not cand_zh_bases:
                    continue
                buckets = _HONORIFIC_ZH_BUCKETS.get(jp_suf, ())
                key = (base_jp, jp_suf)
                hon_chapters.setdefault(key, set()).add(ch.href)
                # Prefer longer zh_base and longer bucket first (e.g. 姐姐 before 姐)
                for zh_b in sorted(cand_zh_bases, key=len, reverse=True):
                    matched_bucket: tuple[str, str] | None = None
                    for label, tmpl in buckets:
                        form = tmpl.format(b=zh_b)
                        if form in zh:
                            matched_bucket = (label, form)
                            break
                    if matched_bucket is not None:
                        label, form = matched_bucket
                        obs = hon_observations.setdefault(key, {})
                        obs.setdefault(label, (ch.href, p.pid, form))
                        break

            jp_quotes = _JP_BOOK_QUOTE_RE.findall(jp)
            if len(jp_quotes) == 1:
                zh_quotes = _ZH_BOOK_QUOTE_RE.findall(zh)
                if len(zh_quotes) == 1:
                    jq = jp_quotes[0].strip()
                    zq = zh_quotes[0].strip()
                    if jq and zq:
                        quote_observations.setdefault(jq, {}).setdefault(zq, (ch.href, p.pid))

    for (base_jp, jp_suf), obs in hon_observations.items():
        if len(hon_chapters.get((base_jp, jp_suf), ())) < 2 or len(obs) < 2:
            continue
        # Only flag if renderings come from at least 2 distinct chapters
        distinct_ch = {rec[0] for rec in obs.values()}
        if len(distinct_ch) < 2:
            continue
        entries_sorted = list(obs.values())
        first_href, first_pid, first_form = entries_sorted[0]
        second_href, second_pid, second_form = entries_sorted[1]
        issues.append(
            QAIssue(
                chapter_href=second_href,
                pid=second_pid,
                reason=(
                    f"跨章称谓译法不一致：「{base_jp}{jp_suf}」在 {first_href} 译作“{first_form}”，"
                    f"在 {second_href} 译作“{second_form}”"
                ),
                text_preview=f"{first_form} / {second_form}",
            )
        )

    for jq, obs in quote_observations.items():
        if len(obs) < 2:
            continue
        distinct_ch = {rec[0] for rec in obs.values()}
        if len(distinct_ch) < 2:
            continue
        items = list(obs.items())
        (z1, (h1, _)), (z2, (h2, p2)) = items[0], items[1]
        issues.append(
            QAIssue(
                chapter_href=h2,
                pid=p2,
                reason=f"跨章专名译法不一致：「『{jq}』」在 {h1} 译作“{z1}”，在 {h2} 译作“{z2}”",
                text_preview=f"{z1} / {z2}",
            )
        )

    # 4. Unlocked glossary cross-chapter drift (locked/official entries are already checked per-paragraph)
    raw_gloss = getattr(glossary, "glossary", glossary) if glossary is not None else {}
    if isinstance(raw_gloss, dict) and len(body_chapters) >= 2:
        for section in ("characters", "terms"):
            for jp_key, val in (raw_gloss.get(section) or {}).items():
                if not isinstance(val, dict):
                    continue
                if val.get("locked") or val.get("source") in ("user", "official_web"):
                    continue
                zh_name = str(val.get("zh_name") or "").strip()
                if len(jp_key) < 2 or len(zh_name) < 2:
                    continue
                hit_ch: list[str] = []
                miss_rec: tuple[str, str, str] | None = None
                for ch in body_chapters:
                    fmap = final_maps.get(ch.href) or {}
                    ch_hit = False
                    ch_miss: tuple[str, str, str] | None = None
                    for p in ch.paragraphs:
                        zh = str(fmap.get(p.pid) or "").strip()
                        if not zh or not _jp_term_present(jp_key, p.text):
                            continue
                        if zh_name in zh:
                            ch_hit = True
                        elif ch_miss is None:
                            ch_miss = (ch.href, p.pid, zh[:60])
                    if ch_hit:
                        hit_ch.append(ch.href)
                    elif ch_miss is not None and miss_rec is None:
                        miss_rec = ch_miss
                if hit_ch and miss_rec is not None:
                    m_href, m_pid, m_prev = miss_rec
                    issues.append(
                        QAIssue(
                            chapter_href=m_href,
                            pid=m_pid,
                            reason=f"跨章词表译法分裂：「{jp_key}」在 {hit_ch[0]} 译作“{zh_name}”，但在本章未保持一致",
                            text_preview=m_prev,
                        )
                    )

    return issues
