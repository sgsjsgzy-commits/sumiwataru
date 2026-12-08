"""澄渡 · Sumiwataru — Configuration management, provider presets, .env loader, and multi-API profile vault."""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------------------
# Style Presets (4 core literary voices)
# ---------------------------------------------------------------------------

STYLE_PRESETS: dict[str, dict[str, Any]] = {
    "lucid_grace": {
        "name": "清澄灵气流（简信达雅 · 青春透明感）",
        "description": "电击文库/角川式青春轻小说标杆：用清澈贴耳的现代汉语写出少年少女的脑内碎碎念、微距心动、活人声纹与单行留白，一气顺读零翻译疙瘩。",
        "principles": [
            "简 · 轻盈零疙瘩：顺着汉语习惯承前省主语，器物五官不用“它/它们”；砍掉日语因果倒装（……是因为……）、解释尾壳（我是……的）与“的”字长链，字句清透得能一口气往下滑。",
            "信 · 贴耳在场感：零距离钻进视角人物当下所见所想，靠敬语松紧、授受方向、改口停顿与未说出口的半句话传出心理距离；严防日汉假朋友（お湯≠汤水、床≠床、手紙≠手纸），时长数值分毫不差。",
            "达 · 画面与呼吸：拆开长定语化作短促流水句，把拟声拟态落成直击感官的小动作，留住文库本单行成段的反差卡点与情绪停顿；拒绝“发出……声音/用……口吻说道”等舞台腔。",
            "雅 · 少年透明声纹：遮住名字也能凭句幅、嘴硬方式与口语尾音听出是谁在说话；保持清澈年轻的体温，绝不沾网文伪文艺套词，也不写成老气散文或书面报告。",
        ],
        "few_shot_examples": [
            {
                "jp": "何も言わずに、隣を歩く彼女が俺の袖口をくいっと引いた。振り向くと、耳の先まで真っ赤になっていた。",
                "bad": "她什么也没说，走在旁边的她轻轻地拉了一下我的袖口。当我回头的时候，她的耳朵尖都变得通红了。",
                "zh": "并肩走着，她一声不吭，轻轻揪了揪我袖口。回头一看，连耳尖都红透了。",
            },
            {
                "jp": "返事もないまま、スマホの画面をもう三回も点けてしまった。……いや、別に待ってるわけじゃない。ただ時間を見ただけだ。",
                "bad": "在没有回复的状态下，我已经三次点亮了手机的屏幕。……不，我并不是在等待，我只是看了一下时间而已。",
                "zh": "消息还没回，手机屏幕已经按亮三次了。……真不是在等，纯粹顺手看眼时间罢了。",
            },
            {
                "jp": "こちらを見ないまま、猫を追い払うようにしっしと片手を振られる。眠いのは、きっと昨夜遅くまで起きていたからだ。",
                "bad": "她看也不看我一眼，像赶猫似的挥着一只手发出“去去”的声音。犯困，是因为昨晚熬夜到很晚。",
                "zh": "她眼皮都没抬，像赶猫似的朝我挥挥手。犯困成这样，多半又是昨晚熬太晚了。",
            },
            {
                "jp": "図書室の窓際で顔を上げた拍子に、斜め向かいの彼女とばっちり目が合った。お互い慌てて視線を逸らし、手元の本へ目を落とす。",
                "bad": "在图书室的窗边抬起头的时候，我的视线和斜对面的她正好撞上了。我们互相慌张地移开视线，把目光落到了手边的书上。",
                "zh": "图书室窗边，刚一抬头，视线正巧和斜对面的她撞个正着。两人忙不迭错开眼，各自盯回手里的书。",
            },
            {
                "jp": "「……別に、怒ってなんかないよ。ただ、一言くらい先に言ってほしかっただけ」",
                "bad": "“……我并不是在生气哦。只是希望你至少先告诉我一句话而已。”",
                "zh": "“……真没生气啦。只是觉得，你至少该提前说一声嘛。”",
            },
            {
                "jp": "アラームを止めて、あと五分間だけと布団に潜り直す。……だめだ、このぬくもりは完全に罠だ。",
                "bad": "我按掉了闹钟，想着再睡五分钟，重新钻进了被褥里。……不行，这个温暖完全是一个陷阱。",
                "zh": "按掉闹钟，盘算着再赖五分钟，一头钻回被窝。……没辙，这股暖意分明是陷阱。",
            },
        ],
    },
    "crisp_modern": {
        "name": "清爽现代流（轻快白话 · 鲜活日常感）",
        "description": "适合校园日常、社团群像与现代恋爱轻喜剧：口语地道爽利、短句推进极快、零书面隔膜与翻译腔，读起来像原生中文精品轻小说。",
        "principles": [
            "简 · 爽利直给：删光公文介词、冗余代词与啰嗦过渡，一个利落动词能说清绝不绕两圈。",
            "信 · 细节精准：专名、时长、因果顺序与微弱试探如实落地，绝不为了凑顺口擅自改意或硬塞过气烂梗。",
            "达 · 顺口短句：彻底打散日语长定语与连环从句，按真人说话和看东西的先后顺序自然落句。",
            "雅 · 明媚活气：对白带着当代年轻人的说话习惯与亲疏分寸，句尾助词（啊、吧、嘛、哦）落得轻巧自然，清爽不油腻。",
        ],
        "few_shot_examples": [
            {
                "jp": "放課後の教室には、西日と黒板消しの匂いだけが残っていた。",
                "bad": "在放学后的教室里，仅仅残存着西斜的夕阳和黑板擦的气味而已。",
                "zh": "放学后的教室里，只剩斜阳和黑板擦的气味。",
            },
            {
                "jp": "「いや、それ普通に考えて無理があるだろ。せめて準備くらいさせろよ」",
                "bad": "“不，那个从普通的角度来想也是勉强的吧。至少让我做一下准备吧。”",
                "zh": "“不是，正常想想这也不现实吧？好歹让我先准备一下啊。”",
            },
            {
                "jp": "ポケットの中でスマホがぶるっと震えて、思わず足が止まった。画面を覗くと、見慣れた名前が光っていた。",
                "bad": "在口袋里手机发出了嗡嗡的震动声，我不由得停下了脚步。偷看画面的时候，看惯了的名字正在发光。",
                "zh": "兜里的手机嗡地一震，脚步一下刹住。低头瞥向屏幕，正亮着那个再熟不过的名字。",
            },
            {
                "jp": "「バイトのシフト表、また変わってるんですけど。……店長、これ私を週6で入れるつもりですか」",
                "bad": "“打工的排班表又发生变化了呢。……店长，您这是打算把我每周排六天班的吗？”",
                "zh": "“打工排班表怎么又改了……店长，您这是打算给我一周排六天班吗？”",
            },
            {
                "jp": "「無理はしないでくださいね。困ったことがあったら、いつでも連絡してください」",
                "bad": "“请不要勉强自己呢。如果有困扰的事情的话，请无论什么时候都联系我。”",
                "zh": "“别硬撑着啊。真遇上麻烦，随时联系我。”",
            },
        ],
    },
    "literary_cinematic": {
        "name": "文学电影感（分镜留白 · 清冷余韵）",
        "description": "适合静谧青春、悬疑物哀与细腻心理流：以镜头景别、声光触感与节拍留白托住暗涌情绪，清冽克制，零煽情套词与假文艺腔。",
        "principles": [
            "简 · 净面白描：剥掉解释情绪的废话旁白与一切伪文艺虚词，只留具象的物件、动作、温度与静默。",
            "信 · 主观视序：严守视角人物从远景扫到微物的视线先后，不替角色点破未说出口的心思。",
            "达 · 银幕节拍：远景舒缓、近景干脆，长短句交替推进，关键转折与心动落空敢用单行短句收住。",
            "雅 · 声光余味：用光影冷暖、鞋声水汽与指尖触感撑起画面质感；对白克制含蓄，余韵留在句外。",
        ],
        "few_shot_examples": [
            {
                "jp": "雨音だけが遠のき、指先に残った冷たさばかりが、妙に現実味を帯びていた。",
                "bad": "只有雨声远去了，仅仅是残留在指尖的冰冷，莫名地带有几分现实感。",
                "zh": "雨声渐渐退远，只剩指尖那点凉意，显得格外真切。",
            },
            {
                "jp": "「……忘れたわけじゃない。ただ、思い出す理由がなかっただけよ」",
                "bad": "“……并不是忘记了。只是没有想起它的理由而已哟。”",
                "zh": "“……我不是忘了。只是没有再想起的理由罢了。”",
            },
            {
                "jp": "灰色の空の下、石畳を叩く靴音だけが規則正しく響いていた。",
                "bad": "在灰色的天空之下，敲打着石板路的靴子声有规则地回响着。",
                "zh": "灰蒙蒙的天空下，只有皮鞋一声声匀齐地叩在石板路上。",
            },
            {
                "jp": "西日が廊下の端まで退くと、ガラス戸の向こうに立っていた影も、音もなく薄れていった。",
                "bad": "当西斜的太阳退到了走廊尽头的时候，站在玻璃门另一边的影子也悄然无声地变淡了。",
                "zh": "斜阳退到走廊尽头，玻璃门外那道人影也跟着无声淡去。",
            },
            {
                "jp": "湯気の絶えたカップの縁を、白い指先がそっとなぞる。部屋には、時計の秒針を刻む音だけが残った。",
                "bad": "白色的指尖轻轻地描摹着没有了热气的杯子的边缘。房间里只剩下时钟刻画秒针的声音。",
                "zh": "杯中热气散尽，素白指尖沿杯沿轻轻一划。屋里，只剩秒针走动的轻响。",
            },
        ],
    },
    "snappy_banter": {
        "name": "轻快吐槽流（漫才接梗 · 反差糖刀）",
        "description": "适合恋爱喜剧、高速吐槽与异世界轻喜剧：踩死装傻与吐槽的倒计时节拍，留住弹幕式脑内刷屏，嬉笑之后切回心动或刀片一秒收稳。",
        "principles": [
            "简 · 一针见血：把铺垫压到最短，让槽点、反差和荒诞感迎面砸出来，绝不慢吞吞绕弯子。",
            "信 · 糖刀不偏：笑点忠实于原文包袱，不硬塞违和网络烂梗；一旦转入认真、心动或虐心桥段立刻收稳呼吸。",
            "达 · 漫才卡拍：善用汉语先抑后扬、破折号急停与单行补刀立住喜剧节奏，把包袱留在最后半拍抖响。",
            "雅 · 鲜活反差：少男少女互怼嘴硬心软，语气脆爽带点少年气，俏皮而不油滑、热闹而不吵闹。",
        ],
        "few_shot_examples": [
            {
                "jp": "「ちょっと待て、今のボケは流せない。誰かツッコミの免許持ってる奴いないのか！」",
                "bad": "“稍微等一下，刚才的装傻是不能放过的。在场有谁是持有吐槽执照的家伙吗！”",
                "zh": "“等一下，刚才那句装傻可不能就这么算了啊！在场谁有吐槽执照的，快过来管管！”",
            },
            {
                "jp": "いや、顔は国宝級に整ってるのに、言動が全部台無しなんだよなこの人。",
                "bad": "不，虽然脸蛋端正到了国宝级，可是这个人的言行举止全部都糟蹋了啊。",
                "zh": "不是，这人明明生了张国宝级的脸，偏偏言行举止愣是全给糟蹋了。",
            },
            {
                "jp": "「べ、別にアンタのために焼いたんじゃないんだからね！ 余っただけだから！」",
                "bad": "“并、并不是为了你而烤制的呢！只是因为剩下而已！”",
                "zh": "“我、我才不是特意给你烤的呢！只是刚好做多了而已！”",
            },
            {
                "jp": "「財布は忘れたが、やる気だけは誰にも負けない」と言い切る顔がやけに凛々しくて、逆に腹が立った。",
                "bad": "他说出“虽然忘了带钱包，但只有干劲不会输给任何人”时的那张脸非常凛然，反而让我生气了。",
                "zh": "嘴上硬说着“钱包是忘了带，但干劲绝不输给任何人”，那张脸还一本正经得要命，反倒把人看得更火大了。",
            },
            {
                "jp": "「ばーか。そんな顔されたら、怒るに怒れないだろ」――いつもの調子で笑ったのに、声だけが少し震えていた。",
                "bad": "“笨蛋。被你摆出那样的脸的话，想生气也生不了气吧。”——虽然用平时的口吻笑着说道，但只有声音稍微颤抖着。",
                "zh": "“笨蛋。摆出那副表情，我还怎么发火啊。”——明明还照平时那样笑着打趣，声音却轻轻颤了一下。",
            },
        ],
    },
}


