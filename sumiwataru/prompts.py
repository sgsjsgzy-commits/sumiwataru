"""澄渡 · Sumiwataru — Prompt builders for glossary extraction, web lore disambiguation, fused/3-stage translation, critic, and summary."""

from __future__ import annotations

import json
import re
from typing import Any

from .config import STYLE_PRESETS
from .epub_io import ParagraphItem


NARRATIVE_GUIDE = (
    "【轻小说译笔底层铁律（简 · 信 · 达 · 雅）】\n"
    "- 简：心中理清施受，落笔顺应汉语承前省主语，器物与五官一概不用「它/它们」；砍掉日式因果倒装（……是因为……）、解释壳（我是……的/……的经历/状态）和多余“的”字链，绝不把轻快文库本写沉。\n"
    "- 信：贴紧当下视角人物的呼吸与知情边界，靠敬语松紧、授受方向、否定推测和改口停顿传出心理距离；严防日汉假朋友（お湯=热水而非汤水、床=地板而非睡床、手紙=信而非手纸、勉強=学习、目蓋を開く=睁眼而非睁开眼皮），日常寒暄依情境活译。\n"
    "- 达：忘掉日语语序，把长定语和连环「……的时候/……的话」拆成顺口流水短句；将拟声拟态化成直击感官的分镜微动作，守住单行成段卡点与停顿留白；忌「着。」僵硬收尾与「发出……声音/用……口吻说道」舞台腔。\n"
    "- 雅：遮名可辨地立住角色声纹（句幅、尾音、互称与脑内碎碎念体温），写出真少年少女的活人感与对手戏推拉；双拒网文伪文艺套词（一抹/悄然/不由得/眸底/勾起唇角）与老气散文词（翕动/犹疑/唯独/径直/那一位/予以）。"
)

COMPACT_NARRATIVE_FOOTER = (
    "【底层红线】承前省主语，器物五官禁用「它/它们」；严防假朋友（お湯=热水、床=地板、手紙=信、勉強=学习、目蓋を開く=睁眼）；"
    "忌「着。」收尾、舞台腔与伪文艺/老气词（一抹/悄然/不由得/眸底/勾起唇角/翕动/犹疑/唯独/径直/那一位/予以）。"
)


def paragraph_context(
    paragraphs: list[ParagraphItem], cache: dict[str, dict[str, Any]],
    start: int, limit: int, previous: list[tuple[str, str]],
    *, stage_field: str | None = None,
) -> tuple[list[str], list[str]]:
    """Keep source and translation aligned, including across a chapter boundary."""
    if limit <= 0:
        return [], []
    pairs = previous[-(limit - start):] if start < limit else []
    for p in paragraphs[max(0, start - limit):start]:
        entry = cache.get(p.pid) or {}
        zh = entry.get("final")
        if not zh and stage_field:
            zh = entry.get(stage_field) or entry.get("polished") or entry.get("fused") or entry.get("draft")
        pairs.append((p.text, zh or "（此段暂无定稿）"))
    return [jp for jp, _ in pairs], [zh for _, zh in pairs]


def paragraph_lookahead(
    paragraphs: list[ParagraphItem],
    end: int,
    limit: int = 3,
    next_paragraphs: list[ParagraphItem] | None = None,
) -> list[str]:
    """Return up to `limit` following Japanese paragraphs as read-only lookahead."""
    if limit <= 0:
        return []
    out = [p.text for p in paragraphs[end : end + limit] if p.text]
    if len(out) < limit and next_paragraphs:
        need = limit - len(out)
        out.extend(p.text for p in next_paragraphs[:need] if p.text)
    return out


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
        lines = [str(chosen.get("description", "以简、信、达、雅立骨的轻小说现代汉语译笔。")).strip()]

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

    joined_lines = "\n".join(lines)
    covers_four_pillars = bool(principles) and all(k in joined_lines for k in ("简", "信", "达", "雅"))
    footer = COMPACT_NARRATIVE_FOOTER if covers_four_pillars else NARRATIVE_GUIDE
    voice_guide = "\n".join([*lines, footer])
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


SCENE_BREAK_MARKER = "--- 场景切换（时空/视角或氛围可能转换，切勿输出本分隔行） ---"


