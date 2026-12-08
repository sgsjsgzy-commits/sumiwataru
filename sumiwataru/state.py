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

from .epub_io import get_spine_html_paths, is_non_story_chapter, parse_chapter, parse_txt_book, unpack_epub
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


def _normalize_relationship_stages(raw: Any) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw:
        if isinstance(item, str):
            note = item.strip()
            href = ""
        elif isinstance(item, dict):
            href = str(item.get("from_href") or item.get("chapter_href") or item.get("href") or "").strip()
            note = str(item.get("note") or item.get("relation") or item.get("stage") or "").strip()
        else:
            continue
        if not note:
            continue
        key = (href, note)
        if key in seen:
            continue
        seen.add(key)
        out.append({"from_href": href, "note": note})
        if len(out) >= 12:
            break
    return out


def _normalize_narrative_skeleton(raw: Any) -> dict[str, Any]:
    info = raw if isinstance(raw, dict) else {}
    chapters: dict[str, dict[str, str]] = {}
    raw_chapters = info.get("chapters")
    if isinstance(raw_chapters, dict):
        items = list(raw_chapters.items())
    elif isinstance(raw_chapters, list):
        items = [
            (str(row.get("href") or "").strip(), row)
            for row in raw_chapters
            if isinstance(row, dict) and str(row.get("href") or "").strip()
        ]
    else:
        items = []

    for href, val in items:
        if not href or not isinstance(val, dict):
            continue
        entry = {
            "pov": str(val.get("pov") or "").strip(),
            "pov_shifts": str(val.get("pov_shifts") or "").strip(),
            "outline": str(val.get("outline") or "").strip(),
            "opening_hook": str(val.get("opening_hook") or "").strip(),
            "ending_hook": str(val.get("ending_hook") or "").strip(),
        }
        if any(entry.values()):
            chapters[str(href).strip()] = entry

    foreshadowing: list[dict[str, str]] = []
    seen_items: set[str] = set()
    for row in info.get("foreshadowing_items") or []:
        if isinstance(row, str):
            item_name, status, first_href, note = row.strip(), "", "", ""
        elif isinstance(row, dict):
            item_name = str(row.get("item") or row.get("name") or "").strip()
            status = str(row.get("status") or row.get("holder_or_status") or "").strip()
            first_href = str(row.get("first_href") or row.get("href") or "").strip()
            note = str(row.get("note") or "").strip()
        else:
            continue
        if not item_name or item_name in seen_items:
            continue
        seen_items.add(item_name)
        foreshadowing.append({"item": item_name, "status": status, "first_href": first_href, "note": note})
        if len(foreshadowing) >= 24:
            break

    quotes: list[dict[str, str]] = []
    seen_quotes: set[tuple[str, str]] = set()
    for row in info.get("recurring_quotes") or []:
        if not isinstance(row, dict):
            continue
        jp = str(row.get("jp") or row.get("source") or "").strip()
        zh = str(row.get("zh") or row.get("translation") or "").strip()
        speaker = str(row.get("speaker") or "").strip()
        first_href = str(row.get("first_href") or row.get("href") or "").strip()
        note = str(row.get("note") or "").strip()
        if not zh and not jp:
            continue
        key = (jp, zh)
        if key in seen_quotes:
            continue
        seen_quotes.add(key)
        quotes.append({"jp": jp, "zh": zh, "speaker": speaker, "first_href": first_href, "note": note})
        if len(quotes) >= 24:
            break

    shifts: list[dict[str, str]] = []
    seen_shifts: set[tuple[str, str]] = set()
    for row in info.get("address_shifts") or []:
        if isinstance(row, str):
            href, change = "", row.strip()
        elif isinstance(row, dict):
            href = str(row.get("href") or row.get("from_href") or "").strip()
            change = str(row.get("change") or row.get("rule") or row.get("note") or "").strip()
        else:
            continue
        if not change or (href, change) in seen_shifts:
            continue
        seen_shifts.add((href, change))
        shifts.append({"href": href, "change": change})
        if len(shifts) >= 24:
            break

    return {
        "chapters": chapters,
        "foreshadowing_items": foreshadowing,
        "recurring_quotes": quotes,
        "address_shifts": shifts,
    }