# ---------------------------------------------------------------------------
# Provider Presets (13 built-in providers)
# ---------------------------------------------------------------------------

PROVIDER_PRESETS: dict[str, dict[str, Any]] = {
    "deepseek": {
        "id": "deepseek",
        "name": "DeepSeek",
        "protocol": "openai",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "models": ["deepseek-chat", "deepseek-reasoner"],
        "requires_key": True,
        "description": "高性价比主力选择，中文文学表现稳定。",
    },
    "openai": {
        "id": "openai",
        "name": "OpenAI",
        "protocol": "openai",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "models": ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1"],
        "requires_key": True,
        "description": "OpenAI 官方接口。",
    },
    "gemini": {
        "id": "gemini",
        "name": "Google Gemini (OpenAI 兼容)",
        "protocol": "openai",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "default_model": "gemini-2.5-flash",
        "models": ["gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash"],
        "requires_key": True,
        "description": "Gemini OpenAI 兼容端点，长上下文与高并发优势明显。",
    },
    "anthropic": {
        "id": "anthropic",
        "name": "Anthropic Claude",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-sonnet-4-20250514",
        "models": [
            "claude-sonnet-4-20250514",
            "claude-3-7-sonnet-latest",
            "claude-3-5-haiku-latest",
        ],
        "requires_key": True,
        "description": "Anthropic 原生 Messages API（x-api-key + anthropic-version）。",
    },
    "siliconflow": {
        "id": "siliconflow",
        "name": "硅基流动 (SiliconFlow)",
        "protocol": "openai",
        "base_url": "https://api.siliconflow.cn/v1",
        "default_model": "deepseek-ai/DeepSeek-V3",
        "models": [
            "deepseek-ai/DeepSeek-V3",
            "deepseek-ai/DeepSeek-R1",
            "Qwen/Qwen2.5-72B-Instruct",
        ],
        "requires_key": True,
        "description": "国内高速聚合推理平台，免代理直连。",
    },
    "volcengine": {
        "id": "volcengine",
        "name": "火山方舟 (Volcengine Ark)",
        "protocol": "openai",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "default_model": "deepseek-v3-250324",
        "models": ["deepseek-v3-250324", "doubao-1-5-pro-32k-250115"],
        "requires_key": True,
        "description": "字节火山方舟平台（模型名可填推理接入点 Endpoint ID）。",
    },
    "bailian": {
        "id": "bailian",
        "name": "阿里百炼 / Qwen",
        "protocol": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "models": ["qwen-plus", "qwen-max", "qwen-turbo", "qwen2.5-72b-instruct"],
        "requires_key": True,
        "description": "阿里云百炼 DashScope OpenAI 兼容端点。",
    },
    "zhipu": {
        "id": "zhipu",
        "name": "智谱 GLM",
        "protocol": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "default_model": "glm-4-plus",
        "models": ["glm-4-plus", "glm-4-air", "glm-4-flash"],
        "requires_key": True,
        "description": "智谱开放平台大模型接口。",
    },
    "moonshot": {
        "id": "moonshot",
        "name": "Moonshot Kimi",
        "protocol": "openai",
        "base_url": "https://api.moonshot.cn/v1",
        "default_model": "moonshot-v1-32k",
        "models": ["moonshot-v1-8k", "moonshot-v1-32k", "kimi-k2-0711-preview"],
        "requires_key": True,
        "description": "月之暗面 Kimi 长上下文接口。",
    },
    "openrouter": {
        "id": "openrouter",
        "name": "OpenRouter",
        "protocol": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "deepseek/deepseek-chat-v3-0324",
        "models": [
            "deepseek/deepseek-chat-v3-0324",
            "anthropic/claude-sonnet-4",
            "google/gemini-2.5-flash",
        ],
        "requires_key": True,
        "description": "多模型统一路由聚合平台。",
    },
    "ollama": {
        "id": "ollama",
        "name": "Ollama (本地)",
        "protocol": "openai",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "qwen2.5:14b",
        "models": ["qwen2.5:14b", "qwen2.5:7b", "gemma3:12b"],
        "requires_key": False,
        "description": "本地 Ollama OpenAI 兼容服务（API Key 可填 ollama）。",
    },
    "vllm": {
        "id": "vllm",
        "name": "vLLM / SakuraLLM (本地)",
        "protocol": "openai",
        "base_url": "http://127.0.0.1:8000/v1",
        "default_model": "sakura-14b-qwen2.5-v1.0",
        "models": ["sakura-14b-qwen2.5-v1.0", "local-model"],
        "requires_key": False,
        "description": "本地 vLLM / llama.cpp / SakuraLLM 轻小说专用推理端点。",
    },
    "custom": {
        "id": "custom",
        "name": "自定义 (Custom)",
        "protocol": "openai",
        "base_url": "",
        "default_model": "",
        "models": [],
        "requires_key": True,
        "description": "任意自定义 OpenAI 兼容或中转端点。",
    },
}