def _format_paragraphs_block(paragraphs: list[ParagraphItem]) -> str:
    lines: list[str] = []
    for p in paragraphs:
        if getattr(p, "scene_break_before", False):
            lines.append(SCENE_BREAK_MARKER)
        lines.append(f"[{p.pid}] {p.text}")
    return "\n".join(lines)


def _format_context_lines(context: list[str] | str | None, empty_label: str) -> str:
    if isinstance(context, str):
        return context.strip() or empty_label
    if context:
        cleaned = [str(line).strip() for line in context if str(line).strip()]
        if cleaned:
            return "\n".join(cleaned)
    return empty_label


def _flatten_inline_breaks(text: str) -> str:
    return " / ".join(part.strip() for part in str(text).splitlines() if part.strip())


def _format_paired_context(
    context_jp: list[str] | str | None,
    context_zh: list[str] | str | None,
    empty_label: str = "（本章开头，暂无前文）",
) -> str:
    """Format preceding JP/ZH paragraphs as aligned numbered pairs."""
    jp_list = (
        [str(x).strip() for x in context_jp if str(x).strip()]
        if isinstance(context_jp, list)
        else ([context_jp.strip()] if isinstance(context_jp, str) and context_jp.strip() else [])
    )
    zh_list = (
        [str(x).strip() for x in context_zh if str(x).strip()]
        if isinstance(context_zh, list)
        else ([context_zh.strip()] if isinstance(context_zh, str) and context_zh.strip() else [])
    )
    if not jp_list and not zh_list:
        return empty_label
    if jp_list and zh_list and len(jp_list) == len(zh_list):
        blocks = [
            f"({i}) 日：{_flatten_inline_breaks(jp)}\n    译：{_flatten_inline_breaks(zh)}"
            for i, (jp, zh) in enumerate(zip(jp_list, zh_list), 1)
        ]
        return "\n".join(blocks)
    parts: list[str] = []
    if jp_list:
        parts.append("\n".join(f"({i}) 日：{_flatten_inline_breaks(jp)}" for i, jp in enumerate(jp_list, 1)))
    if zh_list:
        parts.append("\n".join(f"({i}) 译：{_flatten_inline_breaks(zh)}" for i, zh in enumerate(zh_list, 1)))
    return "\n".join(parts) if parts else empty_label


def _format_lookahead_block(context_after_jp: list[str] | str | None) -> str:
    """Format read-only following Japanese lines without PIDs."""
    if isinstance(context_after_jp, str):
        lines = [line.strip() for line in context_after_jp.splitlines() if line.strip()]
    elif isinstance(context_after_jp, list):
        lines = [_flatten_inline_breaks(line) for line in context_after_jp if str(line).strip()]
    else:
        lines = []
    if not lines:
        return ""
    body = "\n".join(f"> {line}" for line in lines)
    return (
        "\n【后文只读预览（仅用于预判块尾说话人、情绪与衔接，严禁翻译或输出以下内容）】\n"
        f"{body}\n"
    )


def _format_examples_block(
    examples: list[dict[str, str]],
    *,
    max_examples: int = 3,
    max_contrastive: int = 1,
) -> str:
    """Render a lean, balanced subset of examples (at most `max_contrastive` bad->good contrasts)."""
    valid = [
        ex for ex in examples
        if str(ex.get("jp") or "").strip() or str(ex.get("zh") or "").strip()
    ]
    if not valid:
        return "（无）"

    chosen: list[dict[str, str]] = []
    if max_examples > 0 and len(valid) > max_examples:
        dialogue = [ex for ex in valid if str(ex.get("jp") or "").strip().startswith(("「", "『"))]
        non_dialogue = [ex for ex in valid if ex not in dialogue]
        if dialogue and non_dialogue:
            chosen.extend(non_dialogue[: max_examples - 1])
            chosen.append(dialogue[0])
            for ex in valid:
                if len(chosen) >= max_examples:
                    break
                if ex not in chosen:
                    chosen.append(ex)
        else:
            chosen = valid[:max_examples]
    else:
        chosen = valid

    blocks: list[str] = []
    contrastive_used = 0
    for ex in chosen:
        jp = str(ex.get("jp") or "").strip()
        zh = str(ex.get("zh") or "").strip()
        bad = str(ex.get("bad") or "").strip()
        if bad and contrastive_used < max_contrastive:
            blocks.append(f"- 日文：{jp}\n  避坑：{bad}\n  活译：{zh}")
            contrastive_used += 1
        else:
            blocks.append(f"- 日文：{jp}\n  活译：{zh}")
    return "\n".join(blocks) if blocks else "（无）"