def _merge_rich_text(existing: str, incoming: str, *, max_len: int = 160) -> str:
    cur = (existing or "").strip()
    inc = (incoming or "").strip()
    if not inc:
        return cur
    if not cur:
        return inc
    if inc in cur:
        return cur
    if cur in inc and len(inc) <= max_len:
        return inc
    cur_parts = [p.strip() for p in re.split(r"[；;。]+", cur) if p.strip()]
    inc_parts = [p.strip() for p in re.split(r"[；;。]+", inc) if p.strip()]
    merged = list(cur_parts)
    for part in inc_parts:
        if any(part in c or c in part for c in merged):
            continue
        candidate = "；".join([*merged, part])
        if len(candidate) <= max_len:
            merged.append(part)
    return "；".join(merged) if merged else cur


def _href_visible_at(entry_href: str, current_href: str | None, chapter_order: list[str]) -> bool:
    """Anti-spoiler guard: return True only when entry_href is at or before current_href in chapter order."""
    if not entry_href or not current_href or entry_href == current_href:
        return True
    if chapter_order and current_href in chapter_order:
        cur_idx = chapter_order.index(current_href)
        if entry_href in chapter_order:
            return chapter_order.index(entry_href) <= cur_idx
        norm_entry = entry_href.replace("\\", "/").strip()
        base_entry = norm_entry.rsplit("/", 1)[-1]
        matched_indices = [
            idx
            for idx, h in enumerate(chapter_order)
            if h.replace("\\", "/").strip() == norm_entry
            or h.replace("\\", "/").rsplit("/", 1)[-1] == base_entry
        ]
        if len(matched_indices) == 1:
            return matched_indices[0] <= cur_idx
        return False
    return True