# ---------------------------------------------------------------------------
# Default Application Configuration
# ---------------------------------------------------------------------------

DEFAULT_CONFIG: dict[str, Any] = {
    "pipeline": {
        "mode": "turbo",  # 'turbo' | 'precision' | 'fast'
        "concurrency": 6,
        "chunk_max_chars": 1200,
        "chunk_max_paragraphs": 0,
        "context_window_paragraphs": 8,
        "lookahead_paragraphs": 3,
        "enable_glossary_extract": True,
        "enable_book_consolidation": True,
        "enable_web_lore_search": True,
        "enable_polish": True,
        "enable_critic": True,
        "critic_mode": "targeted",  # 'targeted' | 'all' | 'off'
        "enable_chapter_summary": True,
        "parallel_chapter_continuity": False,
        "temperature_extract": 0.1,
        "temperature_draft": 0.25,
        "temperature_polish": 0.45,
        "temperature_critic": 0.22,
        "temperature_lore": 0.1,
        "temperatures": {
            "extract": 0.1,
            "draft": 0.25,
            "polish": 0.45,
            "critic": 0.22,
            "lore": 0.1,
        },
        "max_retries": 3,
    },
    "epub": {
        "strip_furigana": True,
        "force_horizontal": True,
        "bilingual": False,
        "target_lang": "zh-CN",
    },
    "search": {
        "enabled": True,
        "timeout_sec": 6,
        "proxy": "",
        "sources": ["bangumi", "wikipedia", "moegirl", "bing", "ddg"],
        "auto_lookup_uncertain": True,
    },
    "punctuation": {
        "convert_corner_brackets": True,
        "double_corner_mode": "book_title",
        "monologue_paren_mode": "strip",
        "normalize_ellipsis_and_dash": True,
        "strip_leading_fullwidth_space": True,
        "fix_mixed_halfwidth_punct": True,
    },
    "style": {
        "active_preset": "lucid_grace",
        "custom_principles": "",
        "presets": copy.deepcopy(STYLE_PRESETS),
    },
}


