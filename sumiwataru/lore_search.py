"""Online official lore & translation search for Japanese light novels.

Queries Bangumi, Wikipedia (ja -> zh langlinks & zhwiki), Moegirlpedia, and
Bing / DuckDuckGo web search concurrently before falling back to AI translation.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass, field
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import parse_qs, quote, quote_plus, unquote, urlparse

from lxml import html as lxml_html
import requests
from requests.adapters import HTTPAdapter

KANA_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF]")
CJK_RE = re.compile(r"[\u4E00-\u9FFF]")
DISAMBIG_SUFFIX_RE = re.compile(r"\s*[（(][^()（）]{1,24}[）)]\s*$")
SITE_SUFFIX_RE = re.compile(
    r"\s*[-–—|｜]\s*(?:萌娘百科.*|维基百科.*|Wikipedia.*|Bangumi.*|番组计划.*|百度百科.*)$",
    re.IGNORECASE,
)
STRIP_PUNCT_RE = re.compile(r"[\s·•・･\-_=:：/\\()（）「」『』《》【】\[\]\"'‘’“”]+")

GENERIC_NOISE_TITLES = {
    "中文",
    "译名",
    "中文译名",
    "简体中文",
    "百度百科",
    "萌娘百科",
    "维基百科",
    "角色",
    "登场人物",
    "轻小说",
    "首页",
    "搜索结果",
    "知乎",
    "贴吧",
}

DEFAULT_SEARCH_SOURCES = ["bangumi", "wikipedia", "moegirl", "bing", "ddg"]
STRUCTURED_SOURCES = ("bangumi", "wikipedia", "moegirl")
FALLBACK_SOURCES = ("bing", "ddg")


@dataclass
class LoreCandidate:
    title: str
    zh_name: str
    snippet: str
    source: str
    url: str
    score: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "LoreCandidate":
        return cls(
            title=str(data.get("title", "")),
            zh_name=str(data.get("zh_name", "")),
            snippet=str(data.get("snippet", "")),
            source=str(data.get("source", "")),
            url=str(data.get("url", "")),
            score=float(data.get("score", 0.0)),
        )


@dataclass
class LoreResult:
    jp_term: str
    zh_name: str
    status: str  # 'official_found' | 'not_found' | 'cached' | 'error'
    source: str = ""
    evidence_url: str = ""
    snippet: str = ""
    candidates: list[LoreCandidate] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "jp_term": self.jp_term,
            "zh_name": self.zh_name,
            "status": self.status,
            "source": self.source,
            "evidence_url": self.evidence_url,
            "snippet": self.snippet,
            "candidates": [c.to_dict() for c in self.candidates],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any], status_override: str | None = None) -> "LoreResult":
        raw_cands = data.get("candidates") or []
        cands = [
            c if isinstance(c, LoreCandidate) else LoreCandidate.from_dict(c)
            for c in raw_cands
            if isinstance(c, (dict, LoreCandidate))
        ]
        return cls(
            jp_term=str(data.get("jp_term", "")),
            zh_name=str(data.get("zh_name", "")),
            status=status_override or str(data.get("status", "not_found")),
            source=str(data.get("source", "")),
            evidence_url=str(data.get("evidence_url", "")),
            snippet=str(data.get("snippet", "")),
            candidates=cands,
        )


_VOLUME_SUFFIX_RE = re.compile(
    r"[\s　]*(?:第?\s*[0-9０-９一二三四五六七八九十百]+[巻卷部集]|[（(]\s*(?:[0-9０-９]+|上|中|下|前編|後編|完)\s*[）)]|Vol\.?\s*\d+|[0-9０-９]+)\s*$",
    re.IGNORECASE,
)


def _strip_volume_suffix(title: str) -> str:
    cleaned = _VOLUME_SUFFIX_RE.sub("", (title or "").strip()).strip()
    return cleaned if len(cleaned) >= 2 else (title or "").strip()


def _find_term_window_in_text(jp_term: str, text: str, before: int = 80, after: int = 140) -> str:
    """Locate jp_term in text tolerating Japanese internal spaces (e.g. '真田 秋也' vs '真田秋也')."""
    if not jp_term or not text:
        return ""
    idx = text.find(jp_term)
    if idx >= 0:
        return text[max(0, idx - before) : idx + len(jp_term) + after]
    compact_term = re.sub(r"[\s　]+", "", jp_term)
    if len(compact_term) < 2:
        return ""
    spaced_re = re.compile(r"[\s　]*".join(re.escape(ch) for ch in compact_term))
    m = spaced_re.search(text)
    if m:
        return text[max(0, m.start() - before) : m.end() + after]
    return ""


def _normalize_match_key(text: str) -> str:
    return STRIP_PUNCT_RE.sub("", text or "").lower()


def _clean_title(title: str) -> str:
    out = (title or "").strip()
    out = SITE_SUFFIX_RE.sub("", out).strip()
    out = DISAMBIG_SUFFIX_RE.sub("", out).strip()
    return out


def _is_valid_zh_name(candidate: str, jp_term: str = "") -> bool:
    name = (candidate or "").strip()
    if not name or len(name) > 36:
        return False
    if KANA_RE.search(name):
        return False
    if name in GENERIC_NOISE_TITLES:
        return False
    if not CJK_RE.search(name):
        return False
    if jp_term and _normalize_match_key(name) == _normalize_match_key(jp_term) and KANA_RE.search(jp_term):
        return False
    return True


def _extract_zh_name_from_text(
    jp_term: str,
    title: str,
    snippet: str,
    book_title: str = "",
) -> tuple[str, float]:
    """Extract likely Simplified/Traditional Chinese official name from wiki/search result."""
    clean_t = _clean_title(title)
    text_blob = f"{title}\n{snippet}"
    compact_jp = re.sub(r"[\s　]+", "", (jp_term or "").strip())
    escaped_jp = r"[\s　]*".join(re.escape(ch) for ch in compact_jp) if compact_jp else ""

    # 1. Explicit Chinese translation statements (highest specificity in web snippets)
    explicit_patterns = [
        r"(?:官方中文译名|官方简体中文名|简体中文官方译名|官方译名|正式译名|中文译名|简体中文名)[：:为是\s]*[「“《]?([\u4E00-\u9FFF·•・]{1,24})[」”》]?",
    ]
    if escaped_jp:
        explicit_patterns.extend(
            [
                rf"{escaped_jp}\s*[（(]\s*(?:中文|简体中文|中文名|译名|台译|港译|通称)?[：: ]*\s*([\u4E00-\u9FFF·•・]{{1,24}})\s*[）)]",
                rf"{escaped_jp}[^。\n]{{0,24}}?(?:中文名|简体中文名|官方译名|译名|译作|翻译为)[：:为是\s]*[「“《]?([\u4E00-\u9FFF·•・]{{1,24}})[」”》]?",
            ]
        )
    for pat in explicit_patterns:
        m = re.search(pat, text_blob)
        if m:
            extracted = m.group(1).strip("·•・ ")
            if _is_valid_zh_name(extracted, jp_term):
                bonus = 0.08 if book_title and book_title in text_blob else 0.0
                return extracted, min(0.96, 0.88 + bonus)

    # 2. Wiki intro bilingual pattern: e.g. "爱蜜莉雅（日语：エミリア）"
    if escaped_jp:
        m = re.search(
            rf"([\u4E00-\u9FFF·•・A-Za-z0-9]{{1,24}})\s*[（(]\s*(?:日语|日文|原名|假名|仮名|Japanese)?[：: ]*\s*{escaped_jp}",
            text_blob,
        )
        if m:
            extracted = m.group(1).strip("·•・ ")
            if _is_valid_zh_name(extracted, jp_term):
                bonus = 0.08 if book_title and book_title in text_blob else 0.0
                return extracted, min(0.95, 0.85 + bonus)

    # 3. Title itself is clean Chinese and snippet/title relates to jp_term
    if _is_valid_zh_name(clean_t, jp_term):
        jp_norm = _normalize_match_key(jp_term)
        blob_norm = _normalize_match_key(text_blob)
        if jp_norm and jp_norm in blob_norm:
            score = 0.80 if (book_title and _normalize_match_key(book_title) in blob_norm) else 0.72
            return clean_t, score
        # If jp_term is pure Kanji and appears as substring or close match of title
        if not KANA_RE.search(jp_term) and jp_norm and jp_norm in _normalize_match_key(clean_t):
            return clean_t, 0.70

    # 4. Fallback general "中文名/译名：..." pattern
    m = re.search(
        r"(?:中文名|译名|译作|翻译为)[：:为是\s]*[「“《]?([\u4E00-\u9FFF·•・]{1,24})[」”》]?",
        text_blob,
    )
    if m:
        extracted = m.group(1).strip("·•・ ")
        if _is_valid_zh_name(extracted, jp_term):
            return extracted, 0.68

    return "", 0.0


def _score_text_similarity(a: str, b: str) -> float:
    na = _normalize_match_key(a)
    nb = _normalize_match_key(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    if na in nb or nb in na:
        shorter = min(len(na), len(nb))
        longer = max(len(na), len(nb))
        return 0.65 + 0.30 * (shorter / longer)
    return 0.0


def _extract_bangumi_cn_from_infobox(infobox: Any) -> str:
    if not isinstance(infobox, list):
        return ""
    preferred_keys = ("简体中文名", "中文名", "别名")
    for target_key in preferred_keys:
        for entry in infobox:
            if not isinstance(entry, dict) or entry.get("key") != target_key:
                continue
            val = entry.get("value")
            if isinstance(val, str) and _is_valid_zh_name(val):
                return val.strip()
            if isinstance(val, list):
                for sub in val:
                    if isinstance(sub, dict):
                        v = str(sub.get("v", "")).strip()
                        if _is_valid_zh_name(v):
                            return v
                    elif isinstance(sub, str) and _is_valid_zh_name(sub):
                        return sub.strip()
    return ""


class LoreSearcher:
    """Concurrent multi-source official translation lookup with local cache & optional LLM verification."""

    def __init__(
        self,
        search_cfg: dict[str, Any] | None = None,
        llm_client: Any = None,
        lore_model: str = "",
        state: Any = None,
        timeout_sec: float | None = None,
        proxy: str | None = None,
        sources: list[str] | None = None,
        stop_event: Any = None,
    ) -> None:
        cfg = search_cfg or {}
        if "search" in cfg and isinstance(cfg["search"], dict):
            cfg = cfg["search"]

        self.enabled: bool = bool(cfg.get("enabled", True))
        self.timeout_sec: float = float(
            timeout_sec if timeout_sec is not None else cfg.get("timeout_sec", 5.0)
        )
        self.proxy: str = str(proxy if proxy is not None else cfg.get("proxy", "") or "").strip()
        raw_sources = sources if sources is not None else cfg.get("sources", DEFAULT_SEARCH_SOURCES)
        self.sources: list[str] = [str(s).strip().lower() for s in raw_sources if str(s).strip()]
        if not self.sources:
            self.sources = list(DEFAULT_SEARCH_SOURCES)

        self.llm_client = llm_client
        self.lore_model = lore_model
        self.state = state
        self.stop_event = stop_event

        self.session = requests.Session()
        adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32)
        self.session.mount("https://", adapter)
        self.session.mount("http://", adapter)
        self.session.headers.update(
            {
                "User-Agent": (
                    "Sumiwataru/1.0 (https://github.com/sumiwataru; "
                    "light-novel-official-lore-lookup)"
                ),
                "Accept-Language": "zh-CN,zh;q=0.9,ja;q=0.8,en;q=0.6",
            }
        )
        if self.proxy:
            self.session.proxies.update({"http": self.proxy, "https": self.proxy})

        self._lock = threading.RLock()
        self._bgm_subject_cache: dict[str, dict[str, Any] | None] = {}
        self._bgm_chars_cache: dict[int, list[dict[str, Any]]] = {}
        self._wiki_book_text_cache: dict[str, tuple[str, str]] = {}
        self._moegirl_book_text_cache: dict[str, tuple[str, str]] = {}

    def close(self) -> None:
        self.session.close()

    def _http_get(self, url: str, params: dict[str, Any] | None = None) -> requests.Response:
        resp = self.session.get(url, params=params, timeout=self.timeout_sec)
        resp.raise_for_status()
        return resp

    def _http_post(self, url: str, json_body: dict[str, Any]) -> requests.Response:
        resp = self.session.post(url, json=json_body, timeout=self.timeout_sec)
        resp.raise_for_status()
        return resp

    # ------------------------------------------------------------------
    # Source A: Bangumi API
    # ------------------------------------------------------------------
    def _bgm_find_subject(self, query: str, subject_type: int = 1) -> dict[str, Any] | None:
        key = query.strip()
        if not key:
            return None
        cache_key = f"{subject_type}:{key}"
        with self._lock:
            if cache_key in self._bgm_subject_cache:
                return self._bgm_subject_cache[cache_key]

        candidates_to_try = [key]
        stripped = _strip_volume_suffix(key)
        if stripped and stripped != key:
            candidates_to_try.append(stripped)

        best_item: dict[str, Any] | None = None
        for q in candidates_to_try:
            url = f"https://api.bgm.tv/search/subject/{quote(q)}?type={subject_type}"
            resp = self._http_get(url, params={"responseGroup": "small"})
            data = resp.json()
            items = data.get("list") if isinstance(data, dict) else None
            best_score = 0.0
            if isinstance(items, list):
                for item in items:
                    if not isinstance(item, dict):
                        continue
                    s = max(
                        _score_text_similarity(q, str(item.get("name", ""))),
                        _score_text_similarity(q, str(item.get("name_cn", ""))),
                    )
                    if s > best_score:
                        best_score = s
                        best_item = item
                if best_item is None and items and isinstance(items[0], dict):
                    best_item = items[0]
            if best_item is not None:
                break

        with self._lock:
            self._bgm_subject_cache[cache_key] = best_item
        return best_item

    def _bgm_get_subject_characters(self, subject_id: int) -> list[dict[str, Any]]:
        with self._lock:
            if subject_id in self._bgm_chars_cache:
                return self._bgm_chars_cache[subject_id]
        url = f"https://api.bgm.tv/v0/subjects/{subject_id}/characters"
        resp = self._http_get(url)
        data = resp.json()
        chars = data if isinstance(data, list) else []
        with self._lock:
            self._bgm_chars_cache[subject_id] = chars
        return chars

    def _bgm_get_character_detail(self, char_id: int) -> dict[str, Any]:
        url = f"https://api.bgm.tv/v0/characters/{char_id}"
        resp = self._http_get(url)
        data = resp.json()
        return data if isinstance(data, dict) else {}

    def _search_bangumi(
        self,
        jp_term: str,
        category: str,
        book_title: str,
        search_hint: str,
    ) -> list[LoreCandidate]:
        candidates: list[LoreCandidate] = []
        had_http_success = False

        # 1. Book / Work title search (or direct proper title match)
        if category in ("book", "title", "work") or jp_term == book_title or (category != "character" and not book_title):
            subj = self._bgm_find_subject(jp_term)
            had_http_success = True
            if subj:
                raw_name = str(subj.get("name", "") or "")
                name_cn = str(subj.get("name_cn", "") or "").strip()
                sim = _score_text_similarity(jp_term, raw_name)
                if _is_valid_zh_name(name_cn, jp_term) and (
                    category in ("book", "title", "work") or sim >= 0.72
                ):
                    subj_id = subj.get("id")
                    url = str(subj.get("url") or (f"https://bgm.tv/subject/{subj_id}" if subj_id else ""))
                    snippet = str(subj.get("summary") or f"Bangumi subject: {raw_name}")[:240]
                    candidates.append(
                        LoreCandidate(
                            title=raw_name or name_cn,
                            zh_name=name_cn,
                            snippet=snippet,
                            source="bangumi",
                            url=url,
                            score=min(0.98, 0.85 + 0.12 * max(sim, 0.5)),
                        )
                    )

        # 2. Character search via book's Bangumi subject characters (try Novel type=1 first, then Anime type=2)
        if category == "character" and book_title:
            for subj_type in (1, 2):
                if candidates:
                    break
                try:
                    subj = self._bgm_find_subject(book_title, subject_type=subj_type)
                except Exception:
                    if subj_type == 1:
                        raise
                    break
                had_http_success = True
                if not (subj and subj.get("id")):
                    continue
                subj_id = int(subj["id"])
                for char in self._bgm_get_subject_characters(subj_id):
                    if not isinstance(char, dict):
                        continue
                    c_name = str(char.get("name", "") or "")
                    sim = _score_text_similarity(jp_term, c_name)
                    if sim < 0.72:
                        continue
                    zh_name = str(char.get("name_cn") or "").strip()
                    if not _is_valid_zh_name(zh_name, jp_term):
                        zh_name = _extract_bangumi_cn_from_infobox(char.get("infobox"))
                    if not _is_valid_zh_name(zh_name, jp_term) and char.get("id"):
                        try:
                            detail = self._bgm_get_character_detail(int(char["id"]))
                            zh_name = _extract_bangumi_cn_from_infobox(detail.get("infobox"))
                            if not _is_valid_zh_name(zh_name, jp_term):
                                zh_name = str(detail.get("name_cn") or "").strip()
                        except Exception:
                            pass
                    if _is_valid_zh_name(zh_name, jp_term):
                        cid = char.get("id", "")
                        c_url = str(char.get("url") or (f"https://bgm.tv/character/{cid}" if cid else ""))
                        relation = str(char.get("relation", ""))
                        snippet = f"{c_name} ({relation}) — 所属作品: {subj.get('name_cn') or subj.get('name', '')}".strip()
                        candidates.append(
                            LoreCandidate(
                                title=c_name,
                                zh_name=zh_name,
                                snippet=snippet[:240],
                                source="bangumi",
                                url=c_url,
                                score=min(0.99, 0.88 + 0.10 * sim),
                            )
                        )

        # 3. Bangumi v0 character keyword search fallback for characters
        if category == "character" and not candidates:
            try:
                resp = self._http_post(
                    "https://api.bgm.tv/v0/search/characters",
                    {"keyword": jp_term},
                )
                payload = resp.json()
                items = payload.get("data") if isinstance(payload, dict) else None
                if isinstance(items, list):
                    for item in items[:5]:
                        if not isinstance(item, dict):
                            continue
                        c_name = str(item.get("name", "") or "")
                        sim = _score_text_similarity(jp_term, c_name)
                        if sim < 0.65:
                            continue
                        zh_name = str(item.get("name_cn") or "").strip()
                        if not _is_valid_zh_name(zh_name, jp_term):
                            zh_name = _extract_bangumi_cn_from_infobox(item.get("infobox"))
                        if not _is_valid_zh_name(zh_name, jp_term) and item.get("id") and sim >= 0.72:
                            try:
                                detail = self._bgm_get_character_detail(int(item["id"]))
                                zh_name = _extract_bangumi_cn_from_infobox(detail.get("infobox"))
                                if not _is_valid_zh_name(zh_name, jp_term):
                                    zh_name = str(detail.get("name_cn") or "").strip()
                            except Exception:
                                pass
                        if not _is_valid_zh_name(zh_name, jp_term):
                            continue
                        summary = str(item.get("summary") or "")
                        book_bonus = 0.08 if book_title and book_title in summary else 0.0
                        cid = item.get("id", "")
                        candidates.append(
                            LoreCandidate(
                                title=c_name,
                                zh_name=zh_name,
                                snippet=summary[:240] or c_name,
                                source="bangumi",
                                url=f"https://bgm.tv/character/{cid}" if cid else "https://bgm.tv",
                                score=min(0.96, 0.78 + 0.10 * sim + book_bonus),
                            )
                        )
            except Exception:
                if not had_http_success:
                    raise

        return candidates

    # ------------------------------------------------------------------
    # Source B: Wikipedia API (ja -> zh langlinks & zhwiki)
    # ------------------------------------------------------------------
    def _jawiki_to_zhwiki_titles(self, query: str) -> list[tuple[str, str, str]]:
        """Query ja.wikipedia.org opensearch + langlinks=zh; returns [(ja_title, zh_title, extract)]."""
        if not query.strip():
            return []
        resp = self._http_get(
            "https://ja.wikipedia.org/w/api.php",
            params={"action": "opensearch", "search": query, "limit": 5, "format": "json"},
        )
        os_data = resp.json()
        titles = os_data[1] if isinstance(os_data, list) and len(os_data) >= 2 and isinstance(os_data[1], list) else []
        if not titles:
            return []

        q_resp = self._http_get(
            "https://ja.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "prop": "langlinks|extracts",
                "lllang": "zh",
                "exintro": 1,
                "explaintext": 1,
                "exchars": 300,
                "titles": "|".join(str(t) for t in titles[:5]),
                "format": "json",
            },
        )
        q_data = q_resp.json()
        pages = ((q_data.get("query") or {}).get("pages") or {}) if isinstance(q_data, dict) else {}
        results: list[tuple[str, str, str]] = []
        for page in pages.values():
            if not isinstance(page, dict):
                continue
            ja_title = str(page.get("title", ""))
            extract = str(page.get("extract", ""))
            for ll in page.get("langlinks") or []:
                if isinstance(ll, dict) and ll.get("lang") == "zh" and ll.get("*"):
                    results.append((ja_title, str(ll["*"]), extract))
        return results

    def _fetch_zhwiki_book_text(self, book_title: str) -> tuple[str, str]:
        """Resolve book_title to its zh.wikipedia.org article title + text (cached)."""
        key = book_title.strip()
        if not key:
            return "", ""
        with self._lock:
            if key in self._wiki_book_text_cache:
                return self._wiki_book_text_cache[key]

        zh_title = ""
        text = ""
        try:
            links = self._jawiki_to_zhwiki_titles(_strip_volume_suffix(key))
            if links:
                zh_title = links[0][1]
                r = self._http_get(
                    "https://zh.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "prop": "extracts",
                        "explaintext": 1,
                        "exchars": 18000,
                        "variant": "zh-cn",
                        "titles": zh_title,
                        "format": "json",
                    },
                )
                pages = ((r.json().get("query") or {}).get("pages") or {})
                for p in pages.values():
                    if isinstance(p, dict) and p.get("extract"):
                        if p.get("title"):
                            zh_title = str(p["title"])
                        text = str(p["extract"])
                        break
        except Exception:
            pass

        with self._lock:
            self._wiki_book_text_cache[key] = (zh_title, text)
        return zh_title, text

    def _search_wikipedia(
        self,
        jp_term: str,
        category: str,
        book_title: str,
        search_hint: str,
    ) -> list[LoreCandidate]:
        candidates: list[LoreCandidate] = []

        # 1. ja.wikipedia.org opensearch -> langlinks=zh
        queries = [jp_term]
        if book_title and book_title != jp_term:
            queries.append(f"{book_title} {jp_term}")
        for q in queries:
            for ja_title, zh_raw_title, extract in self._jawiki_to_zhwiki_titles(q):
                zh_name = _clean_title(zh_raw_title)
                sim = _score_text_similarity(jp_term, _clean_title(ja_title))
                if not _is_valid_zh_name(zh_name, jp_term):
                    continue
                if sim >= 0.65 or jp_term in ja_title or jp_term in extract:
                    score = 0.91 if sim >= 0.85 else 0.78
                    url = f"https://zh.wikipedia.org/wiki/{quote(zh_raw_title.replace(' ', '_'))}"
                    candidates.append(
                        LoreCandidate(
                            title=zh_raw_title,
                            zh_name=zh_name,
                            snippet=extract[:240] or f"ja.wikipedia ({ja_title}) -> zhwiki ({zh_raw_title})",
                            source="wikipedia",
                            url=url,
                            score=score,
                        )
                    )

        # 2. Scan book's zhwiki article for character/term mentions (space-tolerant)
        if book_title and book_title != jp_term:
            zh_book_title, book_text = self._fetch_zhwiki_book_text(book_title)
            window = _find_term_window_in_text(jp_term, book_text)
            if window:
                zh_name, sc = _extract_zh_name_from_text(jp_term, zh_book_title, window, book_title)
                if _is_valid_zh_name(zh_name, jp_term):
                    url = f"https://zh.wikipedia.org/wiki/{quote(zh_book_title.replace(' ', '_'))}"
                    candidates.append(
                        LoreCandidate(
                            title=zh_book_title,
                            zh_name=zh_name,
                            snippet=window.strip()[:240],
                            source="wikipedia",
                            url=url,
                            score=max(sc, 0.86),
                        )
                    )

        # 3. Direct zh.wikipedia.org search (opensearch -> extracts or list=search)
        try:
            search_q = f"{book_title} {jp_term}".strip() if book_title and book_title != jp_term else jp_term
            os_resp = self._http_get(
                "https://zh.wikipedia.org/w/api.php",
                params={"action": "opensearch", "search": jp_term, "limit": 5, "format": "json"},
            )
            os_json = os_resp.json()
            zh_titles = os_json[1] if isinstance(os_json, list) and len(os_json) >= 2 and isinstance(os_json[1], list) else []
            zh_descs = os_json[2] if isinstance(os_json, list) and len(os_json) >= 3 and isinstance(os_json[2], list) else []
            zh_urls = os_json[3] if isinstance(os_json, list) and len(os_json) >= 4 and isinstance(os_json[3], list) else []

            if zh_titles:
                extracts_by_title: dict[str, str] = {}
                try:
                    ex_resp = self._http_get(
                        "https://zh.wikipedia.org/w/api.php",
                        params={
                            "action": "query",
                            "prop": "extracts",
                            "exintro": 1,
                            "explaintext": 1,
                            "exchars": 350,
                            "variant": "zh-cn",
                            "titles": "|".join(str(t) for t in zh_titles[:5]),
                            "format": "json",
                        },
                    )
                    ex_pages = (ex_resp.json().get("query") or {}).get("pages") or {}
                    for p in ex_pages.values():
                        if isinstance(p, dict) and p.get("title"):
                            extracts_by_title[str(p["title"])] = str(p.get("extract", ""))
                except Exception:
                    pass

                for idx, title in enumerate(zh_titles[:5]):
                    t_str = str(title)
                    snippet = extracts_by_title.get(t_str) or (str(zh_descs[idx]) if idx < len(zh_descs) else "")
                    page_url = (
                        str(zh_urls[idx])
                        if idx < len(zh_urls) and zh_urls[idx]
                        else f"https://zh.wikipedia.org/wiki/{quote(t_str.replace(' ', '_'))}"
                    )
                    zh_name, sc = _extract_zh_name_from_text(jp_term, t_str, snippet, book_title)
                    if _is_valid_zh_name(zh_name, jp_term):
                        candidates.append(
                            LoreCandidate(
                                title=t_str,
                                zh_name=zh_name,
                                snippet=snippet[:240],
                                source="wikipedia",
                                url=page_url,
                                score=sc,
                            )
                        )
            else:
                # Full-text search on zhwiki when prefix opensearch yields nothing
                sr_resp = self._http_get(
                    "https://zh.wikipedia.org/w/api.php",
                    params={
                        "action": "query",
                        "list": "search",
                        "srsearch": search_q,
                        "srlimit": 5,
                        "variant": "zh-cn",
                        "format": "json",
                    },
                )
                hits = ((sr_resp.json().get("query") or {}).get("search") or [])
                for hit in hits:
                    if not isinstance(hit, dict):
                        continue
                    t_str = str(hit.get("title", ""))
                    raw_snip = re.sub(r"<[^>]+>", "", str(hit.get("snippet", "")))
                    zh_name, sc = _extract_zh_name_from_text(jp_term, t_str, raw_snip, book_title)
                    if _is_valid_zh_name(zh_name, jp_term):
                        candidates.append(
                            LoreCandidate(
                                title=t_str,
                                zh_name=zh_name,
                                snippet=raw_snip[:240],
                                source="wikipedia",
                                url=f"https://zh.wikipedia.org/wiki/{quote(t_str.replace(' ', '_'))}",
                                score=sc,
                            )
                        )
        except Exception:
            if not candidates:
                raise

        return candidates

    # ------------------------------------------------------------------
    # Source C: Moegirlpedia API
    # ------------------------------------------------------------------
    def _moegirl_fetch_extracts(self, titles: list[str], exchars: int = 400) -> dict[str, str]:
        if not titles:
            return {}
        resp = self._http_get(
            "https://zh.moegirl.org.cn/api.php",
            params={
                "action": "query",
                "prop": "extracts",
                "exintro": 1,
                "explaintext": 1,
                "exchars": exchars,
                "titles": "|".join(titles[:5]),
                "format": "json",
            },
        )
        pages = ((resp.json().get("query") or {}).get("pages") or {})
        out: dict[str, str] = {}
        for p in pages.values():
            if isinstance(p, dict) and p.get("title"):
                out[str(p["title"])] = str(p.get("extract", ""))
        return out

    def _search_moegirl(
        self,
        jp_term: str,
        category: str,
        book_title: str,
        search_hint: str,
    ) -> list[LoreCandidate]:
        candidates: list[LoreCandidate] = []
        os_resp = self._http_get(
            "https://zh.moegirl.org.cn/api.php",
            params={"action": "opensearch", "search": jp_term, "limit": 5, "format": "json"},
        )
        os_data = os_resp.json()
        titles = os_data[1] if isinstance(os_data, list) and len(os_data) >= 2 and isinstance(os_data[1], list) else []
        descs = os_data[2] if isinstance(os_data, list) and len(os_data) >= 3 and isinstance(os_data[2], list) else []
        urls = os_data[3] if isinstance(os_data, list) and len(os_data) >= 4 and isinstance(os_data[3], list) else []

        if titles:
            extracts: dict[str, str] = {}
            try:
                extracts = self._moegirl_fetch_extracts([str(t) for t in titles[:5]])
            except Exception:
                pass
            for idx, t in enumerate(titles[:5]):
                t_str = str(t)
                snippet = extracts.get(t_str) or (str(descs[idx]) if idx < len(descs) else "")
                page_url = (
                    str(urls[idx])
                    if idx < len(urls) and urls[idx]
                    else f"https://zh.moegirl.org.cn/{quote(t_str)}"
                )
                zh_name, sc = _extract_zh_name_from_text(jp_term, t_str, snippet, book_title)
                if _is_valid_zh_name(zh_name, jp_term):
                    candidates.append(
                        LoreCandidate(
                            title=t_str,
                            zh_name=zh_name,
                            snippet=snippet[:240],
                            source="moegirl",
                            url=page_url,
                            score=min(0.95, sc + 0.04),
                        )
                    )
        else:
            search_q = f"{book_title} {jp_term}".strip() if book_title and book_title != jp_term else jp_term
            sr_resp = self._http_get(
                "https://zh.moegirl.org.cn/api.php",
                params={
                    "action": "query",
                    "list": "search",
                    "srsearch": search_q,
                    "srlimit": 5,
                    "format": "json",
                },
            )
            hits = ((sr_resp.json().get("query") or {}).get("search") or [])
            hit_titles = [str(h.get("title", "")) for h in hits if isinstance(h, dict) and h.get("title")]
            extracts = self._moegirl_fetch_extracts(hit_titles) if hit_titles else {}
            for hit in hits:
                if not isinstance(hit, dict):
                    continue
                t_str = str(hit.get("title", ""))
                raw_snip = extracts.get(t_str) or re.sub(r"<[^>]+>", "", str(hit.get("snippet", "")))
                zh_name, sc = _extract_zh_name_from_text(jp_term, t_str, raw_snip, book_title)
                if _is_valid_zh_name(zh_name, jp_term):
                    candidates.append(
                        LoreCandidate(
                            title=t_str,
                            zh_name=zh_name,
                            snippet=raw_snip[:240],
                            source="moegirl",
                            url=f"https://zh.moegirl.org.cn/{quote(t_str)}",
                            score=sc,
                        )
                    )

        return candidates

    # ------------------------------------------------------------------
    # Source D: Bing / DuckDuckGo HTML fallback
    # ------------------------------------------------------------------
    def _build_web_query(self, jp_term: str, book_title: str, search_hint: str) -> str:
        parts = []
        if book_title and book_title.strip() and book_title.strip() not in jp_term:
            parts.append(book_title.strip())
        parts.append(jp_term.strip())
        if search_hint and search_hint.strip():
            parts.append(search_hint.strip())
        parts.append("中文 译名")
        return " ".join(parts)

    def _search_bing(
        self,
        jp_term: str,
        category: str,
        book_title: str,
        search_hint: str,
    ) -> list[LoreCandidate]:
        query = self._build_web_query(jp_term, book_title, search_hint)
        resp = self._http_get(
            "https://www.bing.com/search",
            params={"q": query, "setlang": "zh-Hans"},
        )
        candidates: list[LoreCandidate] = []
        try:
            doc = lxml_html.fromstring(resp.text)
            for item in doc.xpath("//li[contains(@class,'b_algo')]")[:6]:
                links = item.xpath(".//h2//a")
                if not links:
                    continue
                title = " ".join(links[0].itertext()).strip()
                href = str(links[0].get("href") or "").strip()
                snip_nodes = item.xpath(".//*[contains(@class,'b_caption')]//p | .//p")
                snippet = " ".join(snip_nodes[0].itertext()).strip() if snip_nodes else ""
                zh_name, sc = _extract_zh_name_from_text(jp_term, title, snippet, book_title)
                if _is_valid_zh_name(zh_name, jp_term):
                    candidates.append(
                        LoreCandidate(
                            title=title,
                            zh_name=zh_name,
                            snippet=snippet[:240],
                            source="bing",
                            url=href,
                            score=min(0.82, sc),
                        )
                    )
        except Exception:
            pass
        return candidates

    def _search_ddg(
        self,
        jp_term: str,
        category: str,
        book_title: str,
        search_hint: str,
    ) -> list[LoreCandidate]:
        query = self._build_web_query(jp_term, book_title, search_hint)
        resp = self._http_get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
        )
        candidates: list[LoreCandidate] = []
        try:
            doc = lxml_html.fromstring(resp.text)
            for item in doc.xpath("//*[contains(@class,'result')]")[:8]:
                links = item.xpath(".//a[contains(@class,'result__a')]")
                if not links:
                    continue
                title = " ".join(links[0].itertext()).strip()
                raw_href = str(links[0].get("href") or "").strip()
                url = self._unwrap_ddg_url(raw_href)
                snip_nodes = item.xpath(".//*[contains(@class,'result__snippet')]")
                snippet = " ".join(snip_nodes[0].itertext()).strip() if snip_nodes else ""
                zh_name, sc = _extract_zh_name_from_text(jp_term, title, snippet, book_title)
                if _is_valid_zh_name(zh_name, jp_term):
                    candidates.append(
                        LoreCandidate(
                            title=title,
                            zh_name=zh_name,
                            snippet=snippet[:240],
                            source="ddg",
                            url=url,
                            score=min(0.80, sc),
                        )
                    )
        except Exception:
            pass
        return candidates

    @staticmethod
    def _unwrap_ddg_url(href: str) -> str:
        if "uddg=" in href:
            parsed = urlparse(href)
            qs = parse_qs(parsed.query)
            if "uddg" in qs and qs["uddg"]:
                return unquote(qs["uddg"][0])
        return href

    # ------------------------------------------------------------------
    # Orchestration & LLM Disambiguation
    # ------------------------------------------------------------------
    def _run_source(
        self,
        source_name: str,
        jp_term: str,
        category: str,
        book_title: str,
        search_hint: str,
    ) -> list[LoreCandidate]:
        dispatch: dict[str, Callable[[str, str, str, str], list[LoreCandidate]]] = {
            "bangumi": self._search_bangumi,
            "wikipedia": self._search_wikipedia,
            "moegirl": self._search_moegirl,
            "bing": self._search_bing,
            "ddg": self._search_ddg,
        }
        fn = dispatch.get(source_name)
        if fn is None:
            return []
        return fn(jp_term, category, book_title, search_hint)

    @staticmethod
    def _aggregate_candidates(candidates: list[LoreCandidate]) -> list[LoreCandidate]:
        """Deduplicate and boost candidates supported by multiple independent sources."""
        by_zh_sources: dict[str, set[str]] = {}
        best_per_pair: dict[tuple[str, str], LoreCandidate] = {}
        for c in candidates:
            if not _is_valid_zh_name(c.zh_name):
                continue
            by_zh_sources.setdefault(c.zh_name, set()).add(c.source)
            pair = (c.zh_name, c.source)
            prev = best_per_pair.get(pair)
            if prev is None or c.score > prev.score:
                best_per_pair[pair] = c

        ranked: list[LoreCandidate] = []
        for cand in best_per_pair.values():
            consensus = len(by_zh_sources.get(cand.zh_name, set()))
            boost = 0.06 * max(0, consensus - 1)
            ranked.append(
                LoreCandidate(
                    title=cand.title,
                    zh_name=cand.zh_name,
                    snippet=cand.snippet,
                    source=cand.source,
                    url=cand.url,
                    score=min(1.0, cand.score + boost),
                )
            )
        ranked.sort(key=lambda c: c.score, reverse=True)
        return ranked

    def _disambiguate_with_llm(
        self,
        jp_term: str,
        category: str,
        book_title: str,
        candidates: list[LoreCandidate],
        stop_event: Any = None,
    ) -> LoreCandidate | None:
        if not candidates:
            return None
        top = candidates[0]
        fallback_pick = top if top.score >= 0.72 else None
        if not self.llm_client or not self.lore_model:
            # Without LLM disambiguation, avoid auto-accepting noisy low-confidence fallback hits.
            return fallback_pick
        cancel = stop_event if stop_event is not None else self.stop_event
        if cancel is not None and cancel.is_set():
            raise InterruptedError("Lore disambiguation cancelled by stop_event")
        try:
            from sumiwataru.prompts import build_lore_disambiguation_prompts

            cand_dicts = [c.to_dict() for c in candidates[:6]]
            sys_p, usr_p = build_lore_disambiguation_prompts(
                jp_term=jp_term,
                category=category,
                book_title=book_title,
                candidates=cand_dicts,
            )
            call_kwargs: dict[str, Any] = {
                "model": self.lore_model,
                "system_prompt": sys_p,
                "user_prompt": usr_p,
                "temperature": 0.1,
            }
            if cancel is not None:
                call_kwargs["stop_event"] = cancel
            res = self.llm_client.chat_json(**call_kwargs)
            if not isinstance(res, dict):
                return fallback_pick
            if res.get("found") is False:
                return None
            picked_zh = str(res.get("zh_name") or "").strip()
            if not picked_zh:
                return None
            for cand in candidates:
                if cand.zh_name == picked_zh:
                    return cand
            if _is_valid_zh_name(picked_zh, jp_term):
                return LoreCandidate(
                    title=top.title,
                    zh_name=picked_zh,
                    snippet=str(res.get("reason") or top.snippet)[:240],
                    source=top.source,
                    url=top.url,
                    score=max(top.score, 0.85),
                )
        except InterruptedError:
            raise
        except Exception:
            pass
        return fallback_pick

    def _check_cache(self, jp_term: str, book_title: str) -> LoreResult | None:
        if self.state is None or not hasattr(self.state, "get_lore_cache"):
            return None
        cached = self.state.get_lore_cache(jp_term)
        if not isinstance(cached, dict):
            return None
        cached_book = str(cached.get("book_title", "") or "")
        if book_title and cached_book and cached_book != book_title:
            return None
        status = str(cached.get("status", ""))
        zh_name = str(cached.get("zh_name", "") or "")
        if status == "not_found" or not zh_name:
            cached_at = cached.get("cached_at")
            if cached_at is not None:
                try:
                    if (time.time() - float(cached_at)) > 86400.0:
                        return None
                except (TypeError, ValueError):
                    pass
            return LoreResult.from_dict(cached, status_override="not_found")
        return LoreResult.from_dict(cached, status_override="cached")

    def _write_cache(self, jp_term: str, book_title: str, result: LoreResult) -> None:
        if self.state is None or not hasattr(self.state, "set_lore_cache"):
            return
        if result.status == "error":
            return
        payload = result.to_dict()
        payload["book_title"] = book_title
        payload["cached_at"] = time.time()
        self.state.set_lore_cache(jp_term, payload)

    def search_term(
        self,
        jp_term: str,
        category: str = "term",
        book_title: str = "",
        search_hint: str = "",
    ) -> LoreResult:
        term = (jp_term or "").strip()
        if not term:
            return LoreResult(jp_term=jp_term, zh_name="", status="not_found")

        cached = self._check_cache(term, book_title)
        if cached is not None:
            return cached

        if not self.enabled:
            return LoreResult(
                jp_term=term,
                zh_name="",
                status="not_found",
                snippet="search disabled",
            )

        bangumi_applicable = (
            category in ("book", "title", "work", "character")
            or not book_title
            or term == book_title
        )
        structured = [
            s
            for s in self.sources
            if s in STRUCTURED_SOURCES and (s != "bangumi" or bangumi_applicable)
        ]
        fallback = [s for s in self.sources if s in FALLBACK_SOURCES]

        all_candidates: list[LoreCandidate] = []
        errors: list[str] = []
        succeeded_sources = 0

        if structured:
            with ThreadPoolExecutor(max_workers=min(4, len(structured))) as pool:
                fut_map = {
                    pool.submit(self._run_source, src, term, category, book_title, search_hint): src
                    for src in structured
                }
                for fut in as_completed(fut_map):
                    src = fut_map[fut]
                    try:
                        hits = fut.result()
                        succeeded_sources += 1
                        all_candidates.extend(hits)
                    except Exception as exc:
                        errors.append(f"{src}: {exc}")

        ranked = self._aggregate_candidates(all_candidates)
        need_fallback = bool(fallback) and (not ranked or ranked[0].score < 0.80)

        if need_fallback:
            with ThreadPoolExecutor(max_workers=min(2, len(fallback))) as pool:
                fut_map = {
                    pool.submit(self._run_source, src, term, category, book_title, search_hint): src
                    for src in fallback
                }
                for fut in as_completed(fut_map):
                    src = fut_map[fut]
                    try:
                        hits = fut.result()
                        succeeded_sources += 1
                        all_candidates.extend(hits)
                    except Exception as exc:
                        errors.append(f"{src}: {exc}")
            ranked = self._aggregate_candidates(all_candidates)

        if not ranked:
            if errors and succeeded_sources == 0:
                return LoreResult(
                    jp_term=term,
                    zh_name="",
                    status="error",
                    snippet="; ".join(errors)[:240],
                    candidates=[],
                )
            not_found_res = LoreResult(
                jp_term=term,
                zh_name="",
                status="not_found",
                snippet="",
                candidates=[],
            )
            if not errors:
                self._write_cache(term, book_title, not_found_res)
            return not_found_res

        chosen = self._disambiguate_with_llm(term, category, book_title, ranked)
        if chosen is None or not _is_valid_zh_name(chosen.zh_name, term):
            not_found_res = LoreResult(
                jp_term=term,
                zh_name="",
                status="not_found",
                candidates=ranked,
            )
            if not errors:
                self._write_cache(term, book_title, not_found_res)
            return not_found_res

        res = LoreResult(
            jp_term=term,
            zh_name=chosen.zh_name,
            status="official_found",
            source=chosen.source,
            evidence_url=chosen.url,
            snippet=chosen.snippet,
            candidates=ranked,
        )
        self._write_cache(term, book_title, res)
        return res

    def batch_lookup_glossary(
        self,
        state: Any,
        book_title: str = "",
        progress_cb: Callable[[int, int, str, LoreResult], None] | None = None,
        max_workers: int = 6,
    ) -> dict[str, LoreResult]:
        """Concurrently verify uncertain glossary entries & characters online and update state."""
        old_state = self.state
        self.state = state
        try:
            tasks: list[tuple[str, str, str]] = []  # (jp_term, kind: 'character'|'term', search_hint)
            seen: set[str] = set()

            # Prefer state.get_uncertain_entries() when available
            if hasattr(state, "get_uncertain_entries"):
                uncertain = state.get_uncertain_entries()
                if isinstance(uncertain, dict):
                    for jp, info in (uncertain.get("characters") or {}).items():
                        if jp not in seen:
                            hint = str(info.get("search_hint", "") if isinstance(info, dict) else "")
                            tasks.append((jp, "character", hint))
                            seen.add(jp)
                    for jp, info in (uncertain.get("terms") or {}).items():
                        if jp not in seen:
                            cat = str(info.get("category", "term") if isinstance(info, dict) else "term")
                            hint = str(info.get("search_hint", "") if isinstance(info, dict) else "")
                            tasks.append((jp, cat or "term", hint))
                            seen.add(jp)
                elif isinstance(uncertain, list):
                    for item in uncertain:
                        if isinstance(item, dict) and item.get("jp_term"):
                            jp = str(item["jp_term"])
                            if jp not in seen:
                                tasks.append(
                                    (
                                        jp,
                                        str(item.get("category", "term")),
                                        str(item.get("search_hint", "")),
                                    )
                                )
                                seen.add(jp)

            # Also check unlocked characters not yet verified by official search
            glossary = getattr(state, "glossary", {}) or {}
            for jp, info in (glossary.get("characters") or {}).items():
                if not isinstance(info, dict) or jp in seen:
                    continue
                if info.get("locked") or info.get("source") in ("official_web", "user"):
                    continue
                tasks.append((jp, "character", str(info.get("search_hint", ""))))
                seen.add(jp)

            for jp, info in (glossary.get("terms") or {}).items():
                if not isinstance(info, dict) or jp in seen:
                    continue
                if info.get("locked") or info.get("source") in ("official_web", "user"):
                    continue
                if info.get("confidence", "uncertain") == "uncertain":
                    tasks.append((jp, str(info.get("category", "term") or "term"), str(info.get("search_hint", ""))))
                    seen.add(jp)

            if not tasks:
                return {}

            results: dict[str, LoreResult] = {}
            total = len(tasks)
            worker_count = max(1, min(int(max_workers), total))

            with ThreadPoolExecutor(max_workers=worker_count) as pool:
                fut_map = {
                    pool.submit(
                        self.search_term,
                        jp_term,
                        category=cat,
                        book_title=book_title,
                        search_hint=hint,
                    ): (jp_term, cat)
                    for jp_term, cat, hint in tasks
                }
                done_count = 0
                for fut in as_completed(fut_map):
                    jp_term, cat = fut_map[fut]
                    try:
                        res = fut.result()
                    except Exception as exc:
                        res = LoreResult(
                            jp_term=jp_term,
                            zh_name="",
                            status="error",
                            snippet=str(exc)[:200],
                        )
                    results[jp_term] = res
                    done_count += 1

                    # Update glossary when official Chinese name is found (never overwrite locked)
                    if res.status in ("official_found", "cached") and res.zh_name:
                        self._apply_result_to_state(state, jp_term, cat, res)

                    if progress_cb is not None:
                        try:
                            progress_cb(done_count, total, jp_term, res)
                        except Exception:
                            pass

            if hasattr(state, "save_glossary") and not hasattr(state, "upsert_term"):
                state.save_glossary()
            return results
        finally:
            self.state = old_state

    @staticmethod
    def _apply_result_to_state(state: Any, jp_term: str, category: str, res: LoreResult) -> None:
        glossary = getattr(state, "glossary", {}) or {}
        chars = glossary.get("characters") or {}
        terms = glossary.get("terms") or {}

        is_char = category == "character" or jp_term in chars
        if is_char:
            cur = chars.get(jp_term)
            if isinstance(cur, dict) and cur.get("locked"):
                return
            if hasattr(state, "upsert_character"):
                state.upsert_character(
                    jp_term,
                    zh_name=res.zh_name,
                    source="official_web",
                    confidence="high",
                    evidence_url=res.evidence_url,
                    evidence_snippet=res.snippet[:200],
                    notes=(cur or {}).get("notes", "") or res.snippet[:120],
                )
            else:
                entry = dict(cur) if isinstance(cur, dict) else {}
                entry.update(
                    {
                        "zh_name": res.zh_name,
                        "source": "official_web",
                        "confidence": "high",
                        "evidence_url": res.evidence_url,
                        "evidence_snippet": res.snippet[:200],
                    }
                )
                glossary.setdefault("characters", {})[jp_term] = entry
        else:
            cur = terms.get(jp_term)
            if isinstance(cur, dict) and cur.get("locked"):
                return
            if hasattr(state, "upsert_term"):
                state.upsert_term(
                    jp_term,
                    zh_name=res.zh_name,
                    category=category if category != "character" else "term",
                    source="official_web",
                    confidence="high",
                    evidence_url=res.evidence_url,
                    evidence_snippet=res.snippet[:200],
                    notes=(cur or {}).get("notes", "") or res.snippet[:120],
                )
            else:
                entry = dict(cur) if isinstance(cur, dict) else {}
                entry.update(
                    {
                        "zh_name": res.zh_name,
                        "category": category,
                        "source": "official_web",
                        "confidence": "high",
                        "evidence_url": res.evidence_url,
                        "evidence_snippet": res.snippet[:200],
                    }
                )
                glossary.setdefault("terms", {})[jp_term] = entry
