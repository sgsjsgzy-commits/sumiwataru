"""澄渡 · Sumiwataru — Prompt builders for glossary extraction, web lore disambiguation, fused/3-stage translation, critic, and summary."""

from __future__ import annotations

from typing import Any

from .config import STYLE_PRESETS
from .epub_io import ParagraphItem


NARRATIVE_GUIDE = (
    "沿着本段叙述者的视线写。辨清动作的施受、否定、推测和时间先后，"
    "只交代此刻人物已经知道的事。原文刻意隐去的人名、动机与谜底也留给读者。\n"
    "对白先听两人怎么称呼彼此，再定遣词。改口、敬语转随意、欲言又止都值得留下；"
    "同一件信物或一句约定再出现时，照应前文的用字。\n"
    "动作急时让动词先落地，迟疑处给停顿留位置。读一遍中文，删去原文无据的心理解释、"
    "比喻和语气修饰。示例只供揣摩笔法。"
)


def paragraph_context(
    paragraphs: list[ParagraphItem], cache: dict[str, dict[str, Any]],
    start: int, limit: int, previous: list[tuple[str, str]],
) -> tuple[list[str], list[str]]:
    """Keep source and translation aligned, including across a chapter boundary."""
    if limit <= 0:
        return [], []
    pairs = previous[-(limit - start):] if start < limit else []
    for p in paragraphs[max(0, start - limit):start]:
        pairs.append((p.text, (cache.get(p.pid) or {}).get("final") or "（此段暂无定稿）"))
    return [jp for jp, _ in pairs], [zh for _, zh in pairs]


def resolve_style_preset(style_cfg: dict[str, Any] | str | None = None) -> tuple[str, str, list[dict[str, str]]]:
    """Return (preset_name, formatted_principles, few_shot_examples), including custom_principles."""
    if isinstance(style_cfg, str):
        active = style_cfg
        cfg_dict: dict[str, Any] = {"active_preset": active}
    else:
        cfg_dict = style_cfg or {}
        active = str(cfg_dict.get("active_preset") or "lucid_grace")

    presets = cfg_dict.get("presets") or {}
    chosen = presets.get(active) or STYLE_PRESETS.get(active) or STYLE_PRESETS["lucid_grace"]

    name = str(chosen.get("name", active))
    principles = list(chosen.get("principles") or [])
    if principles:
        lines = [f"{i}. {line}" for i, line in enumerate(principles, 1)]
    else:
        lines = [str(chosen.get("description", "清澈、灵动、忠实原意的现代汉语文学译笔。")).strip()]

    custom_raw = cfg_dict.get("custom_principles")
    if isinstance(custom_raw, str) and custom_raw.strip():
        for extra in custom_raw.strip().splitlines():
            clean_extra = extra.strip()
            if clean_extra:
                lines.append(f"{len(lines) + 1}. {clean_extra}")
    elif isinstance(custom_raw, list):
        for extra in custom_raw:
            clean_extra = str(extra).strip()
            if clean_extra:
                lines.append(f"{len(lines) + 1}. {clean_extra}")

    voice_guide = "\n".join([*lines, NARRATIVE_GUIDE])
    examples = list(chosen.get("few_shot_examples") or [])
    return name, voice_guide, examples