def get_provider_preset(provider_id: str) -> dict[str, Any]:
    """Return a copy of a provider preset dict, falling back to 'custom'."""
    key = (provider_id or "custom").strip().lower()
    alias_map = {
        "claude": "anthropic",
        "sakura": "vllm",
        "sakurallm": "vllm",
        "vllm/sakurallm": "vllm",
        "ark": "volcengine",
        "qwen": "bailian",
        "glm": "zhipu",
        "kimi": "moonshot",
    }
    key = alias_map.get(key, key)
    preset = PROVIDER_PRESETS.get(key) or PROVIDER_PRESETS["custom"]
    return copy.deepcopy(preset)


def list_provider_presets() -> list[dict[str, Any]]:
    """Return all provider presets as an ordered list of copies."""
    return [copy.deepcopy(v) for v in PROVIDER_PRESETS.values()]


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge override into a deep copy of base."""
    merged = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(merged.get(k), dict):
            merged[k] = deep_merge(merged[k], v)
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def _atomic_write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise


def find_default_config_path() -> Path | None:
    """Locate config.yaml across CWD, package parent, or PyInstaller bundle."""
    candidates: list[Path] = [
        Path.cwd() / "config.yaml",
        Path(__file__).resolve().parent.parent / "config.yaml",
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "config.yaml")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load YAML configuration merged over DEFAULT_CONFIG."""
    cfg_path: Path | None
    if path is not None:
        cfg_path = Path(path)
    else:
        cfg_path = find_default_config_path()

    raw: dict[str, Any] = {}
    if cfg_path is not None and cfg_path.is_file():
        loaded = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            raw = loaded

    merged = deep_merge(DEFAULT_CONFIG, raw)
    # Keep flat temperature_* and nested temperatures dict synchronized
    pipe = merged.setdefault("pipeline", {})
    temps = pipe.setdefault("temperatures", {})
    for stage in ("extract", "draft", "polish", "critic", "lore"):
        flat_key = f"temperature_{stage}"
        if stage in raw.get("pipeline", {}).get("temperatures", {}):
            pipe[flat_key] = float(temps[stage])
        elif flat_key in raw.get("pipeline", {}):
            temps[stage] = float(pipe[flat_key])
        else:
            temps.setdefault(stage, float(pipe.get(flat_key, 0.25)))
            pipe.setdefault(flat_key, float(temps[stage]))
    return merged