def _zh_recall_tokens(jp_key: str, info: dict[str, Any], *, is_character: bool = False) -> set[str]:
    """Return Chinese/alias tokens used to recall earlier chapter summaries even when summaries use short names."""
    tokens: set[str] = set()
    zh = str(info.get("zh_name") or "").strip()
    if len(zh) >= 2:
        tokens.add(zh)
        compact_zh = re.sub(r"[\s　]+", "", zh)
        if len(compact_zh) >= 2:
            tokens.add(compact_zh)
        for part in _NAME_SPLIT_RE.split(zh):
            if len(part) >= 2:
                tokens.add(part)
        if is_character and _PURE_KANJI_RE.match(compact_zh):
            if len(compact_zh) == 4:
                tokens.add(compact_zh[:2])
                tokens.add(compact_zh[2:])
            elif len(compact_zh) == 3:
                tokens.add(compact_zh[:2])
                tokens.add(compact_zh[1:])
    for alias in _normalize_str_list(info.get("aliases")):
        if len(alias) >= 2:
            tokens.add(alias)
    if is_character and len(jp_key) >= 2 and _PURE_KANJI_RE.match(re.sub(r"[\s　]+", "", jp_key)):
        compact_jp = re.sub(r"[\s　]+", "", jp_key)
        if len(compact_jp) == 4:
            tokens.add(compact_jp[:2])
            tokens.add(compact_jp[2:])
    return tokens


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
            "relationship_stages": [],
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
        "relationship_stages": _normalize_relationship_stages(info.get("relationship_stages")),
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
            "narrative_skeleton": _normalize_narrative_skeleton({}),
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

            summaries: list[dict[str, Any]] = []
            for item in raw.get("chapter_summaries") or []:
                if isinstance(item, dict) and item.get("href"):
                    entry: dict[str, Any] = {
                        "href": str(item["href"]),
                        "summary": str(item.get("summary") or ""),
                    }
                    if item.get("stale"):
                        entry["stale"] = True
                    if item.get("non_story"):
                        entry["non_story"] = True
                    summaries.append(entry)

            raw_profile = raw.get("style_profile")
            style_profile = _normalize_style_profile(raw_profile)
            if raw_profile is not None and raw_profile != style_profile:
                migrated = True

            raw_skeleton = raw.get("narrative_skeleton")
            narrative_skeleton = _normalize_narrative_skeleton(raw_skeleton)
            if raw_skeleton is not None and raw_skeleton != narrative_skeleton:
                migrated = True

            data = {
                "schema_version": 2,
                "book_meta": book_meta,
                "style_profile": style_profile,
                "narrative_skeleton": narrative_skeleton,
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

    def has_style_profile(self) -> bool:
        with self._lock:
            prof = _normalize_style_profile(self.glossary.get("style_profile"))
            return any(
                bool(prof.get(k))
                for k in ("genre_tone", "narrative_pov", "dialogue_rhythm", "address_rules", "motifs_and_wordplay")
            )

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

    def _merge_skeleton_inplace(self, incoming_raw: dict[str, Any], *, overwrite: bool = False) -> dict[str, Any]:
        cur = _normalize_narrative_skeleton(self.glossary.get("narrative_skeleton"))
        inc = _normalize_narrative_skeleton(incoming_raw)
        for href, ch_info in inc["chapters"].items():
            target = cur["chapters"].setdefault(
                href,
                {"pov": "", "pov_shifts": "", "outline": "", "opening_hook": "", "ending_hook": ""},
            )
            for field, val in ch_info.items():
                if val and (overwrite or not target.get(field)):
                    target[field] = val
        if inc["foreshadowing_items"]:
            by_item = {row["item"]: row for row in cur["foreshadowing_items"]}
            for row in inc["foreshadowing_items"]:
                if row["item"] not in by_item:
                    cur["foreshadowing_items"].append(row)
                    by_item[row["item"]] = row
                elif overwrite:
                    for field in ("status", "first_href", "note"):
                        if row[field]:
                            by_item[row["item"]][field] = row[field]
            cur["foreshadowing_items"] = cur["foreshadowing_items"][:24]
        if inc["recurring_quotes"]:
            seen_q = {(r["jp"], r["zh"]) for r in cur["recurring_quotes"]}
            for row in inc["recurring_quotes"]:
                key = (row["jp"], row["zh"])
                if key not in seen_q:
                    cur["recurring_quotes"].append(row)
                    seen_q.add(key)
            cur["recurring_quotes"] = cur["recurring_quotes"][:24]
        if inc["address_shifts"]:
            seen_s = {(r["href"], r["change"]) for r in cur["address_shifts"]}
            for row in inc["address_shifts"]:
                key = (row["href"], row["change"])
                if key not in seen_s:
                    cur["address_shifts"].append(row)
                    seen_s.add(key)
            cur["address_shifts"] = cur["address_shifts"][:24]
        self.glossary["narrative_skeleton"] = cur
        return cur

    def update_narrative_skeleton(self, skeleton: dict[str, Any], *, overwrite: bool = False) -> dict[str, Any]:
        """Update or merge the whole-book narrative skeleton (chapter POVs, outlines, foreshadowing, recurring quotes)."""
        if not isinstance(skeleton, dict):
            return _normalize_narrative_skeleton(self.glossary.get("narrative_skeleton"))
        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            merged = self._merge_skeleton_inplace(skeleton, overwrite=overwrite)
            self.save_glossary()
            return dict(merged)

    def record_chapter_dynamics(
        self,
        chapter_href: str,
        *,
        address_shifts: list[str] | None = None,
        recurring_quotes: list[dict[str, str]] | None = None,
        new_characters: dict[str, Any] | None = None,
        new_terms: dict[str, Any] | None = None,
    ) -> None:
        """Persist incremental post-chapter updates (address shifts, key quote locks, newly introduced entries)."""
        if not (address_shifts or recurring_quotes or new_characters or new_terms):
            return
        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            skeleton_patch: dict[str, Any] = {}
            if address_shifts:
                clean_shifts = [str(s).strip() for s in address_shifts if str(s).strip()]
                if clean_shifts:
                    skeleton_patch["address_shifts"] = [{"href": chapter_href, "change": s} for s in clean_shifts]
                    prof = _normalize_style_profile(self.glossary.get("style_profile"))
                    prof["address_rules"] = list(dict.fromkeys([*prof["address_rules"], *clean_shifts]))[:16]
                    self.glossary["style_profile"] = prof
            if recurring_quotes:
                tagged_quotes: list[dict[str, str]] = []
                for q in recurring_quotes:
                    if not isinstance(q, dict):
                        continue
                    item = dict(q)
                    if not item.get("first_href"):
                        item["first_href"] = chapter_href
                    tagged_quotes.append(item)
                if tagged_quotes:
                    skeleton_patch["recurring_quotes"] = tagged_quotes
            if skeleton_patch:
                self._merge_skeleton_inplace(skeleton_patch, overwrite=False)
                self.save_glossary()
        if new_characters or new_terms:
            self.merge_extracted_glossary(
                {"characters": new_characters or {}, "terms": new_terms or {}},
                chapter_href=chapter_href,
            )

    def merge_extracted_glossary(self, extracted: dict[str, Any], *, chapter_href: str | None = None) -> None:
        """Merge extracted characters/terms/style_profile/skeleton without overwriting locked, user-edited, or official entries."""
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
            if isinstance(extracted.get("narrative_skeleton"), dict):
                self._merge_skeleton_inplace(extracted["narrative_skeleton"], overwrite=False)
            existing_chars = self.glossary.setdefault("characters", {})
            for jp_name, raw_info in (extracted.get("characters") or {}).items():
                if not jp_name or not isinstance(raw_info, (dict, str)):
                    continue
                incoming = _normalize_character_entry(jp_name, raw_info)
                if chapter_href and incoming.get("relationship_stages"):
                    for st in incoming["relationship_stages"]:
                        if not st.get("from_href"):
                            st["from_href"] = chapter_href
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
                for field in ("gender", "first_person", "search_hint"):
                    if (not cur.get(field) or (field == "gender" and cur.get(field) == "未知")) and incoming.get(field):
                        cur[field] = incoming[field]
                if incoming.get("speech_style"):
                    cur["speech_style"] = _merge_rich_text(cur.get("speech_style", ""), incoming["speech_style"])
                if incoming.get("notes"):
                    cur_notes = cur.get("notes", "")
                    if not cur_notes:
                        cur["notes"] = incoming["notes"]
                    elif incoming["notes"] not in cur_notes:
                        if chapter_href:
                            stages = list(cur.get("relationship_stages") or [])
                            stages.append({"from_href": chapter_href, "note": incoming["notes"]})
                            cur["relationship_stages"] = _normalize_relationship_stages(stages)
                        else:
                            cur["notes"] = _merge_rich_text(cur_notes, incoming["notes"])
                if incoming.get("relationship_stages"):
                    cur["relationship_stages"] = _normalize_relationship_stages(
                        [*(cur.get("relationship_stages") or []), *incoming["relationship_stages"]]
                    )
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
                if incoming.get("notes"):
                    cur["notes"] = _merge_rich_text(cur.get("notes", ""), incoming["notes"])
                if not cur.get("search_hint") and incoming.get("search_hint"):
                    cur["search_hint"] = incoming["search_hint"]
                if cur.get("category") in ("", "term") and incoming.get("category") not in ("", "term"):
                    cur["category"] = incoming["category"]

            self.save_glossary()

    def consolidate_glossary(
        self,
        consolidation: dict[str, Any] | None = None,
        *,
        overwrite_style_profile: bool = True,
    ) -> dict[str, Any]:
        """Run Phase 1.5 whole-book consolidation (LLM payload + deterministic dedup) while protecting locked/official entries."""
        report: dict[str, Any] = {
            "merged_characters": [],
            "merged_terms": [],
            "resolved_terms": [],
            "style_profile_updated": False,
            "skeleton_chapters": 0,
        }

        def _is_protected(entry: dict[str, Any]) -> bool:
            return bool(entry.get("locked")) or entry.get("source") in ("user", "official_web")

        def _merge_char_pair(canon_key: str, dup_key: str, chars: dict[str, dict[str, Any]]) -> bool:
            if dup_key == canon_key or dup_key not in chars or canon_key not in chars:
                return False
            canon = chars[canon_key]
            dup = chars[dup_key]
            canon_prot = _is_protected(canon)
            dup_prot = _is_protected(dup)
            if canon_prot and dup_prot:
                c_zh = canon.get("zh_name", "")
                d_zh = dup.get("zh_name", "")
                if c_zh and d_zh and c_zh != d_zh and d_zh not in c_zh and c_zh not in d_zh:
                    return False
            if dup_prot and not canon_prot:
                for k in ("zh_name", "source", "confidence", "evidence_url", "evidence_snippet", "locked"):
                    if dup.get(k):
                        canon[k] = dup[k]
            for field in ("gender", "first_person", "search_hint"):
                if (not canon.get(field) or (field == "gender" and canon.get(field) == "未知")) and dup.get(field):
                    canon[field] = dup[field]
            if dup.get("speech_style"):
                canon["speech_style"] = _merge_rich_text(canon.get("speech_style", ""), dup["speech_style"])
            if dup.get("notes"):
                canon["notes"] = _merge_rich_text(canon.get("notes", ""), dup["notes"])
            canon["relationship_stages"] = _normalize_relationship_stages(
                [*(canon.get("relationship_stages") or []), *(dup.get("relationship_stages") or [])]
            )
            aliases = [*(canon.get("aliases") or []), dup_key, *(dup.get("aliases") or [])]
            canon["aliases"] = [a for a in dict.fromkeys(aliases) if a and a != canon_key]
            del chars[dup_key]
            report["merged_characters"].append({"canonical": canon_key, "merged": dup_key})
            return True

        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            chars = self.glossary.setdefault("characters", {})
            terms = self.glossary.setdefault("terms", {})

            if isinstance(consolidation, dict):
                raw_prof = consolidation.get("style_profile")
                if isinstance(raw_prof, dict) and any(_normalize_style_profile(raw_prof).values()):
                    cur = _normalize_style_profile(self.glossary.get("style_profile"))
                    inc = _normalize_style_profile(raw_prof)
                    for key in ("genre_tone", "narrative_pov", "dialogue_rhythm"):
                        if inc[key] and (overwrite_style_profile or not cur[key]):
                            cur[key] = inc[key]
                    for key in ("address_rules", "motifs_and_wordplay"):
                        if inc[key]:
                            cur[key] = (
                                inc[key]
                                if overwrite_style_profile
                                else list(dict.fromkeys([*cur[key], *inc[key]]))[:16]
                            )
                    self.glossary["style_profile"] = cur
                    report["style_profile_updated"] = True

                for item in consolidation.get("character_merges") or []:
                    if not isinstance(item, dict):
                        continue
                    canon_key = str(item.get("canonical") or "").strip()
                    if not canon_key:
                        continue
                    if canon_key not in chars:
                        chars[canon_key] = _normalize_character_entry(canon_key, item)
                    canon = chars[canon_key]
                    for dup_raw in _normalize_str_list(item.get("merge_from")):
                        _merge_char_pair(canon_key, dup_raw, chars)
                    if not _is_protected(canon):
                        if item.get("zh_name") and str(item["zh_name"]).strip():
                            canon["zh_name"] = str(item["zh_name"]).strip()
                        if item.get("speech_style") and str(item["speech_style"]).strip():
                            canon["speech_style"] = str(item["speech_style"]).strip()
                        if item.get("notes") and str(item["notes"]).strip():
                            canon["notes"] = str(item["notes"]).strip()
                    for field in ("gender", "first_person", "search_hint"):
                        val = str(item.get(field) or "").strip()
                        if val and (not canon.get(field) or (field == "gender" and canon.get(field) == "未知")):
                            canon[field] = val
                    if item.get("aliases"):
                        aliases = [*(canon.get("aliases") or []), *_normalize_str_list(item.get("aliases"))]
                        canon["aliases"] = [a for a in dict.fromkeys(aliases) if a and a != canon_key]
                    if item.get("relationship_stages"):
                        canon["relationship_stages"] = _normalize_relationship_stages(
                            [*(canon.get("relationship_stages") or []), *_normalize_relationship_stages(item.get("relationship_stages"))]
                        )

                for item in consolidation.get("term_merges") or []:
                    if not isinstance(item, dict):
                        continue
                    canon_key = str(item.get("canonical") or "").strip()
                    if not canon_key:
                        continue
                    if canon_key not in terms:
                        terms[canon_key] = _normalize_term_entry(canon_key, item)
                    canon = terms[canon_key]
                    for dup_key in _normalize_str_list(item.get("merge_from")):
                        if dup_key == canon_key or dup_key not in terms:
                            continue
                        dup = terms[dup_key]
                        if _is_protected(dup) and not _is_protected(canon):
                            for k in ("zh_name", "source", "confidence", "evidence_url", "evidence_snippet", "locked"):
                                if dup.get(k):
                                    canon[k] = dup[k]
                        elif _is_protected(dup) and _is_protected(canon) and dup.get("zh_name") != canon.get("zh_name"):
                            continue
                        if dup.get("notes"):
                            canon["notes"] = _merge_rich_text(canon.get("notes", ""), dup["notes"])
                        del terms[dup_key]
                        report["merged_terms"].append({"canonical": canon_key, "merged": dup_key})
                    if not _is_protected(canon) and item.get("zh_name") and str(item["zh_name"]).strip():
                        canon["zh_name"] = str(item["zh_name"]).strip()

                raw_res = consolidation.get("term_resolutions")
                if isinstance(raw_res, dict):
                    for jp_term, raw_val in raw_res.items():
                        jp = str(jp_term).strip()
                        if not jp or not raw_val:
                            continue
                        incoming = _normalize_term_entry(jp, raw_val)
                        if jp not in terms:
                            terms[jp] = incoming
                            report["resolved_terms"].append(jp)
                            continue
                        cur = terms[jp]
                        if _is_protected(cur):
                            continue
                        if incoming.get("zh_name") and incoming["zh_name"] != jp:
                            cur["zh_name"] = incoming["zh_name"]
                            report["resolved_terms"].append(jp)
                        if incoming.get("notes"):
                            cur["notes"] = _merge_rich_text(cur.get("notes", ""), incoming["notes"])
                        if cur.get("category") in ("", "term") and incoming.get("category") not in ("", "term"):
                            cur["category"] = incoming["category"]

                raw_skel = consolidation.get("narrative_skeleton")
                if isinstance(raw_skel, dict):
                    merged_skel = self._merge_skeleton_inplace(raw_skel, overwrite=True)
                    report["skeleton_chapters"] = len(merged_skel.get("chapters") or {})

            # Deterministic deduplication pass: merge unambiguous short/whitespace variants into canonical full names.
            def _char_priority(k: str) -> tuple[int, int, int]:
                ent = chars[k]
                return (
                    1 if _is_protected(ent) else 0,
                    len(re.sub(r"[\s　]+", "", k)),
                    len(ent.get("speech_style", "")) + len(ent.get("notes", "")),
                )

            ordered_keys = sorted(chars.keys(), key=_char_priority, reverse=True)
            for dup_key in list(reversed(ordered_keys)):
                if dup_key not in chars:
                    continue
                dup_compact = re.sub(r"[\s　]+", "", dup_key)
                dup_zh = str(chars[dup_key].get("zh_name") or "").strip()
                candidates: list[str] = []
                for canon_key in ordered_keys:
                    if canon_key == dup_key or canon_key not in chars:
                        continue
                    canon_compact = re.sub(r"[\s　]+", "", canon_key)
                    if len(canon_compact) < len(dup_compact):
                        continue
                    if len(canon_compact) == len(dup_compact) and canon_compact != dup_compact:
                        continue
                    variants = _name_variants_for_match(canon_key, chars[canon_key], is_character=True)
                    if dup_key not in variants and dup_compact not in variants:
                        continue
                    canon_zh = str(chars[canon_key].get("zh_name") or "").strip()
                    zh_compat = (
                        not dup_zh
                        or dup_zh == dup_key
                        or not canon_zh
                        or dup_zh in canon_zh
                        or canon_zh in dup_zh
                        or dup_key in (chars[canon_key].get("aliases") or [])
                    )
                    if zh_compat:
                        candidates.append(canon_key)
                # Merge only when there is a single unambiguous canonical character (protects shared family surnames).
                if len(candidates) == 1:
                    _merge_char_pair(candidates[0], dup_key, chars)

            # Deterministic whitespace deduplication for terms.
            by_compact_term: dict[str, list[str]] = {}
            for k in list(terms.keys()):
                by_compact_term.setdefault(re.sub(r"[\s　]+", "", k), []).append(k)
            for compact_k, keys in by_compact_term.items():
                if not compact_k or len(keys) <= 1:
                    continue
                keys.sort(key=lambda x: (1 if _is_protected(terms[x]) else 0, 1 if x == compact_k else 0), reverse=True)
                canon_k = keys[0]
                for dup_k in keys[1:]:
                    if _is_protected(terms[dup_k]) and _is_protected(terms[canon_k]) and terms[dup_k].get("zh_name") != terms[canon_k].get("zh_name"):
                        continue
                    if terms[dup_k].get("notes"):
                        terms[canon_k]["notes"] = _merge_rich_text(terms[canon_k].get("notes", ""), terms[dup_k]["notes"])
                    del terms[dup_k]
                    report["merged_terms"].append({"canonical": canon_k, "merged": dup_k})

            self.save_glossary()
            return report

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
            if "relationship_stages" in updates and updates["relationship_stages"] is not None:
                cur["relationship_stages"] = _normalize_relationship_stages(updates["relationship_stages"])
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

    def record_chapter_summary(self, chapter_href: str, summary: str, *, non_story: bool = False) -> None:
        if not chapter_href or not summary:
            return
        with self._lock, self._glossary_lock:
            self.glossary = self._load_glossary()
            summaries = self.glossary.setdefault("chapter_summaries", [])
            for item in summaries:
                if item.get("href") == chapter_href:
                    item["summary"] = summary.strip()
                    item.pop("stale", None)
                    if non_story:
                        item["non_story"] = True
                    else:
                        item.pop("non_story", None)
                    self.save_glossary()
                    return
            entry: dict[str, Any] = {"href": chapter_href, "summary": summary.strip()}
            if non_story:
                entry["non_story"] = True
            summaries.append(entry)
            self.save_glossary()

    def is_chapter_summary_stale(self, chapter_href: str) -> bool:
        with self._lock:
            for item in self.glossary.get("chapter_summaries") or []:
                if item.get("href") == chapter_href:
                    return bool(item.get("stale"))
            return False

    def format_recent_summaries(
        self,
        limit: int = 3,
        up_to_href: str | None = None,
        relevant_text: str = "",
        *,
        include_skeleton_fallback: bool = False,
    ) -> str:
        with self._lock:
            raw_summaries = list(self.glossary.get("chapter_summaries") or [])
            if limit <= 0:
                return "（本书开篇，暂无前章摘要）"

            summaries = [
                s
                for s in raw_summaries
                if s.get("summary")
                and not s.get("non_story")
                and not is_non_story_chapter(str(s.get("href") or ""))
            ]

            if up_to_href:
                if self._chapter_order and up_to_href in self._chapter_order:
                    cutoff_idx = self._chapter_order.index(up_to_href)
                    allowed_list = self._chapter_order[:cutoff_idx]
                    allowed = set(allowed_list)
                    order_map = {h: i for i, h in enumerate(self._chapter_order)}
                    filtered = [s for s in summaries if s.get("href") in allowed]
                    if include_skeleton_fallback:
                        have_hrefs = {s["href"] for s in filtered}
                        skel_chapters = _normalize_narrative_skeleton(
                            self.glossary.get("narrative_skeleton")
                        ).get("chapters") or {}
                        for prev_href in allowed_list:
                            if prev_href in have_hrefs or is_non_story_chapter(prev_href):
                                continue
                            outline = str((skel_chapters.get(prev_href) or {}).get("outline") or "").strip()
                            if outline:
                                filtered.append({"href": prev_href, "summary": f"（前章原文大纲参考）{outline}"})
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
                matched_entity_tokens: list[set[str]] = []
                compact_rel = re.sub(r"[\s　]+", "", relevant_text)
                for section in ("terms", "characters"):
                    is_char = section == "characters"
                    for jp, info in (self.glossary.get(section) or {}).items():
                        tokens = _zh_recall_tokens(jp, info, is_character=is_char)
                        if not tokens:
                            continue
                        if _entry_matches_text(jp, info, relevant_text, is_character=is_char) or any(
                            tok in relevant_text or tok in compact_rel for tok in tokens
                        ):
                            matched_entity_tokens.append(tokens)
                matches = []
                for index, entry in enumerate(summaries[:-limit]):
                    sum_text = entry["summary"]
                    score = sum(1 for tok_set in matched_entity_tokens if any(tok in sum_text for tok in tok_set))
                    if score:
                        matches.append((score, index))
                earlier = sorted(index for _, index in sorted(matches, reverse=True)[:2])
                recent = [summaries[i] for i in earlier] + recent
            return "\n".join(f"- [{s['href']}] {s['summary']}" for s in recent)

    def format_narrative_context_for_prompt(
        self,
        chapter_href: str | None = None,
        *,
        filter_text: str = "",
    ) -> str:
        """Render anti-spoiler chapter POV hints, foreshadowing ledger, and recurring key quotes."""
        with self._lock:
            skel = _normalize_narrative_skeleton(self.glossary.get("narrative_skeleton"))
            order = list(self._chapter_order)
            lines: list[str] = []

            if chapter_href and chapter_href in skel["chapters"]:
                ch = skel["chapters"][chapter_href]
                if ch.get("pov"):
                    lines.append(f"- 本章主视角：{ch['pov']}")
                if ch.get("pov_shifts"):
                    lines.append(f"- 视角切换提示：{ch['pov_shifts']}")
                if ch.get("opening_hook"):
                    lines.append(f"- 本章衔接提示：{ch['opening_hook']}")

            visible_shifts = [
                row["change"]
                for row in skel["address_shifts"]
                if _href_visible_at(row.get("href", ""), chapter_href, order)
            ]
            if visible_shifts:
                lines.append("- 已确立称呼演变：" + "；".join(dict.fromkeys(visible_shifts[-6:])))

            visible_items = [
                row
                for row in skel["foreshadowing_items"]
                if _href_visible_at(row.get("first_href", ""), chapter_href, order)
                or (filter_text and row["item"] in filter_text)
            ]
            if visible_items:
                item_bits = []
                for row in visible_items[:6]:
                    desc = row["item"]
                    if row.get("status"):
                        desc += f"（{row['status']}）"
                    if row.get("note"):
                        desc += f"：{row['note']}"
                    item_bits.append(desc)
                lines.append("- 核心伏笔物件：" + "；".join(item_bits))

            visible_quotes = [
                row
                for row in skel["recurring_quotes"]
                if _href_visible_at(row.get("first_href", ""), chapter_href, order)
                or (filter_text and row.get("jp") and row["jp"] in filter_text)
            ]
            if visible_quotes:
                quote_bits = []
                for row in visible_quotes[:6]:
                    sp = f"[{row['speaker']}]" if row.get("speaker") else ""
                    if row.get("jp") and row.get("zh"):
                        quote_bits.append(f"{sp}{row['jp']} => {row['zh']}")
                    elif row.get("zh"):
                        quote_bits.append(f"{sp}{row['zh']}")
                if quote_bits:
                    lines.append("- 跨章呼应原话定译：" + "；".join(quote_bits))

            if not lines:
                return ""
            return "【全书叙事骨架与本章视角】\n" + "\n".join(lines)

    def format_glossary_for_prompt(
        self,
        filter_text: str | None = None,
        *,
        tiered: bool = False,
        compact_limit: int = 18,
        chapter_href: str | None = None,
    ) -> str:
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
                lines.append("【全书题材与称呼备忘（服从当前文风预设，以当下原文呼吸为准）】")
                lines.extend(prof_lines)

            narrative_block = self.format_narrative_context_for_prompt(
                chapter_href=chapter_href,
                filter_text=filter_text or "",
            )
            if narrative_block:
                if lines:
                    lines.append("")
                lines.append(narrative_block)

            chars = self.glossary.get("characters") or {}
            filtered_chars: list[tuple[str, dict[str, Any]]] = []
            other_chars: list[tuple[str, dict[str, Any]]] = []
            for jp_name, info in chars.items():
                if filter_text is not None and not _entry_matches_text(jp_name, info, filter_text, is_character=True):
                    if tiered:
                        other_chars.append((jp_name, info))
                    continue
                filtered_chars.append((jp_name, info))

            order = list(self._chapter_order)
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
                    visible_stages = [
                        st["note"]
                        for st in _normalize_relationship_stages(info.get("relationship_stages"))
                        if _href_visible_at(st.get("from_href", ""), chapter_href, order)
                    ]
                    if visible_stages:
                        parts.append(f"阶段关系:{'；'.join(dict.fromkeys(visible_stages[-3:]))}")
                    lines.append("- " + " | ".join(parts))

            terms = self.glossary.get("terms") or {}
            filtered_terms: list[tuple[str, dict[str, Any]]] = []
            other_terms: list[tuple[str, dict[str, Any]]] = []
            for jp_term, info in terms.items():
                if filter_text is not None and not _entry_matches_text(jp_term, info, filter_text, is_character=False):
                    if tiered:
                        other_terms.append((jp_term, info))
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

            if tiered and filter_text is not None:
                compact_items: list[str] = []
                for jp_name, info in other_chars[:compact_limit]:
                    zh = info.get("zh_name", jp_name)
                    meta_bits: list[str] = []
                    if info.get("gender") and info.get("gender") != "未知":
                        meta_bits.append(info["gender"])
                    if info.get("first_person"):
                        meta_bits.append(info["first_person"])
                    tag = f"({'/'.join(meta_bits)})" if meta_bits else ""
                    compact_items.append(f"{jp_name}->{zh}{tag}")

                priority_terms = [
                    (jp_t, inf)
                    for jp_t, inf in other_terms
                    if inf.get("locked") or inf.get("source") in ("official_web", "user")
                ]
                for jp_term, info in priority_terms[:compact_limit]:
                    compact_items.append(f"{jp_term}->{info.get('zh_name', jp_term)}")

                if compact_items:
                    if lines:
                        lines.append("")
                    lines.append("【其余角色与锁定译名速查（防无主语对白与简称漏译）】")
                    lines.append("- " + "；".join(compact_items))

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
                    marked = False
                    for item in summaries:
                        if item.get("href") == chapter_id and not item.get("stale"):
                            item["stale"] = True
                            marked = True
                    if marked:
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
