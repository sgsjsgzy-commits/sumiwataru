"""澄渡 · Sumiwataru — Thread-safe persistent WorkState for glossary v2, chapter checkpoints, summaries, and lore cache."""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any

from filelock import FileLock

from .epub_io import get_spine_html_paths, parse_chapter, parse_txt_book, unpack_epub
from .postprocess import clean_punctuation

def _atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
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


_PURE_KANJI_RE = re.compile(r"^[\u4E00-\u9FFF]+$")
_NAME_SPLIT_RE = re.compile(r"[\s　・･·]+")


def _normalize_str_list(raw: Any) -> list[str]:
    if isinstance(raw, str):
        items = [s.strip() for s in re.split(r"[\r\n,，、]+", raw) if s.strip()]
    elif isinstance(raw, list):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        return []
    return list(dict.fromkeys(items))


def _normalize_style_profile(raw: Any) -> dict[str, Any]:
    info = dict(raw) if isinstance(raw, dict) else {}

    def _norm_lines(val: Any) -> list[str]:
        if isinstance(val, str):
            items = [s.strip() for s in val.splitlines() if s.strip()]
        elif isinstance(val, list):
            items = [str(x).strip() for x in val if str(x).strip()]
        else:
            return []
        return list(dict.fromkeys(items))

    return {
        "genre_tone": str(info.get("genre_tone") or "").strip(),
        "narrative_pov": str(info.get("narrative_pov") or "").strip(),
        "dialogue_rhythm": str(info.get("dialogue_rhythm") or "").strip(),
        "address_rules": _norm_lines(info.get("address_rules")),
        "motifs_and_wordplay": _norm_lines(info.get("motifs_and_wordplay")),
    }


def _name_variants_for_match(jp_name: str, info: dict[str, Any] | None = None, *, is_character: bool = False) -> list[str]:
    """Return surface keys that should trigger glossary recall (full name, explicit aliases, surname/given-name parts)."""
    variants: list[str] = []
    base = (jp_name or "").strip()
    if base:
        variants.append(base)
        compact = re.sub(r"[\s　]+", "", base)
        if compact and compact != base:
            variants.append(compact)
    if isinstance(info, dict):
        for alias in _normalize_str_list(info.get("aliases")):
            if alias not in variants:
                variants.append(alias)
    if is_character and base:
        parts = [p for p in _NAME_SPLIT_RE.split(base) if len(p) >= 2]
        for part in parts:
            if part not in variants:
                variants.append(part)
        compact = re.sub(r"[\s　]+", "", base)
        if _PURE_KANJI_RE.match(compact):
            if len(compact) == 4:
                for half in (compact[:2], compact[2:]):
                    if half not in variants:
                        variants.append(half)
            elif len(compact) == 3:
                if compact[:2] not in variants:
                    variants.append(compact[:2])
    return variants


def _entry_matches_text(jp_key: str, info: dict[str, Any] | None, text: str, *, is_character: bool = False) -> bool:
    if not text or not jp_key:
        return False
    compact_text = re.sub(r"[\s　]+", "", text)
    for variant in _name_variants_for_match(jp_key, info, is_character=is_character):
        if variant in text or variant in compact_text:
            return True
    return False


def _normalize_character_entry(jp_name: str, raw: Any) -> dict[str, Any]:
    if isinstance(raw, str):
        return {
            "zh_name": raw.strip() or jp_name,
            "gender": "未知",
            "first_person": "",
            "speech_style": "",
            "notes": "",
            "aliases": [],
            "source": "ai",
            "confidence": "high",
            "evidence_url": "",
            "evidence_snippet": "",
            "search_hint": "",
            "locked": False,
        }
    info = dict(raw) if isinstance(raw, dict) else {}
    return {
        "zh_name": str(info.get("zh_name") or jp_name).strip(),
        "gender": str(info.get("gender") or "未知").strip(),
        "first_person": str(info.get("first_person") or "").strip(),
        "speech_style": str(info.get("speech_style") or "").strip(),
        "notes": str(info.get("notes") or "").strip(),
        "aliases": _normalize_str_list(info.get("aliases")),
        "source": str(info.get("source") or "ai").strip(),
        "confidence": str(info.get("confidence") or "high").strip(),
        "evidence_url": str(info.get("evidence_url") or "").strip(),
        "evidence_snippet": str(info.get("evidence_snippet") or "").strip(),
        "search_hint": str(info.get("search_hint") or "").strip(),
        "locked": bool(info.get("locked", False)),
    }