def save_config(cfg: dict[str, Any], path: str | Path | None = None) -> Path:
    """Save configuration dictionary atomically to YAML."""
    target = Path(path) if path is not None else (find_default_config_path() or Path.cwd() / "config.yaml")
    dumped = yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, default_flow_style=False)
    _atomic_write_text(target, dumped)
    return target


def get_temperature(cfg: dict[str, Any], stage: str, default: float = 0.25) -> float:
    """Read temperature for a pipeline stage from flat or nested config keys."""
    pipe = cfg.get("pipeline", {})
    temps = pipe.get("temperatures") or {}
    if stage in temps:
        return float(temps[stage])
    flat_key = f"temperature_{stage}"
    if flat_key in pipe:
        return float(pipe[flat_key])
    return float(default)


# ---------------------------------------------------------------------------
# Pure-Stdlib .env Parser
# ---------------------------------------------------------------------------

def _strip_inline_comment(value: str) -> str:
    in_single = False
    in_double = False
    escaped = False
    for idx, ch in enumerate(value):
        if escaped:
            escaped = False
            continue
        if ch == "\\" and in_double:
            escaped = True
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or value[idx - 1].isspace():
                return value[:idx].rstrip()
    return value.strip()


def _unquote_env_value(value: str) -> str:
    if len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        inner = value[1:-1]
        return (
            inner.replace("\\n", "\n")
            .replace("\\r", "\r")
            .replace("\\t", "\t")
            .replace('\\"', '"')
            .replace("\\\\", "\\")
        )
    if len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        return value[1:-1]
    return value