def build_glossary_extract_prompts(
    chapter_text: str,
    existing_glossary_text: str,
    recent_summaries: str,
    book_title: str = "",
) -> tuple[str, str]:
    """Build prompts for Pass 0 character/term/style-profile extraction with confidence and search hints."""
    system_prompt = (
        "你是资深日系轻小说文库编辑。请从给定章节正文中提炼新出场或需统一的"
        "全书文体定调（style_profile）、人物声纹档案（characters）与专有名词（terms）。\n"
        "要求：\n"
        "1. 严格依据原文事实，不臆造未出现的情节。\n"
        "2. 角色 aliases 填原文中会出现的姓/名/昵称（如 愛川素直 -> [\"素直\", \"愛川\"]），避免后文按简称匹配时丢失人设；"
        "speech_style 直写反差性格、句幅长短、口语习惯与敬平语切换；notes 只写影响称呼距离的关系要点，不写空洞简历。\n"
        "3. style_profile 概括本卷的题材空气感、主视角叙事口吻、对白节奏、关键互称规则与反复意象/双关。\n"
        "4. 疑似已有官方中文译名或难以确译的专词，将 confidence 设为 \"uncertain\" 并给出 search_hint。\n"
        "5. 只输出严格 JSON。"
    )

    title_line = f"【作品名】{book_title}\n\n" if book_title else ""
    user_prompt = f"""{title_line}结合前章摘要与已有设定表，提炼本窗口中的文体定调、人物与术语。

【前章摘要】
{recent_summaries or "（暂无）"}

{existing_glossary_text or "（当前暂无已记录词表）"}

返回严格 JSON：
{{
  "style_profile": {{
    "genre_tone": "作品题材与空气感（如：校园青春恋爱·透明微酸 / 恋爱喜剧·高速吐槽）",
    "narrative_pov": "主视角与独白温度（如：第一人称女高中生贴身独白，细腻克制又带一点小倔强）",
    "dialogue_rhythm": "对白与脑内吐槽的整体节奏特征",
    "address_rules": ["谁如何称呼谁、敬语或平语（仅写已确立的）"],
    "motifs_and_wordplay": ["反复出现的意象、暗号或双关谐音（没有则空数组）"]
  }},
  "characters": {{
    "日文人名": {{
      "zh_name": "自然贴切的简体中文译名",
      "aliases": ["文中常见简称/姓/名/昵称"],
      "gender": "男 / 女 / 未知",
      "first_person": "俺 / 僕 / 私 / あたし 等（未出现则留空）",
      "speech_style": "角色属性与反差、句幅习惯、句尾语气与敬平语层级",
      "notes": "影响称谓距离与对手戏推拉的关系要点",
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
      "notes": "决定中文选词或指代范围的语境要点"
    }}
  }}
}}

--- 日文章节正文 ---
{chapter_text}
"""
    return system_prompt, user_prompt


