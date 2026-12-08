"""澄渡 · Sumiwataru — Prompt builders for glossary extraction, web lore disambiguation, fused/3-stage translation, critic, and summary."""

from __future__ import annotations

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
    blocks: list[str] = []
    for ex in examples:
        jp = str(ex.get("jp") or "").strip()
        zh = str(ex.get("zh") or "").strip()
        bad = str(ex.get("bad") or "").strip()
        if not (jp or zh):
            continue
        if bad:
            blocks.append(f"- 日文：{jp}\n  避坑：{bad}\n  活译：{zh}")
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
    """Build single-pass high-quality prompt fusing faithful subject resolution, style principles, and contrastive few-shot."""
    preset_name, voice_guide, examples = resolve_style_preset(style_cfg)
    examples_block = _format_examples_block(examples)

    system_prompt = (
        f"你是口碑极佳的日系轻小说文库译者，正在以【{preset_name}】执行一次成稿翻译。\n"
        "下笔按三步走：先吃透每段省略的主语、施受、敬语温度与潜台词；再彻底忘掉日语语序，直接用年轻顺口的中文轻小说母语直写（顺应承前省略、杜绝器物「它/它们」与生硬直译）；最后轻声默读，削去翻译腔与书面疙瘩，留住少年少女的脑内碎碎念、活人声纹、分镜微动作与单行卡点。\n"
        f"{voice_guide}\n"
        "格式铁律：严格遵守词表锁定译名；对话用中文弯引号（“”），内嵌引用用单引号（‘’）或书名号（《》）；按输入段落 ID 一一对应返回严格 JSON，绝不漏段或合并段落。"
    )

    jp_ctx_block = _format_context_lines(context_before_jp, "（本章开头，暂无前文日文）")
    zh_ctx_block = _format_context_lines(context_before_zh, "（本章开头，暂无前文译文）")

    user_prompt = f"""【正反语感示范（避坑 vs 活译，只揣摩语感与节奏）】
{examples_block}

【前章摘要】
{recent_summaries or "（本书开篇，暂无前章摘要）"}

{glossary_text or "（当前暂无已记录的角色或术语表）"}

【前文衔接（日文原句参考）】
{jp_ctx_block}

【前文衔接（已定稿中文，请保持人称、称谓与呼吸节奏连贯）】
{zh_ctx_block}

【待译段落】
{_format_paragraphs_block(paragraphs)}

按段落 ID 一一对应返回严格 JSON（不要遗漏或合并任何 ID）：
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
) -> tuple[str, str]:
    """Build Pass 2 literary polish prompts (v4 compatible)."""
    preset_name, voice_guide, examples = resolve_style_preset(style_cfg)
    examples_block = _format_examples_block(examples)

    system_prompt = (
        f"你是王牌日系轻小说文库主编，正在把初译稿按【{preset_name}】打磨成让人翻页停不下来的出版级中文定稿。\n"
        "请并看日文原句与初译：你不是在做保守勘误，而是要彻底洗掉残留的翻译腔、书面报告腔与死板舞台腔，让每一句都像中文原生精品轻小说般自然流动。\n"
        "重点盯紧四件事：削掉多余代词与「它/它们」（简）、守死原意细节与假朋友零误译（信）、拆顺日语语序并唤醒分镜微动作（达）、立住少年少女遮名可辨的对白声纹与脑内吐槽体温（雅）。\n"
        f"{voice_guide}\n"
        "对话用中文弯引号（“”），内嵌引用用单引号（‘’）或书名号（《》），按段落 ID 返回严格 JSON。"
    )

    paired_lines = [
        f"[{p.pid}] 日文：{p.text}\n[{p.pid}] 初译：{draft_map.get(p.pid, '')}"
        for p in paragraphs
    ]
    context_block = _format_context_lines(context_zh, "（本章开头）")

    user_prompt = f"""【正反语感示范（避坑 vs 活译）】
{examples_block}

{glossary_text or "（当前暂无已记录的角色或术语表）"}

【前文衔接】
{recent_summaries}
{_format_context_lines(context_jp, "")}
{context_block}

【待打磨段落】
{chr(10).join(paired_lines)}

返回 JSON 对象（键为段落 ID，值为轻小说定稿中文）：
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
    review_pids: list[str] | None = None,
    concerns: dict[str, list[str]] | None = None,
) -> tuple[str, str]:
    """Build Pass 2.5 faithfulness & drift critic prompts (v4 compatible)."""
    _, voice_guide, _ = resolve_style_preset(style_cfg)

    system_prompt = (
        "你是资深轻小说文库终审编辑。请对照日文原稿轻声默读译文，从【简 · 信 · 达 · 雅】四维做精准精修。\n"
        "处理原则：\n"
        "1. 优先彻底修好【重点复核与告警】中标出的硬错（词表漏译、时长/改口/推测偏差、假名残留、日汉假朋友）与翻译腔病灶（倒装因果、连串的字、舞台腔如「用……口吻说道/发出……声音」、老气书面词）；改写翻译腔时请果断按中文母语重顺整句，不要只抠换一两个字却留着僵硬语序。\n"
        "2. 仅修改【允许修改的段落 ID】中确有问题或读来拗口的段落并写入 fixes；已经清透鲜活的段落原样保留。\n"
        "3. 严禁把鲜活的少年少女吐槽、口语停顿、单行留白“修”成端着架子的书面腔，且禁止改出新的假名残留、引号失衡或词表偏差。"
    )

    paired_lines = [
        f"[{p.pid}] 日文：{p.text}\n[{p.pid}] 译稿：{polished_map.get(p.pid, '')}"
        for p in paragraphs
    ]
    concern_lines = [
        f"- {pid}：{'；'.join(reasons)}"
        for pid, reasons in (concerns or {}).items()
        if reasons
    ]
    concerns_block = "\n".join(concern_lines) if concern_lines else "（无自动告警）"

    ctx_parts = [
        recent_summaries or "（暂无）",
        _format_context_lines(context_jp, ""),
        _format_context_lines(context_zh, ""),
    ]
    context_section = "\n".join(part for part in ctx_parts if part)

    user_prompt = f"""【文风准则】
{voice_guide}

{glossary_text or "（当前暂无已记录的角色或术语表）"}

【已有故事线索与前文衔接】
{context_section}

【允许修改的段落 ID】
{", ".join(review_pids) if review_pids is not None else "本批全部段落"}

【重点复核与告警（硬性 QA 与文风诊断）】
{concerns_block}

【待终审段落】
{chr(10).join(paired_lines)}

返回严格 JSON（仅列出确需修改的段落；若全部清准妥帖则返回 {{"fixes": {{}}}}）：
{{
  "fixes": {{
    "P0003": "重顺后的清透定稿"
  }}
}}
"""
    return system_prompt, user_prompt


def build_chapter_summary_prompts(chapter_zh_text: str, earlier_notes: str = "") -> tuple[str, str]:
    """Update a chapter summary with the next source-ordered span of its translation."""
    system_prompt = (
        "为下一章的轻小说译者写一则简短交接。按时间先后记下本章确立的事件、称呼变化、物件归属、"
        "角色关系距离与气氛的微妙变化、嘴硬未挑明的心意、尚未兑现的约定及眼下各人知情的范围。"
        "保留关键原话的措辞，悬而未决的事保持悬而未决。"
        "把本章前段笔记一并收进 100 至 200 字的中文摘要。"
    )
    notes = f"【本章前段笔记】\n{earlier_notes}\n\n" if earlier_notes else ""
    user_prompt = f"{notes}请概括以下章节：\n\n{chapter_zh_text.strip()}"
    return system_prompt, user_prompt
