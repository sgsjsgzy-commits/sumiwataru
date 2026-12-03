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
        "name": "清澄灵气流（严守原意 · 唯美有呼吸）",
        "description": "以极简正向心法引导译笔，在严守原文细节与伏笔的前提下，写出清澈、灵动、富有呼吸感的现代汉语文学质感。",
        "principles": [
            "落笔见人见境：先在心里把画面、光影与微动作演活，再挑出最轻、最准、最有余韵的中文动词。",
            "顺着汉语呼吸：化开日语长定语，让短句与流水句自然衔接；主语融进动作与视线流转里，换人时再轻轻点出。",
            "听声辨人：让每句对白带着角色自己的年龄、体温与分寸，清脆鲜活，一听便知是谁开口。",
            "形活而神定：文笔比原稿更透亮灵动，但所有情绪浓度、细节与伏笔都稳稳扎在原文里。",
        ],
        "few_shot_examples": [
            {
                "jp": "その瞳は揺れていたけれど、どこか切実な光を宿していた。",
                "zh": "目光虽有些摇晃，眼底却透着一点真切的光。",
            },
            {
                "jp": "「返せって、一回くれたスキルを？ 随分と勝手な話だな。どんなスキルなんだ？」",
                "zh": "“送出去的技能还想讨回去？说得倒轻巧。先说说，究竟是什么技能？”",
            },
            {
                "jp": "白い光が突然目の前を真っ白に染めたと思ったら、身体の感覚が全部無くなった。",
                "zh": "白光忽地漫过眼前，将一切染得雪白；转念之间，全身的知觉便轻轻落了空。",
            },
        ],
    },
    "crisp_modern": {
        "name": "清爽现代流（自然白话 · 流畅干练）",
        "description": "贴近当代中文阅读习惯的自然白话风格，叙事干脆利落、句式简洁明快，适合校园日常、现代都市与快节奏冒险。",
        "principles": [
            "直白而不浅薄：用最地道顺口的现代汉语传意，删去多余翻译腔介词与累赘修饰。",
            "节奏干净利落：短句推进动作与对话，关键转折稳稳落点，读起来一气呵成。",
            "对白贴合生活：口语自然、称谓合乎日常分寸，不端架子也不刻意堆砌网络热梗。",
            "忠实优先：专名、因果、数值与伏笔准确无误，不擅自增删原文信息。",
        ],
        "few_shot_examples": [
            {
                "jp": "放課後の教室には、西日と黒板消しの匂いだけが残っていた。",
                "zh": "放学后的教室里，只剩下斜照进来的夕阳和黑板擦的气味。",
            },
            {
                "jp": "「いや、それ普通に考えて無理があるだろ。せめて準備くらいさせろよ」",
                "zh": "“不是，正常想想这也不现实吧？好歹让我先做个准备啊。”",
            },
            {
                "jp": "ポケットの中でスマホが震え、思わず足が止まった。",
                "zh": "口袋里的手机震了一下，我下意识停住了脚步。",
            },
        ],
    },
    "literary_cinematic": {
        "name": "文学电影感（画面张力 · 细腻留白）",
        "description": "强化镜头感、环境光影与心理暗涌，以克制凝练的叙事节拍营造沉浸氛围，适合群像、悬疑、严肃奇幻与情感剧。",
        "principles": [
            "以镜入文：保留原文的视线移动与景别切换，用冷峻或温润的意象承托情绪。",
            "留白与节拍：长短句错落成韵，该收束时戛然而止，让余味停在句尾之外。",
            "克制抒情：不滥用华丽形容词堆砌，把情感藏进动作停顿、呼吸与物体细节里。",
            "神形兼备：严密贴合原著的隐喻链与人物心理逻辑，绝不凭空拔高或改写立意。",
        ],
        "few_shot_examples": [
            {
                "jp": "雨音だけが遠くなり、指先に残った冷たさばかりが妙に現実味を帯びていた。",
                "zh": "雨声渐渐退远，唯独指尖残留的凉意，显得格外真切。",
            },
            {
                "jp": "「……忘れたわけじゃない。ただ、思い出す理由がなかっただけよ」",
                "zh": "“……我不是忘了。只是没有想起它的理由罢了。”",
            },
            {
                "jp": "灰色の空の下、石畳を叩く靴音だけが規則正しく響いていた。",
                "zh": "铅灰色的天幕下，唯有一串鞋跟敲击石板路的声音，规律地回荡着。",
            },
        ],
    },
    "snappy_banter": {
        "name": "轻快吐槽流（鲜活节奏 · 喜剧张力）",
        "description": "放大漫才式对话接梗、心理吐槽与反差节奏，语气灵动鲜活、包袱抖得干脆，适合恋爱喜剧与轻松异世界日常。",
        "principles": [
            "接梗要脆：把日语里的停顿、转折与内心吐槽化为利落干脆的中文语序，笑点不拖泥带水。",
            "人设反差感：装傻的一本正经、吐槽的快人快语，全靠语气词与句尾分寸立住。",
            "鲜活不油腻：保持青春轻快的空气感，只用自然口语制造喜剧效果，避免生硬烂梗。",
            "收放有度：闹腾过后切回正经桥段时能稳稳收住情绪，不破坏原文该有的心动或温情。",
        ],
        "few_shot_examples": [
            {
                "jp": "「ちょっと待て、今のボケは流せない。誰かツッコミの免許持ってる奴いないのか！」",
                "zh": "“等一下，刚才那个槽我可没法装作没听见啊！谁有吐槽执照的快过来管管！”",
            },
            {
                "jp": "いや、顔は国宝級に整ってるのに、言動が全部台無しなんだよなこの人。",
                "zh": "不是，这人明明长了张国宝级的脸，怎么一开口就把气质全毁干净了啊。",
            },
            {
                "jp": "「べ、別にアンタのために焼いたんじゃないんだからね！ 余っただけだから！」",
                "zh": "“我、我才不是特意为你烤的呢！只是刚好做多了而已！”",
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
        "chunk_max_chars": 2200,
        "context_window_paragraphs": 5,
        "enable_glossary_extract": True,
        "enable_web_lore_search": True,
        "enable_polish": True,
        "enable_critic": True,
        "critic_mode": "targeted",  # 'targeted' | 'all' | 'off'
        "enable_chapter_summary": True,
        "temperature_extract": 0.1,
        "temperature_draft": 0.25,
        "temperature_polish": 0.42,
        "temperature_critic": 0.15,
        "temperature_lore": 0.1,
        "temperatures": {
            "extract": 0.1,
            "draft": 0.25,
            "polish": 0.42,
            "critic": 0.15,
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