def load_env_file(path: str | Path | None = None, override: bool = False) -> dict[str, str]:
    """Parse a .env file using pure stdlib and apply variables to os.environ."""
    env_path: Path | None = None
    if path is not None:
        env_path = Path(path)
    else:
        for candidate in (
            Path.cwd() / ".env",
            Path(__file__).resolve().parent.parent / ".env",
        ):
            if candidate.is_file():
                env_path = candidate
                break

    if env_path is None or not env_path.is_file():
        return {}

    parsed: dict[str, str] = {}
    for raw_line in env_path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        key, raw_val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = _unquote_env_value(_strip_inline_comment(raw_val.strip()))
        parsed[key] = val
        if override or key not in os.environ:
            os.environ[key] = val
    return parsed


# ---------------------------------------------------------------------------
# Multi-API Local Profile Vault
# ---------------------------------------------------------------------------

def _default_models_map(default_model: str = "deepseek-chat") -> dict[str, str]:
    return {
        "extract": default_model,
        "draft": default_model,
        "polish": default_model,
        "critic": default_model,
        "lore": default_model,
    }


@dataclass
class UserProfile:
    """Saved API endpoint, credentials, and multi-stage model routing profile."""

    id: str = "default"
    name: str = "DeepSeek 默认"
    provider: str = "deepseek"
    protocol: str = "openai"
    api_key: str = ""
    base_url: str = "https://api.deepseek.com/v1"
    proxy: str = ""
    timeout_sec: float = 90.0
    rps_limit: float = 0.0
    models: dict[str, str] = field(default_factory=_default_models_map)
    active: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UserProfile":
        preset = get_provider_preset(str(data.get("provider", "custom")))
        default_model = preset.get("default_model") or "deepseek-chat"
        raw_models = data.get("models")
        models = _default_models_map(default_model)
        if isinstance(raw_models, dict):
            for role in ("extract", "draft", "polish", "critic", "lore"):
                val = raw_models.get(role)
                if isinstance(val, str) and val.strip():
                    models[role] = val.strip()

        return cls(
            id=str(data.get("id") or "default"),
            name=str(data.get("name") or preset.get("name") or "未命名配置"),
            provider=str(data.get("provider") or "custom"),
            protocol=str(data.get("protocol") or preset.get("protocol") or "openai"),
            api_key=str(data.get("api_key") or ""),
            base_url=str(data.get("base_url") if data.get("base_url") is not None else preset.get("base_url", "")),
            proxy=str(data.get("proxy") or ""),
            timeout_sec=float(data.get("timeout_sec", 90.0)),
            rps_limit=float(data.get("rps_limit", 0.0)),
            models=models,
            active=bool(data.get("active", False)),
        )