def build_book_consolidation_prompts(
    book_title: str,
    chapter_digests: list[dict[str, str]],
    raw_glossary: dict[str, Any],
    *,
    term_conflicts: dict[str, list[str]] | None = None,
    style_candidates: list[dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Build prompts for Phase 1.5 whole-book glossary consolidation, style synthesis, and narrative skeleton."""
    system_prompt = (
        "你是日系轻小说全卷统筹责编。各章初次扫描已完成，现在请站在整本书全局视角做一次整合定调：\n"
        "1. 归并同一人物在不同章节被拆出的全名、姓、名、昵称（填入 character_merges，统一归入规范全名并收齐 aliases）；"
        "涉及中后期关系转折或身份揭示时，请按章节写入 relationship_stages（标注最早出现的 from_href），严禁把后期剧透混进全书基础 notes。\n"
        "2. 合并重复术语并消解跨章译名冲突（填入 term_merges / term_resolutions）；凡标记已锁定或官方译名的条目绝不更改其译名。\n"
        "3. 综合全书主要正文章节（而非仅凭序章或单章）定出最终全书 style_profile。\n"
        "4. 构建全书叙事骨架 narrative_skeleton：记录每章主视角 pov、视角切换提示 pov_shifts、简洁无剧透原文脉络 outline、"
        "开篇/章末衔接点，以及贯穿全卷的伏笔物件 foreshadowing_items 与跨章呼应原话 recurring_quotes。\n"
        "5. 只输出严格 JSON。"
    )

    digest_lines: list[str] = []
    for item in chapter_digests:
        href = item.get("href", "")
        title = item.get("title", "")
        excerpt = item.get("excerpt", "")
        digest_lines.append(f"### [{href}] {title}\n{excerpt}")
    digests_block = "\n\n".join(digest_lines) if digest_lines else "（无正文样章）"

    raw_chars = raw_glossary.get("characters") or {}
    raw_terms = raw_glossary.get("terms") or {}
    char_lines = [
        f"- {jp} -> {inf.get('zh_name', jp)} | 简称:{'/'.join(inf.get('aliases') or [])} "
        f"| 性别:{inf.get('gender', '未知')} | 自称:{inf.get('first_person', '')} "
        f"| 口吻:{inf.get('speech_style', '')} | 备注:{inf.get('notes', '')}"
        + (" [已锁定/官方]" if inf.get("locked") or inf.get("source") in ("user", "official_web") else "")
        for jp, inf in list(raw_chars.items())[:80]
    ]
    term_lines = [
        f"- {jp} -> {inf.get('zh_name', jp)} ({inf.get('category', 'term')}) {inf.get('notes', '')}"
        + (" [已锁定/官方]" if inf.get("locked") or inf.get("source") in ("user", "official_web") else "")
        for jp, inf in list(raw_terms.items())[:80]
    ]
    conflict_lines = [
        f"- {jp}: 候选译法 = {', '.join(vals)}"
        for jp, vals in (term_conflicts or {}).items()
        if len(vals) >= 2
    ]
    style_lines = [
        json.dumps(c, ensure_ascii=False)
        for c in (style_candidates or [])[:8]
        if isinstance(c, dict) and any(c.values())
    ]

    user_prompt = f"""【作品名】{book_title or "（未提供）"}

【各正文章节抽样概览】
{digests_block}

【初次扫描人物表（共 {len(raw_chars)} 条）】
{chr(10).join(char_lines) if char_lines else "（暂无）"}

【初次扫描术语表（共 {len(raw_terms)} 条）】
{chr(10).join(term_lines) if term_lines else "（暂无）"}

【跨章候选用词分歧】
{chr(10).join(conflict_lines) if conflict_lines else "（暂无显式冲突）"}

【各章文体初稿参考】
{chr(10).join(style_lines) if style_lines else "（暂无）"}

请返回严格 JSON（若某项无需合并可留空数组或空对象）：
{{
  "style_profile": {{
    "genre_tone": "综合全卷后的作品题材与空气感",
    "narrative_pov": "全卷主视角与独白温度",
    "dialogue_rhythm": "整体对白与吐槽节奏",
    "address_rules": ["全书基准互称规则"],
    "motifs_and_wordplay": ["全书核心意象或双关"]
  }},
  "character_merges": [
    {{
      "canonical": "规范日文全名",
      "merge_from": ["需合并进来的简称/姓/名键名"],
      "zh_name": "统一简体中文译名",
      "aliases": ["文中简称与昵称"],
      "gender": "男 / 女 / 未知",
      "first_person": "俺 / 僕 / 私 / あたし",
      "speech_style": "整合后的完整声纹特征",
      "notes": "开篇即成立的基础关系要点（不含后期剧透）",
      "relationship_stages": [
        {{"from_href": "变化最早发生的章节href", "note": "该章起的称呼或关系变化"}}
      ]
    }}
  ],
  "term_merges": [
    {{"canonical": "规范日文术语", "merge_from": ["重复变体"], "zh_name": "统一中文译名"}}
  ],
  "term_resolutions": {{
    "存在分歧的日文术语": {{"zh_name": "全书统一译名", "category": "term", "notes": "统一依据"}}
  }},
  "narrative_skeleton": {{
    "chapters": [
      {{
        "href": "章节href（必须与上方方括号内完全一致）",
        "pov": "本章主视角人物与人称",
        "pov_shifts": "本章内的视角切换节点（无则留空）",
        "outline": "40-80字概括本章主要事件脉络与气氛走向",
        "opening_hook": "承接上一章的关键线索（首章留空）",
        "ending_hook": "本章结尾的动作、悬念或情绪收束"
      }}
    ],
    "foreshadowing_items": [
      {{"item": "关键伏笔物件或设定", "status": "初始归属或状态", "first_href": "首次出现章节href", "note": "译法或呼应提醒"}}
    ],
    "recurring_quotes": [
      {{"jp": "跨章呼应的关键日文原话", "zh": "建议统一中文定译", "speaker": "说话人", "first_href": "首次出现章节href", "note": "呼应场景说明"}}
    ]
  }}
}}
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
    *,
    context_after_jp: list[str] | str | None = None,
) -> tuple[str, str]:
    """Build single-pass high-quality prompt fusing faithful subject resolution, style principles, and lean few-shot."""
    preset_name, voice_guide, examples = resolve_style_preset(style_cfg)
    examples_block = _format_examples_block(examples, max_examples=3, max_contrastive=1)

    system_prompt = (
        f"你是口碑极佳的日系轻小说文库译者，正在以【{preset_name}】执行一次成稿翻译。\n"
        "下笔按三步走：先吃透每段省略的主语、施受、敬语温度与潜台词；再彻底忘掉日语语序，直接用年轻顺口的中文轻小说母语直写（顺应承前省略、杜绝器物「它/它们」与生硬直译）；最后轻声默读，削去翻译腔与书面疙瘩，留住少年少女的脑内碎碎念、活人声纹、分镜微动作与单行卡点。\n"
        f"{voice_guide}\n"
        "格式铁律：严格遵守词表锁定译名；对话用中文弯引号（“”），内嵌引用用单引号（‘’）或书名号（《》）；按输入段落 ID 一一对应返回严格 JSON，绝不漏段、合并或翻译预览行。"
    )

    paired_ctx_block = _format_paired_context(context_before_jp, context_before_zh, "（本章开头，暂无前文）")
    lookahead_block = _format_lookahead_block(context_after_jp)

    user_prompt = f"""【语感示范（仅揣摩中文呼吸与分镜节奏）】
{examples_block}

【前章摘要】
{recent_summaries or "（本书开篇，暂无前章摘要）"}

{glossary_text or "（当前暂无已记录的角色或术语表）"}

【前文衔接（已定稿日汉对照，请保持人称、称谓与呼吸连贯）】
{paired_ctx_block}

【待译段落】
{_format_paragraphs_block(paragraphs)}
{lookahead_block}
按【待译段落】中的段落 ID 一一对应返回严格 JSON（不要遗漏、合并任何 ID，切勿输出预览或分隔行）：
{{
  "P0001": "清透鲜活的轻小说定稿中文"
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
    *,
    context_after_jp: list[str] | str | None = None,
) -> tuple[str, str]:
    """Build Pass 1 faithful draft translation prompts (v4 compatible)."""
    system_prompt = (
        "你是资深日系轻小说译者，正在执行【初译】阶段。\n"
        "本阶段核心目标是「准、顺、活」：先把原意吃透，同时保住轻小说鲜活底色，不压平成干瘪机翻：\n"
        "1. 借敬语松紧、授受方向与上下文锁准动作施受、说话人、细节、时长与否定推测，严守词表译名，严防日汉假朋友（お湯≠汤水、床≠床、手紙≠手纸），绝不脑补原文未写的因果。\n"
        "2. 落笔顺应汉语承前省略，不堆砌「我/他/她」与器物五官「它/它们」，直接拆开日语长定语与倒装因果。\n"
        "3. 初译就保留主角吐槽口吻、对白尾音分寸、拟声微动作与单行短句节拍，为润色留出好胚子。\n"
        "4. 对话使用中文弯引号（“”），内嵌引用使用单引号（‘’）或书名号（《》），按段落 ID 返回严格 JSON。"
    )

    paired_ctx_block = _format_paired_context(context_jp, context_zh, "（本章开头，暂无前文）")
    lookahead_block = _format_lookahead_block(context_after_jp)

    user_prompt = f"""【文风方向】
{voice_desc}

【前章摘要】
{recent_summaries or "（本书开篇，暂无前章摘要）"}

{glossary_text or "（当前暂无已记录的角色或术语表）"}

【前文衔接（已定稿日汉对照，仅供保持人称与语气连贯）】
{paired_ctx_block}

【待译段落】
{_format_paragraphs_block(paragraphs)}
{lookahead_block}
按【待译段落】中的段落 ID 返回 JSON 对象（切勿输出预览或分隔行）：
{{
  "P0001": "准确顺畅的中文初译"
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
    *,
    context_after_jp: list[str] | str | None = None,
) -> tuple[str, str]:
    """Build Pass 2 literary polish prompts (v4 compatible)."""
    preset_name, voice_guide, examples = resolve_style_preset(style_cfg)
    examples_block = _format_examples_block(examples, max_examples=3, max_contrastive=1)

    system_prompt = (
        f"你是王牌日系轻小说文库主编，正在把初译稿按【{preset_name}】打磨成让人翻页停不下来的出版级中文定稿。\n"
        "请并看日文原句与初译：你不是在做保守勘误，而是要彻底洗掉残留的翻译腔、书面报告腔与死板舞台腔，让每一句都像中文原生精品轻小说般自然流动。\n"
        "重点盯紧四件事：削掉多余代词与「它/它们」（简）、守死原意细节与假朋友零误译（信）、拆顺日语语序并唤醒分镜微动作（达）、立住少年少女遮名可辨的对白声纹与脑内吐槽体温（雅）。\n"
        f"{voice_guide}\n"
        "对话用中文弯引号（“”），内嵌引用用单引号（‘’）或书名号（《》），按段落 ID 返回严格 JSON。"
    )

    paired_lines: list[str] = []
    for p in paragraphs:
        if getattr(p, "scene_break_before", False):
            paired_lines.append(SCENE_BREAK_MARKER)
        paired_lines.append(f"[{p.pid}] 日文：{p.text}\n[{p.pid}] 初译：{draft_map.get(p.pid, '')}")
    paired_ctx_block = _format_paired_context(context_jp, context_zh, "（本章开头，暂无前文）")
    lookahead_block = _format_lookahead_block(context_after_jp)

    user_prompt = f"""【语感示范（仅揣摩中文呼吸与分镜节奏）】
{examples_block}

【前章摘要】
{recent_summaries or "（本书开篇，暂无前章摘要）"}

{glossary_text or "（当前暂无已记录的角色或术语表）"}

【前文衔接（已定稿日汉对照）】
{paired_ctx_block}

【待打磨段落】
{chr(10).join(paired_lines)}
{lookahead_block}
返回 JSON 对象（键为【待打磨段落】中的段落 ID，值为轻小说定稿中文）：
{{
  "P0001": "出版级轻小说定稿"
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
    context_after_jp: list[str] | str | None = None,
    review_pids: list[str] | None = None,
    concerns: dict[str, list[str]] | None = None,
    neighbor_radius: int = 2,
) -> tuple[str, str]:
    """Build Pass 2.5 faithfulness & drift critic prompts with focused local review windows."""
    _, voice_guide, _ = resolve_style_preset(style_cfg)

    system_prompt = (
        "你是资深轻小说文库终审编辑。请对照日文原稿轻声默读译文，从【简 · 信 · 达 · 雅】四维做精准精修。\n"
        "处理原则：\n"
        "1. 优先彻底修好【重点复核与告警】中标出的硬错（词表漏译、时长/改口/推测偏差、假名残留、日汉假朋友）与翻译腔病灶（倒装因果、连串的字、舞台腔如「用……口吻说道/发出……声音」、老气书面词）；改写翻译腔时请果断按中文母语重顺整句，不要只抠换一两个字却留着僵硬语序。\n"
        "2. 仅修改【允许修改的段落 ID】中确有问题或读来拗口的段落并写入 fixes；标为（邻句参考）的段落与已经清透鲜活的段落原样保留。\n"
        "3. 严禁把鲜活的少年少女吐槽、口语停顿、单行留白“修”成端着架子的书面腔，且禁止改出新的假名残留、引号失衡或词表偏差。"
    )

    review_set = set(review_pids) if review_pids is not None else None
    focus_window = review_set is not None and 0 < len(review_set) < len(paragraphs)
    keep_indices: set[int] = set()
    if focus_window:
        radius = max(0, int(neighbor_radius))
        for idx, p in enumerate(paragraphs):
            if p.pid in review_set:
                for pos in range(max(0, idx - radius), min(len(paragraphs), idx + radius + 1)):
                    keep_indices.add(pos)

    paired_lines: list[str] = []
    last_emitted = -1
    for idx, p in enumerate(paragraphs):
        if focus_window and idx not in keep_indices:
            continue
        if focus_window and last_emitted != -1 and idx > last_emitted + 1:
            paired_lines.append("...（中间未告警段落已省略）...")
        if getattr(p, "scene_break_before", False):
            paired_lines.append(SCENE_BREAK_MARKER)
        if focus_window and p.pid not in review_set:
            paired_lines.append(f"（邻句参考）日文：{p.text}\n（邻句参考）译稿：{polished_map.get(p.pid, '')}")
        else:
            paired_lines.append(f"[{p.pid}] 日文：{p.text}\n[{p.pid}] 译稿：{polished_map.get(p.pid, '')}")
        last_emitted = idx

    concern_lines = [
        f"- {pid}：{'；'.join(reasons)}"
        for pid, reasons in (concerns or {}).items()
        if reasons
    ]
    concerns_block = "\n".join(concern_lines) if concern_lines else "（无自动告警）"

    paired_ctx_block = _format_paired_context(context_jp, context_zh, "（本章开头，暂无前文）")
    lookahead_block = _format_lookahead_block(context_after_jp)

    user_prompt = f"""【文风准则】
{voice_guide}

【前章摘要】
{recent_summaries or "（暂无）"}

{glossary_text or "（当前暂无已记录的角色或术语表）"}

【前文衔接（已定稿日汉对照）】
{paired_ctx_block}

【允许修改的段落 ID】
{", ".join(review_pids) if review_pids is not None else "本批全部段落"}

【重点复核与告警（硬性 QA 与文风诊断）】
{concerns_block}

【待终审段落】
{chr(10).join(paired_lines)}
{lookahead_block}
返回严格 JSON（仅列出确需修改的段落 ID；若全部清准妥帖则返回 {{"fixes": {{}}}}）：
{{
  "fixes": {{
    "P0003": "重顺后的清透定稿"
  }}
}}
"""
    return system_prompt, user_prompt


def build_chapter_summary_prompts(chapter_zh_text: str, earlier_notes: str = "") -> tuple[str, str]:
    """Update a chapter summary with the next source-ordered span of its translation and optional dynamic ledger."""
    system_prompt = (
        "为下一章的轻小说译者写一则简短交接。按时间先后记下本章确立的事件、称呼变化、物件归属、"
        "角色关系距离与气氛的微妙变化、嘴硬未挑明的心意、尚未兑现的约定及眼下各人知情的范围。"
        "保留关键原话的措辞，悬而未决的事保持悬而未决。"
        "把本章前段笔记一并收进 100 至 200 字的中文摘要。\n"
        "如本章明确出现新的称呼变化、需跨章原样呼应的关键原话定译、或新出场的重要人物/术语，"
        "请在摘要段落后另起行按以下可选标签附注（无则不要输出对应标签）：\n"
        "【称呼变化】谁→谁：旧称→新称\n"
        "【关键原话】日文或语境 => 本章中文定译\n"
        "【新出场词条】日文原名 => 中文译名（角色/术语）"
    )
    notes = f"【本章前段笔记】\n{earlier_notes}\n\n" if earlier_notes else ""
    user_prompt = f"{notes}请概括以下章节：\n\n{chapter_zh_text.strip()}"
    return system_prompt, user_prompt


_SUMMARY_EMPTY_MARKERS = {"无", "暂无", "なし", "none", "n/a", "-", "—"}
_SUMMARY_TAG_RE = re.compile(r"^【(称呼变化|关键原话|新出场词条)】\s*(.+)$")


def parse_chapter_summary_response(raw_text: str) -> tuple[str, dict[str, Any]]:
    """Parse plain-text, tagged-line, or JSON chapter summary output into (clean_summary, dynamic_updates)."""
    text = (raw_text or "").strip()
    dynamics: dict[str, Any] = {
        "address_shifts": [],
        "recurring_quotes": [],
        "new_characters": {},
        "new_terms": {},
    }
    if not text:
        return "", dynamics

    # Tolerate structured JSON summary replies if a model chooses JSON
    if text.startswith("{") and text.endswith("}"):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict) and isinstance(obj.get("summary"), str):
                clean_sum = obj["summary"].strip()
                if isinstance(obj.get("address_shifts"), list):
                    dynamics["address_shifts"] = [
                        str(x).strip()
                        for x in obj["address_shifts"]
                        if str(x).strip() and str(x).strip().lower() not in _SUMMARY_EMPTY_MARKERS
                    ]
                if isinstance(obj.get("recurring_quotes"), list):
                    dynamics["recurring_quotes"] = [q for q in obj["recurring_quotes"] if isinstance(q, dict)]
                if isinstance(obj.get("new_characters"), dict):
                    dynamics["new_characters"] = dict(obj["new_characters"])
                if isinstance(obj.get("new_terms"), dict):
                    dynamics["new_terms"] = dict(obj["new_terms"])
                return clean_sum, dynamics
        except json.JSONDecodeError:
            pass

    summary_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        m = _SUMMARY_TAG_RE.match(stripped)
        if not m:
            summary_lines.append(stripped)
            continue
        tag, body = m.group(1), m.group(2).strip()
        if not body or body.lower() in _SUMMARY_EMPTY_MARKERS:
            continue
        if tag == "称呼变化":
            for part in re.split(r"[；;]+", body):
                val = part.strip()
                if val and val.lower() not in _SUMMARY_EMPTY_MARKERS:
                    dynamics["address_shifts"].append(val)
        elif tag == "关键原话":
            for part in re.split(r"[；;]+", body):
                val = part.strip()
                if not val or val.lower() in _SUMMARY_EMPTY_MARKERS:
                    continue
                if "=>" in val:
                    left, right = val.split("=>", 1)
                    dynamics["recurring_quotes"].append({"jp": left.strip(), "zh": right.strip()})
                elif "->" in val:
                    left, right = val.split("->", 1)
                    dynamics["recurring_quotes"].append({"jp": left.strip(), "zh": right.strip()})
                else:
                    dynamics["recurring_quotes"].append({"jp": "", "zh": val})
        elif tag == "新出场词条":
            for part in re.split(r"[；;]+", body):
                val = part.strip()
                if not val or val.lower() in _SUMMARY_EMPTY_MARKERS:
                    continue
                sep = "=>" if "=>" in val else ("->" if "->" in val else ("：" if "：" in val else ""))
                if not sep:
                    continue
                jp_raw, zh_raw = val.split(sep, 1)
                jp = jp_raw.strip()
                zh_clean = zh_raw.strip()
                is_char = any(tag_k in zh_clean for tag_k in ("（角色", "(角色", "（人物", "(人物"))
                zh = re.sub(r"[（(](?:角色|人物|术语|专名|物品|地名)[^）)]*[）)]", "", zh_clean).strip()
                if not jp or not zh:
                    continue
                if is_char:
                    dynamics["new_characters"][jp] = {"zh_name": zh}
                else:
                    dynamics["new_terms"][jp] = {"zh_name": zh}

    clean_summary = "\n".join(summary_lines).strip() or text
    return clean_summary, dynamics