def _normalize_term_entry(jp_term: str, raw: Any) -> dict[str, Any]:
    # Auto-migrate legacy v4 string terms -> v2 structured term dicts
    if isinstance(raw, str):
        return {
            "zh_name": raw.strip() or jp_term,
            "category": "term",
            "notes": "",
            "source": "ai",
            "confidence": "high",
            "evidence_url": "",
            "evidence_snippet": "",
            "search_hint": "",
            "locked": False,
        }
    info = dict(raw) if isinstance(raw, dict) else {}
    return {
        "zh_name": str(info.get("zh_name") or jp_term).strip(),
        "category": str(info.get("category") or "term").strip(),
        "notes": str(info.get("notes") or "").strip(),
        "source": str(info.get("source") or "ai").strip(),
        "confidence": str(info.get("confidence") or "high").strip(),
        "evidence_url": str(info.get("evidence_url") or "").strip(),
        "evidence_snippet": str(info.get("evidence_snippet") or "").strip(),
        "search_hint": str(info.get("search_hint") or "").strip(),
        "locked": bool(info.get("locked", False)),
    }


class WorkState:
    """Thread-safe manager for glossary v2, chapter summaries, checkpoints, and lore cache."""

    def __init__(self, work_dir: Path | str) -> None:
        self._lock = threading.RLock()
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.glossary_path = self.work_dir / "glossary.json"
        self._glossary_lock = FileLock(str(self.glossary_path) + ".lock", timeout=30)
        self.checkpoint_dir = self.work_dir / "checkpoints"
        self.checkpoint_dir.mkdir(parents=True, exist_ok=True)
        self.lore_cache_path = self.work_dir / "lore_cache.json"
        self._chapter_order: list[str] = []
        with self._glossary_lock:
            self.glossary: dict[str, Any] = self._load_glossary()
        self._lore_cache: dict[str, Any] = self._load_lore_cache()

    def _empty_glossary(self) -> dict[str, Any]:
        return {
            "schema_version": 2,
            "book_meta": {
                "title": "",
                "author": "",
                "language": "ja",
                "zh_title": "",
            },
            "style_profile": _normalize_style_profile({}),
            "characters": {},
            "terms": {},
            "chapter_summaries": [],
        }

    def _load_glossary(self) -> dict[str, Any]:
        with self._lock:
            if not self.glossary_path.is_file():
                return self._empty_glossary()
            raw = json.loads(self.glossary_path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                return self._empty_glossary()

            migrated = False
            book_meta = raw.get("book_meta")
            if not isinstance(book_meta, dict):
                book_meta = {"title": "", "author": "", "language": "ja", "zh_title": ""}
                migrated = True
            else:
                book_meta = {
                    "title": str(book_meta.get("title") or ""),
                    "author": str(book_meta.get("author") or ""),
                    "language": str(book_meta.get("language") or "ja"),
                    "zh_title": str(book_meta.get("zh_title") or ""),
                }

            chars: dict[str, dict[str, Any]] = {}
            for jp_name, val in (raw.get("characters") or {}).items():
                if not jp_name:
                    continue
                norm = _normalize_character_entry(jp_name, val)
                if val != norm:
                    migrated = True
                chars[jp_name] = norm

            terms: dict[str, dict[str, Any]] = {}
            for jp_term, val in (raw.get("terms") or {}).items():
                if not jp_term:
                    continue
                if isinstance(val, str):
                    migrated = True
                norm = _normalize_term_entry(jp_term, val)
                if val != norm:
                    migrated = True
                terms[jp_term] = norm

            summaries: list[dict[str, str]] = []
            for item in raw.get("chapter_summaries") or []:
                if isinstance(item, dict) and item.get("href"):
                    summaries.append(
                        {"href": str(item["href"]), "summary": str(item.get("summary") or "")}
                    )

            raw_profile = raw.get("style_profile")
            style_profile = _normalize_style_profile(raw_profile)
            if raw_profile is not None and raw_profile != style_profile:
                migrated = True

            data = {
                "schema_version": 2,
                "book_meta": book_meta,
                "style_profile": style_profile,
                "characters": chars,
                "terms": terms,
                "chapter_summaries": summaries,
            }
            if raw.get("schema_version") != 2:
                migrated = True
            if migrated:
                _atomic_write_json(self.glossary_path, data)
            return data

    def save_glossary(self) -> None:
        with self._lock, self._glossary_lock:
            _atomic_write_json(self.glossary_path, self.glossary)

    def set_book_meta(
        self,
        title: str | None = None,
        author: str | None = None,
        language: str | None = None,
        zh_title: str | None = None,
    ) -> dict[str, Any]:
        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            meta = self.glossary.setdefault("book_meta", {})
            if title is not None:
                meta["title"] = title
            if author is not None:
                meta["author"] = author
            if language is not None:
                meta["language"] = language
            if zh_title is not None:
                meta["zh_title"] = zh_title
            self.save_glossary()
            return dict(meta)

    def set_chapter_order(self, hrefs: list[str]) -> None:
        with self._lock:
            self._chapter_order = list(hrefs)

    def bind_source(self, source: Path, strip_furigana: bool = True) -> None:
        """Bind checkpoints to the original file and extraction settings before unpacking."""
        digest = hashlib.sha256()
        with source.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        kind = source.suffix.lower()
        identity: dict[str, Any] = {"sha256": digest.hexdigest(), "type": kind}
        if kind == ".epub":
            identity["strip_furigana"] = bool(strip_furigana)
        marker = self.work_dir / "source.json"
        with FileLock(str(marker) + ".lock", timeout=30):
            if marker.is_file():
                if json.loads(marker.read_text(encoding="utf-8")) == identity:
                    return
                if self.glossary_path.exists() or (self.work_dir / "manifest.json").exists() or any(self.checkpoint_dir.glob("*.json")):
                    raise ValueError("原书内容或注音设置已改变，请为此版本选择新的工作目录。")
            self._verify_legacy_source(source, strip_furigana)
            _atomic_write_json(marker, identity)

    def _verify_legacy_source(self, source: Path, strip_furigana: bool) -> None:
        manifest = self.work_dir / "manifest.json"
        checkpoints = list(self.checkpoint_dir.glob("*.json"))
        if not manifest.is_file() and not checkpoints:
            return
        with tempfile.TemporaryDirectory() as folder:
            if source.suffix.lower() == ".txt":
                chapters = parse_txt_book(source)
            else:
                unpack_epub(source, folder)
                _, spine = get_spine_html_paths(folder)
                chapters = [parse_chapter(i, href, path, strip_furigana=strip_furigana)
                            for i, (href, path) in enumerate(spine, 1)]
        paragraphs = {ch.href: {p.pid: p.text for p in ch.paragraphs} for ch in chapters if ch.paragraphs}
        mismatch = "旧工作目录的段落与原书不匹配，请另选工作目录。"
        if manifest.is_file():
            old = json.loads(manifest.read_text(encoding="utf-8"))
            if [ch["href"] for ch in old["chapters"]] != list(paragraphs):
                raise ValueError(mismatch)
            for ch in old["chapters"]:
                payload = self.work_dir / ch["payload_file"]
                rows = json.loads(payload.read_text(encoding="utf-8"))
                if {p["pid"]: p["text"] for p in rows} != paragraphs[ch["href"]]:
                    raise ValueError(mismatch)
            return
        by_file = {self._chapter_file(href): rows for href, rows in paragraphs.items()}
        for path in checkpoints:
            rows = by_file.get(path, {})
            saved = json.loads(path.read_text(encoding="utf-8"))
            if any(pid not in rows or entry.get("jp") != rows[pid] for pid, entry in saved.items()):
                raise ValueError(mismatch)

    def update_style_profile(self, profile: dict[str, Any], *, overwrite: bool = True) -> dict[str, Any]:
        """Update or merge the whole-book narrative style profile (tone, POV, address rules, motifs)."""
        if not isinstance(profile, dict):
            return _normalize_style_profile(self.glossary.get("style_profile"))
        incoming = _normalize_style_profile(profile)
        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            cur = _normalize_style_profile(self.glossary.get("style_profile"))
            for key in ("genre_tone", "narrative_pov", "dialogue_rhythm"):
                if incoming[key] and (overwrite or not cur[key]):
                    cur[key] = incoming[key]
            for key in ("address_rules", "motifs_and_wordplay"):
                if incoming[key]:
                    cur[key] = incoming[key] if overwrite else list(dict.fromkeys([*cur[key], *incoming[key]]))
            self.glossary["style_profile"] = cur
            self.save_glossary()
            return dict(cur)

    def merge_extracted_glossary(self, extracted: dict[str, Any]) -> None:
        """Merge extracted characters/terms/style_profile without overwriting locked, user-edited, or official entries."""
        if not isinstance(extracted, dict):
            return
        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            if isinstance(extracted.get("style_profile"), dict):
                cur_prof = _normalize_style_profile(self.glossary.get("style_profile"))
                inc_prof = _normalize_style_profile(extracted["style_profile"])
                for key in ("genre_tone", "narrative_pov", "dialogue_rhythm"):
                    if not cur_prof[key] and inc_prof[key]:
                        cur_prof[key] = inc_prof[key]
                for key in ("address_rules", "motifs_and_wordplay"):
                    if inc_prof[key]:
                        cur_prof[key] = list(dict.fromkeys([*cur_prof[key], *inc_prof[key]]))[:12]
                self.glossary["style_profile"] = cur_prof
            existing_chars = self.glossary.setdefault("characters", {})
            for jp_name, raw_info in (extracted.get("characters") or {}).items():
                if not jp_name or not isinstance(raw_info, (dict, str)):
                    continue
                incoming = _normalize_character_entry(jp_name, raw_info)
                if jp_name not in existing_chars:
                    existing_chars[jp_name] = incoming
                    continue

                cur = existing_chars[jp_name]
                if cur.get("locked") or cur.get("source") == "user":
                    continue
                # Never replace official_web or non-trivial existing zh_name with AI guess
                if cur.get("source") != "official_web" and (not cur.get("zh_name") or cur.get("zh_name") == jp_name):
                    if incoming.get("zh_name") and incoming["zh_name"] != jp_name:
                        cur["zh_name"] = incoming["zh_name"]
                for field in ("gender", "first_person", "speech_style", "notes", "search_hint"):
                    if (not cur.get(field) or (field == "gender" and cur.get(field) == "未知")) and incoming.get(field):
                        cur[field] = incoming[field]
                if incoming.get("aliases"):
                    cur["aliases"] = list(dict.fromkeys([*cur.get("aliases", []), *incoming["aliases"]]))

            existing_terms = self.glossary.setdefault("terms", {})
            for jp_term, raw_info in (extracted.get("terms") or {}).items():
                if not jp_term or not raw_info:
                    continue
                incoming = _normalize_term_entry(jp_term, raw_info)
                if jp_term not in existing_terms:
                    existing_terms[jp_term] = incoming
                    continue

                cur = existing_terms[jp_term]
                if cur.get("locked") or cur.get("source") == "user":
                    continue
                if cur.get("source") != "official_web" and (not cur.get("zh_name") or cur.get("zh_name") == jp_term):
                    if incoming.get("zh_name") and incoming["zh_name"] != jp_term:
                        cur["zh_name"] = incoming["zh_name"]
                for field in ("notes", "search_hint"):
                    if not cur.get(field) and incoming.get(field):
                        cur[field] = incoming[field]
                if cur.get("category") in ("", "term") and incoming.get("category") not in ("", "term"):
                    cur["category"] = incoming["category"]

            self.save_glossary()

    def upsert_character(
        self,
        jp_name: str,
        data: dict[str, Any] | None = None,
        *,
        force: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Insert or update a character entry. Respects locked/user entries unless force or source=='user'."""
        if not jp_name:
            raise ValueError("jp_name must be non-empty")
        updates: dict[str, Any] = {}
        if isinstance(data, dict):
            updates.update(data)
        updates.update(kwargs)

        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            chars = self.glossary.setdefault("characters", {})
            cur = chars.get(jp_name)
            if cur is None:
                entry = _normalize_character_entry(jp_name, updates)
                chars[jp_name] = entry
                self.save_glossary()
                return dict(entry)

            is_user_action = updates.get("source") == "user" or set(updates) == {"locked"} or force
            if cur.get("locked") and not is_user_action:
                return dict(cur)

            for key in (
                "zh_name",
                "gender",
                "first_person",
                "speech_style",
                "notes",
                "source",
                "confidence",
                "evidence_url",
                "evidence_snippet",
                "search_hint",
            ):
                if key in updates and updates[key] is not None:
                    cur[key] = str(updates[key]).strip()
            if "aliases" in updates and updates["aliases"] is not None:
                cur["aliases"] = _normalize_str_list(updates["aliases"])
            if "locked" in updates:
                cur["locked"] = bool(updates["locked"])
            self.save_glossary()
            return dict(cur)

    def upsert_term(
        self,
        jp_term: str,
        data: dict[str, Any] | str | None = None,
        *,
        force: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Insert or update a term entry. Respects locked/user entries unless force or source=='user'."""
        if not jp_term:
            raise ValueError("jp_term must be non-empty")
        updates: dict[str, Any] = {}
        if isinstance(data, str):
            updates["zh_name"] = data
        elif isinstance(data, dict):
            updates.update(data)
        updates.update(kwargs)

        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            terms = self.glossary.setdefault("terms", {})
            cur = terms.get(jp_term)
            if cur is None:
                entry = _normalize_term_entry(jp_term, updates)
                terms[jp_term] = entry
                self.save_glossary()
                return dict(entry)

            is_user_action = updates.get("source") == "user" or set(updates) == {"locked"} or force
            if cur.get("locked") and not is_user_action:
                return dict(cur)

            for key in (
                "zh_name",
                "category",
                "notes",
                "source",
                "confidence",
                "evidence_url",
                "evidence_snippet",
                "search_hint",
            ):
                if key in updates and updates[key] is not None:
                    cur[key] = str(updates[key]).strip()
            if "locked" in updates:
                cur["locked"] = bool(updates["locked"])
            self.save_glossary()
            return dict(cur)

    def get_uncertain_entries(
        self,
        include_characters: bool = True,
        only_uncertain_terms: bool = True,
    ) -> list[dict[str, Any]]:
        """Return unlocked glossary entries needing official web lore verification."""
        with self._lock:
            results: list[dict[str, Any]] = []
            if include_characters:
                for jp_name, info in (self.glossary.get("characters") or {}).items():
                    if info.get("locked") or info.get("source") in ("official_web", "user"):
                        continue
                    results.append(
                        {
                            "kind": "character",
                            "jp_term": jp_name,
                            "zh_name": info.get("zh_name", jp_name),
                            "category": "character",
                            "confidence": info.get("confidence", "uncertain"),
                            "source": info.get("source", "ai"),
                            "search_hint": info.get("search_hint", ""),
                            "notes": info.get("notes", ""),
                        }
                    )

            for jp_term, info in (self.glossary.get("terms") or {}).items():
                if info.get("locked") or info.get("source") in ("official_web", "user"):
                    continue
                is_uncertain = (
                    info.get("confidence") == "uncertain"
                    or not info.get("zh_name")
                    or info.get("zh_name") == jp_term
                )
                if only_uncertain_terms and not is_uncertain:
                    continue
                results.append(
                    {
                        "kind": "term",
                        "jp_term": jp_term,
                        "zh_name": info.get("zh_name", jp_term),
                        "category": info.get("category", "term"),
                        "confidence": info.get("confidence", "high"),
                        "source": info.get("source", "ai"),
                        "search_hint": info.get("search_hint", ""),
                        "notes": info.get("notes", ""),
                    }
                )
            return results

    def record_chapter_summary(self, chapter_href: str, summary: str) -> None:
        if not chapter_href or not summary:
            return
        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            summaries = self.glossary.setdefault("chapter_summaries", [])
            for item in summaries:
                if item.get("href") == chapter_href:
                    item["summary"] = summary.strip()
                    self.save_glossary()
                    return
            summaries.append({"href": chapter_href, "summary": summary.strip()})
            self.save_glossary()

    def format_recent_summaries(
        self, limit: int = 3, up_to_href: str | None = None, relevant_text: str = "",
    ) -> str:
        with self._lock:
            summaries = list(self.glossary.get("chapter_summaries") or [])
            if not summaries or limit <= 0:
                return "（本书开篇，暂无前章摘要）"

            if up_to_href:
                if self._chapter_order and up_to_href in self._chapter_order:
                    cutoff_idx = self._chapter_order.index(up_to_href)
                    allowed = set(self._chapter_order[:cutoff_idx])
                    order_map = {h: i for i, h in enumerate(self._chapter_order)}
                    filtered = [s for s in summaries if s.get("href") in allowed]
                    filtered.sort(key=lambda s: order_map.get(s.get("href", ""), 999999))
                    summaries = filtered
                else:
                    matched_pos = next(
                        (i for i, s in enumerate(summaries) if s.get("href") == up_to_href),
                        None,
                    )
                    if matched_pos is not None:
                        summaries = summaries[:matched_pos]

            if not summaries:
                return "（本书开篇，暂无前章摘要）"
            recent = summaries[-limit:]
            if relevant_text and len(summaries) > limit:
                names = {
                    info["zh_name"] for section in ("terms", "characters")
                    for jp, info in self.glossary[section].items()
                    if _entry_matches_text(jp, info, relevant_text, is_character=(section == "characters"))
                    and len(info["zh_name"]) >= 2
                }
                matches = []
                for index, entry in enumerate(summaries[:-limit]):
                    score = sum(name in entry["summary"] for name in names)
                    if score:
                        matches.append((score, index))
                earlier = sorted(index for _, index in sorted(matches, reverse=True)[:2])
                recent = [summaries[i] for i in earlier] + recent
            return "\n".join(f"- [{s['href']}] {s['summary']}" for s in recent)

    def format_glossary_for_prompt(self, filter_text: str | None = None) -> str:
        with self._lock:
            lines: list[str] = []
            prof = _normalize_style_profile(self.glossary.get("style_profile"))
            prof_lines: list[str] = []
            if prof["genre_tone"]:
                prof_lines.append(f"- 作品基调：{prof['genre_tone']}")
            if prof["narrative_pov"]:
                prof_lines.append(f"- 叙事视角与口吻：{prof['narrative_pov']}")
            if prof["dialogue_rhythm"]:
                prof_lines.append(f"- 对白与吐槽节奏：{prof['dialogue_rhythm']}")
            if prof["address_rules"]:
                prof_lines.append("- 人物互称规则：" + "；".join(prof["address_rules"][:8]))
            if prof["motifs_and_wordplay"]:
                prof_lines.append("- 反复意象与双关备忘：" + "；".join(prof["motifs_and_wordplay"][:8]))
            if prof_lines:
                lines.append("【全书文体与叙事定调】")
                lines.extend(prof_lines)

            chars = self.glossary.get("characters") or {}
            filtered_chars: list[tuple[str, dict[str, Any]]] = []
            for jp_name, info in chars.items():
                if filter_text is not None and not _entry_matches_text(jp_name, info, filter_text, is_character=True):
                    continue
                filtered_chars.append((jp_name, info))

            if filtered_chars:
                if lines:
                    lines.append("")
                lines.append("【角色设定、语气与称呼表】")
                for jp_name, info in filtered_chars:
                    parts = [f"{jp_name} -> {info.get('zh_name', jp_name)}"]
                    if info.get("source") == "official_web" or info.get("locked"):
                        tag = "官方/锁定" if info.get("source") == "official_web" and info.get("locked") else (
                            "官方译名" if info.get("source") == "official_web" else "已锁定"
                        )
                        parts.append(f"[{tag}]")
                    if info.get("aliases"):
                        parts.append(f"常见简称:{'/'.join(info['aliases'][:4])}")
                    if info.get("gender") and info.get("gender") != "未知":
                        parts.append(f"性别:{info['gender']}")
                    if info.get("first_person"):
                        parts.append(f"自称:{info['first_person']}")
                    if info.get("speech_style"):
                        parts.append(f"口吻:{info['speech_style']}")
                    if info.get("notes"):
                        parts.append(f"关系/称呼:{info['notes']}")
                    lines.append("- " + " | ".join(parts))

            terms = self.glossary.get("terms") or {}
            filtered_terms: list[tuple[str, dict[str, Any]]] = []
            for jp_term, info in terms.items():
                if filter_text is not None and not _entry_matches_text(jp_term, info, filter_text, is_character=False):
                    continue
                filtered_terms.append((jp_term, info))

            if filtered_terms:
                if lines:
                    lines.append("")
                lines.append("【专有名词与术语表】")
                for jp_term, info in filtered_terms:
                    zh = info.get("zh_name", jp_term)
                    cat = info.get("category", "term")
                    extra: list[str] = []
                    if cat and cat != "term":
                        extra.append(cat)
                    if info.get("source") == "official_web":
                        extra.append("官方译名")
                    elif info.get("locked"):
                        extra.append("已锁定")
                    if info.get("notes"):
                        extra.append(info["notes"])
                    suffix = f" ({', '.join(extra)})" if extra else ""
                    lines.append(f"- {jp_term} -> {zh}{suffix}")

            return "\n".join(lines) if lines else "（当前暂无匹配的角色或术语表）"

    def _chapter_file(self, chapter_id: str) -> Path:
        safe_name = chapter_id.replace("/", "__").replace("\\", "__")
        return self.checkpoint_dir / f"{safe_name}.json"

    def load_chapter_cache(self, chapter_id: str) -> dict[str, dict[str, Any]]:
        with self._lock:
            path = self._chapter_file(chapter_id)
            if path.is_file():
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    # v1.0.1 filled missing model values with the Japanese source at all three stages.
                    for entry in data.values():
                        jp = entry.get("jp")
                        if (not entry.get("source") and jp and entry.get("draft") == entry.get("polished") == jp
                                and re.search("[ぁ-ゖァ-ヺ]", jp) and entry.get("final") in (jp, clean_punctuation(jp))):
                            for stage in ("draft", "polished", "final"):
                                entry.pop(stage, None)
                    return data
            return {}

    def save_chapter_cache(self, chapter_id: str, cache: dict[str, dict[str, Any]]) -> None:
        path = self._chapter_file(chapter_id)
        with self._lock, FileLock(str(path) + ".lock", timeout=30):
            _atomic_write_json(path, cache)

    def update_chapter_cache(
        self, chapter_id: str, entries: dict[str, dict[str, Any]], *, only_unfinished: bool = False,
    ) -> dict[str, dict[str, Any]]:
        """Commit changed fields against the latest checkpoint, including across CLI processes."""
        path = self._chapter_file(chapter_id)
        with self._lock, FileLock(str(path) + ".lock", timeout=30):
            cache = self.load_chapter_cache(chapter_id)
            revised = False
            for pid, update in entries.items():
                current = cache.setdefault(pid, {})
                if only_unfinished and current.get("final"):
                    continue
                if "final" in update and current.get("final") and current["final"] != update["final"]:
                    revised = True
                current.update(update)
            _atomic_write_json(path, cache)
            if revised:
                with self._glossary_lock:
                    self.glossary = self._load_glossary()
                    summaries = self.glossary["chapter_summaries"]
                    if any(s["href"] == chapter_id for s in summaries):
                        self.glossary["chapter_summaries"] = [s for s in summaries if s["href"] != chapter_id]
                        self.save_glossary()
            return cache

    def remove_glossary_entry(self, section: str, jp: str) -> None:
        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            self.glossary[section].pop(jp, None)
            self.save_glossary()

    def _load_lore_cache(self) -> dict[str, Any]:
        if self.lore_cache_path.is_file():
            try:
                data = json.loads(self.lore_cache_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    return data
            except (json.JSONDecodeError, OSError):
                pass
        return {}

    def get_lore_cache(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            val = self._lore_cache.get(key)
            return dict(val) if isinstance(val, dict) else None

    def set_lore_cache(self, key: str, data: dict[str, Any]) -> None:
        with self._lock, FileLock(str(self.lore_cache_path) + ".lock", timeout=30):
            self._lore_cache = self._load_lore_cache()
            self._lore_cache[key] = dict(data)
            _atomic_write_json(self.lore_cache_path, self._lore_cache)