def default_profiles_path() -> Path:
    """Resolve profiles vault location (env override -> local ./profiles.json -> ~/.sumiwataru/profiles.json)."""
    env_override = (
        os.environ.get("SUMIWATARU_PROFILES_PATH", "").strip()
        or os.environ.get("SHIORIFLOW_PROFILES_PATH", "").strip()
    )
    if env_override:
        return Path(env_override)
    local_path = Path.cwd() / "profiles.json"
    if local_path.is_file():
        return local_path
    return Path.home() / ".sumiwataru" / "profiles.json"


def load_profiles(path: str | Path | None = None) -> list[UserProfile]:
    """Load saved UserProfile entries from JSON vault."""
    target = Path(path) if path is not None else default_profiles_path()
    if not target.is_file():
        return []
    raw_text = target.read_text(encoding="utf-8", errors="replace").strip()
    if not raw_text:
        return []
    data = json.loads(raw_text)
    items = data.get("profiles", []) if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    return [UserProfile.from_dict(item) for item in items if isinstance(item, dict)]


def save_profiles(profiles: list[UserProfile], path: str | Path | None = None) -> Path:
    """Atomically save UserProfile list to JSON vault."""
    target = Path(path) if path is not None else default_profiles_path()
    payload = {
        "version": 1,
        "profiles": [p.to_dict() for p in profiles],
    }
    _atomic_write_text(target, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return target


def get_active_profile(path: str | Path | None = None) -> UserProfile | None:
    """Return the active UserProfile, or the first profile if none marked active."""
    profiles = load_profiles(path)
    if not profiles:
        return None
    for p in profiles:
        if p.active:
            return p
    return profiles[0]


def profile_from_env() -> UserProfile:
    """Construct an ephemeral UserProfile from environment variables / .env."""
    load_env_file()
    provider = os.environ.get("LLM_PROVIDER", "").strip() or "deepseek"
    preset = get_provider_preset(provider)
    protocol = os.environ.get("LLM_PROTOCOL", "").strip() or preset["protocol"]
    base_url = os.environ.get("LLM_BASE_URL", "").strip() or preset["base_url"]
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    default_model = os.environ.get("LLM_MODEL", "").strip() or preset["default_model"] or "deepseek-chat"
    extract_model = os.environ.get("LLM_MODEL_EXTRACT", "").strip() or default_model
    draft_model = os.environ.get("LLM_MODEL_DRAFT", "").strip() or default_model
    polish_model = os.environ.get("LLM_MODEL_POLISH", "").strip() or draft_model
    critic_model = os.environ.get("LLM_MODEL_CRITIC", "").strip() or polish_model
    lore_model = os.environ.get("LLM_MODEL_LORE", "").strip() or extract_model
    return UserProfile(
        id="env",
        name="环境变量 (.env)",
        provider=provider,
        protocol=protocol,
        api_key=api_key,
        base_url=base_url,
        proxy=os.environ.get("LLM_PROXY", os.environ.get("HTTPS_PROXY", "")).strip(),
        models={
            "extract": extract_model,
            "draft": draft_model,
            "polish": polish_model,
            "critic": critic_model,
            "lore": lore_model,
        },
        active=True,
    )