def split_text_for_extraction(
    chapter_text: str,
    window_chars: int = 14000,
    overlap_chars: int = 500,
) -> list[str]:
    """Split into bounded windows, preferring nearby paragraph ends and keeping the overlap."""
    text = chapter_text.strip()
    if window_chars <= 0:
        raise ValueError("window_chars must be positive")
    overlap = min(max(0, overlap_chars), window_chars - 1)
    windows = []
    start = 0
    while start < len(text):
        end = min(start + window_chars, len(text))
        if end < len(text):
            # A heading on its own is poor context when followed by a very long paragraph.
            boundary = text.rfind("\n", start + max(overlap, window_chars // 2), end)
            if boundary >= 0:
                end = boundary + 1
        windows.append(text[start:end])
        if end == len(text):
            break
        start = end - overlap
    return windows


def _format_paragraphs_block(paragraphs: list[ParagraphItem]) -> str:
    return "\n".join(f"[{p.pid}] {p.text}" for p in paragraphs)


def _format_context_lines(context: list[str] | str | None, empty_label: str) -> str:
    if isinstance(context, str):
        return context.strip() or empty_label
    if context:
        cleaned = [str(line).strip() for line in context if str(line).strip()]
        if cleaned:
            return "\n".join(cleaned)
    return empty_label


def _format_examples_block(examples: list[dict[str, str]]) -> str:
    lines = [
        f"- 日文：{ex.get('jp', '')}\n  译笔：{ex.get('zh', '')}"
        for ex in examples
        if ex.get("jp") or ex.get("zh")
    ]
    return "\n".join(lines) if lines else "（无）"


def build_glossary_extract_prompts(
    chapter_text: str,
    existing_glossary_text: str,
    recent_summaries: str,
    book_title: str = "",
) -> tuple[str, str]:
    """Build prompts for Pass 0 character/term extraction with confidence and search hints."""
    system_prompt = (
        "你是资深日本轻小说文学编辑。请从给定章节正文窗口中，准确提炼新出场或需统一的"
        "人物档案（译名、性别、第一人称自称、说话口吻、互称关系）与专有名词（道具、技能、魔法、地名、组织、称号等）。\n"
        "重要规则：\n"
        "1. 只依据原文事实抽取，不得臆造未出现的设定。\n"
        "2. 对于可能是已连载/动画化/官方引进作品的角色名、或片假名音译/自造奇幻词/难定译名的专有名词，"
        "请把 confidence 设为 \"uncertain\"，并在 search_hint 中给出便于联网核对官方译名的检索线索。\n"
        "3. 输出严格 JSON，不要包含额外解释。"
    )

    title_line = f"【作品名】{book_title}\n\n" if book_title else ""
    user_prompt = f"""{title_line}结合前章摘要与已有设定表，提取本窗口中新出现或需补充的人物与术语。

【前章摘要】
{recent_summaries or "（暂无）"}

{existing_glossary_text or "（当前暂无已记录词表）"}

返回严格 JSON：
{{
  "characters": {{
    "日文人名": {{
      "zh_name": "自然贴切的简体中文译名",
      "gender": "男 / 女 / 未知",
      "first_person": "俺 / 僕 / 私 / あたし 等（未出现则留空）",
      "speech_style": "简短点出说话节奏、敬语层次与性格温度",
      "notes": "人物关系与互称",
      "confidence": "high 或 uncertain（若疑似有官方固定译名或读音存疑则填 uncertain）",
      "search_hint": "联网检索辅助关键词（如作品名+角色名）"
    }}
  }},
  "terms": {{
    "日文术语": {{
      "zh_name": "中文暂译名",
      "category": "item / skill / magic / place / org / title / term",
      "confidence": "high 或 uncertain（专有物品、招式、地名等难定官方译法时填 uncertain）",
      "search_hint": "联网检索辅助关键词",
      "notes": "简短语境说明"
    }}
  }}
}}

--- 日文章节正文 ---
{chapter_text}
"""
    return system_prompt, user_prompt


def build_lore_disambiguation_prompts(
    jp_term: str,
    category: str,
    book_title: str,
    candidates: list[Any],
) -> tuple[str, str]:
    """Build prompts to disambiguate and verify official Chinese translations from online search candidates."""
    system_prompt = (
        "你是轻小说官方译名考据编辑。请严格依据提供的联网检索候选结果，"
        "判断是否存在可信的官方中文译名或社区通行定译。\n"
        "规则：\n"
        "1. 只有当候选标题/摘要明确指向同一作品或同一日文词条时，才判定 found=true。\n"
        "2. 若检索结果无关、互相矛盾或无法确认，必须返回 found=false，严禁脑补或硬凑译名。\n"
        "3. 输出严格 JSON。"
    )

    cand_lines: list[str] = []
    for idx, c in enumerate(candidates or [], 1):
        if isinstance(c, dict):
            title = c.get("title", "")
            zh_name = c.get("zh_name", "")
            source = c.get("source", "")
            url = c.get("url", "")
            snippet = c.get("snippet", "")
            score = c.get("score", "")
        else:
            title = getattr(c, "title", "")
            zh_name = getattr(c, "zh_name", "")
            source = getattr(c, "source", "")
            url = getattr(c, "url", "")
            snippet = getattr(c, "snippet", "")
            score = getattr(c, "score", "")
        cand_lines.append(
            f"[{idx}] 来源:{source} | 标题:{title} | 候选中文名:{zh_name} | 匹配度:{score}\n"
            f"    URL: {url}\n"
            f"    摘要: {snippet}"
        )

    candidates_block = "\n".join(cand_lines) if cand_lines else "（无候选结果）"
    user_prompt = f"""请核对以下日文词条是否有可靠的官方/通行简体中文译名：

- 作品名：{book_title or "（未提供）"}
- 日文词条：{jp_term}
- 词条类别：{category}

【联网候选结果】
{candidates_block}

返回严格 JSON：
{{
  "found": true,
  "zh_name": "确认的简体中文译名（若 found=false 则留空）",
  "source_url": "最可信的证据 URL",
  "reason": "简短判断依据"
}}
"""
    return system_prompt, user_prompt


def build_fused_translate_prompts(
    paragraphs: list[ParagraphItem],
    glossary_text: str,
    recent_summaries: str,
    context_before_jp: list[str] | str,
    context_before_zh: list[str] | str,
    style_cfg: dict[str, Any] | str | None = None,
) -> tuple[str, str]:
    """Build single-pass high-quality prompt fusing faithful subject resolution, style principles, and few-shot."""
    preset_name, voice_guide, examples = resolve_style_preset(style_cfg)
    examples_block = _format_examples_block(examples)

    system_prompt = (
        f"你是兼具精准日语功底与文字灵气的资深轻小说译者，正在执行【{preset_name}】高质量一次成稿翻译。\n"
        "请同时守住【忠实底线】与【文学灵气】：\n"
        "一、忠实与主语清晰：\n"
        "1. 结合敬语、授受动词、视线与前文衔接，自然理顺日语省略的主语、宾语和说话人，确保每句话谁在说、谁在做清晰无疑。\n"
        "2. 严守人名与术语表，不得漏译、合并段落或擅自脑补原文没有的情节。\n"
        "二、文风心法：\n"
        f"{voice_guide}\n"
        "三、排版规范：\n"
        "全程使用中文弯引号（“”）包裹对话，内嵌引用使用单引号（‘’）或书名号（《》），严格按输入段落 ID 一一对应返回 JSON。"
    )

    jp_ctx_block = _format_context_lines(context_before_jp, "（本章开头，暂无前文日文）")
    zh_ctx_block = _format_context_lines(context_before_zh, "（本章开头，暂无前文译文）")

    user_prompt = f"""【语感示范】
{examples_block}

【前章摘要】
{recent_summaries or "（本书开篇，暂无前章摘要）"}

{glossary_text or "（当前暂无已记录的角色或术语表）"}

【前文衔接（日文原句参考）】
{jp_ctx_block}

【前文衔接（已定稿中文，请保持语气、称谓与节奏一脉相承）】
{zh_ctx_block}

【待译段落】
{_format_paragraphs_block(paragraphs)}

按段落 ID 一一对应返回严格 JSON（不要遗漏或合并任何 ID）：
{{
  "P0001": "高质量定稿中文"
}}
"""
    return system_prompt, user_prompt


def build_draft_prompts(
    paragraphs: list[ParagraphItem],
    glossary_text: str,
    recent_summaries: str,
    context_zh: list[str] | str,
    voice_desc: str,
    context_jp: list[str] | str | None = None,
) -> tuple[str, str]:
    """Build Pass 1 faithful draft translation prompts (v4 compatible)."""
    system_prompt = (
        "你是资深日语文学译者，正在执行【初译阶段】。\n"
        "请把重心放在“精准传达原意、理清主语与说话人”：\n"
        "1. 结合敬语、授受动词与前文，自然理顺日语省略的主语和宾语，让每一句谁在说、谁在做都清清楚楚。\n"
        "2. 完整保留原文的细节、伏笔、情绪温度与叙事节奏。\n"
        "3. 统一使用中文弯引号（“”）包裹对话，按段落 ID 输出严格 JSON。"
    )

    context_block = _format_context_lines(context_zh, "（本章开头）")
    jp_block = f"\n【前文日文参考】\n{_format_context_lines(context_jp, '')}\n" if context_jp else ""

    user_prompt = f"""【文风方向】
{voice_desc}

【前章摘要】
{recent_summaries or "（本书开篇，暂无前章摘要）"}

{glossary_text or "（当前暂无已记录的角色或术语表）"}
{jp_block}
【前文衔接（仅供保持人称与语气连贯）】
{context_block}

【待译段落】
{_format_paragraphs_block(paragraphs)}

按段落 ID 返回 JSON 对象：
{{
  "P0001": "中文初译"
}}
"""
    return system_prompt, user_prompt


def build_polish_prompts(
    paragraphs: list[ParagraphItem],
    draft_map: dict[str, str],
    glossary_text: str,
    context_zh: list[str] | str,
    style_cfg: dict[str, Any] | str | None,
    recent_summaries: str = "",
    context_jp: list[str] | None = None,
) -> tuple[str, str]:
    """Build Pass 2 literary polish prompts (v4 compatible)."""
    preset_name, voice_guide, examples = resolve_style_preset(style_cfg)
    examples_block = _format_examples_block(examples)

    system_prompt = (
        f"你是极具文字灵气的中文文学译者，正在将初译打磨成【{preset_name}】定稿。\n"
        "请按以下心法落笔：\n"
        f"{voice_guide}\n"
        "全程使用中文弯引号（“”），严格按输入段落 ID 返回 JSON。"
    )

    paired_lines = [
        f"[{p.pid}] 日文：{p.text}\n[{p.pid}] 初译：{draft_map.get(p.pid, '')}"
        for p in paragraphs
    ]
    context_block = _format_context_lines(context_zh, "（本章开头）")

    user_prompt = f"""【语感示范】
{examples_block}

{glossary_text or "（当前暂无已记录的角色或术语表）"}

【前文衔接】
{recent_summaries}
{_format_context_lines(context_jp, "")}
{context_block}

【待打磨段落】
{chr(10).join(paired_lines)}

返回 JSON 对象（键为段落 ID，值为定稿中文）：
{{
  "P0001": "定稿中文"
}}
"""
    return system_prompt, user_prompt


def build_critic_prompts(
    paragraphs: list[ParagraphItem],
    polished_map: dict[str, str],
    glossary_text: str,
    style_cfg: dict[str, Any] | str | None,
    *,
    recent_summaries: str = "",
    context_jp: list[str] | None = None,
    context_zh: list[str] | None = None,
    review_pids: list[str] | None = None,
    concerns: dict[str, list[str]] | None = None,
) -> tuple[str, str]:
    """Build Pass 2.5 faithfulness & drift critic prompts (v4 compatible)."""
    _, voice_guide, _ = resolve_style_preset(style_cfg)

    system_prompt = (
        "你是文学译本终审编辑。请对照日文原稿轻声默读每一段译文，做三件事：\n"
        "1. 核准原意：确保细节、伏笔、人称、术语表译名与情绪温度和原文丝丝入扣。\n"
        "2. 校准清澈度：让句子保持干净、自然、有呼吸感，把略显刻意、翻译腔或生硬的词换成更轻盈妥帖的表达。\n"
        "3. 点到为止：已经透亮妥帖的段落保持原样，只把确实需要修正的段落写入 fixes 返回 JSON。"
    )

    paired_lines = [
        f"[{p.pid}] 日文：{p.text}\n[{p.pid}] 译稿：{polished_map.get(p.pid, '')}"
        for p in paragraphs
    ]

    user_prompt = f"""【文风准则】
{voice_guide}

{glossary_text or "（当前暂无已记录的角色或术语表）"}

【已有故事线索】
{recent_summaries or "（暂无）"}
{_format_context_lines(context_jp, "")}
{_format_context_lines(context_zh, "")}

【允许修改的段落 ID】
{", ".join(review_pids) if review_pids is not None else "本批全部段落"}
{chr(10).join(f"{pid}　{'、'.join(reasons)}" for pid, reasons in (concerns or {}).items() if reasons)}

【待终审段落】
{chr(10).join(paired_lines)}

返回严格 JSON（若全部妥帖则返回 {{"fixes": {{}}}}）：
{{
  "fixes": {{
    "P0003": "微调后的定稿"
  }}
}}
"""
    return system_prompt, user_prompt


def build_chapter_summary_prompts(chapter_zh_text: str, earlier_notes: str = "") -> tuple[str, str]:
    """Update a chapter summary with the next source-ordered span of its translation."""
    system_prompt = (
        "为下一章的译者写一则简短交接。按时间先后记下本章确立的事件、称呼变化、物件归属、"
        "尚未兑现的约定与眼下各人知情的范围。保留关键原话的措辞，悬而未决的事保持悬而未决。"
        "把本章前段笔记一并收进 100 至 200 字的中文摘要。"
    )
    notes = f"【本章前段笔记】\n{earlier_notes}\n\n" if earlier_notes else ""
    user_prompt = f"{notes}请概括以下章节：\n\n{chapter_zh_text.strip()}"
    return system_prompt, user_prompt
