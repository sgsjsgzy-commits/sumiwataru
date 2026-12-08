"""Zero-API-key subscribed AI agent workflow engine for Sumiwataru (澄渡).

Allows Antigravity, Claude Code, Codex, Cursor, OpenClaw, or CLI users to:
1. Unpack an EPUB or split a TXT book into chapters & chunks (`init_book_workspace`)
2. Look up official Chinese character/item/title translations online (`lookup_official_lore`)
3. Curate/lock glossary entries (`update_glossary_entries`)
4. Pull pending translation batches with pre-assembled glossary, rolling context,
   and literary preset prompts (`get_next_batch`)
5. Submit translated batches with deterministic punctuation cleanup, QA checks,
   and atomic checkpoints (`submit_translation_batch`)
6. Inspect progress (`get_workflow_status`) and pack final EPUB/TXT + QA report
   (`pack_translated_book`)
"""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
import json
from pathlib import Path
import re
import shutil
import tempfile
from typing import Any

from sumiwataru.config import STYLE_PRESETS, load_config
from sumiwataru.epub_io import (
    BookMetadata,
    ChapterDoc,
    ParagraphItem,
    apply_translations_to_chapter,
    chunk_paragraphs,
    classify_chapter_kind,
    convert_epub_to_horizontal,
    export_txt_book,
    get_book_metadata,
    get_spine_html_paths,
    is_non_story_chapter,
    parse_chapter,
    parse_txt_book,
    repack_epub,
    unpack_epub,
)
from sumiwataru.lore_search import KANA_RE, LoreResult, LoreSearcher
from sumiwataru.postprocess import (
    QAIssue,
    audit_book_consistency,
    check_paragraph_qa,
    clean_punctuation,
    collect_style_hints,
    glossary_pairs,
    write_qa_report,
)
from sumiwataru.prompts import (
    build_fused_translate_prompts,
    paragraph_context,
    paragraph_lookahead,
    parse_chapter_summary_response,
    resolve_style_preset,
)
from sumiwataru.state import WorkState, _atomic_write_json

MANIFEST_FILENAME = "manifest.json"
STYLE_PROFILE_MISSING_WARNING = (
    "尚未配置全书 style_profile（文体定调、叙事视角与互称规则），建议先调用 scan_book_entities 与 update_glossary 建档。"
)

_SCAN_HONORIFIC_RE = re.compile(
    r"([\u4E00-\u9FFF々\u30A0-\u30FFー]{1,6})(さん|くん|ちゃん|先輩|先生|様|殿|お姉さん|姉さん|お兄さん|兄さん)"
)
_SCAN_SPEAKER_RE = re.compile(
    r"「[^」\n]{1,90}」(?:と|、)\s*([\u4E00-\u9FFF々\u30A0-\u30FFー]{2,6})(?:は|が|も)"
)
_SCAN_BRACKET_TERM_RE = re.compile(r"[『《]([^『』《》\n]{2,20})[』》]")
_SCAN_KATAKANA_RE = re.compile(r"[\u30A0-\u30FFー]{3,14}")
_SCAN_KANJI_COMPOUND_RE = re.compile(r"[\u4E00-\u9FFF々]{3,8}")
_SCAN_GENERIC_NAMES = {
    "皆", "みな", "奥", "お客", "客", "店員", "お父", "お母", "父", "母", "お姉", "お兄",
    "姉", "兄", "おじ", "おば", "お爺", "お婆", "彼", "彼女", "誰", "誰か", "自分", "相手",
    "先輩", "後輩", "先生", "生徒", "友達", "友人", "家族", "大人", "子供", "子ども", "二人",
    "みんな", "人々", "人間", "男子", "女子", "少年", "少女", "男の子", "女の子",
    "神", "仏", "王", "姫", "お姫", "お日", "お月", "不", "無", "有", "異", "同", "多",
    "仕", "模", "文", "貴", "左", "行", "出", "見", "言", "思", "知", "来", "入", "立",
    "一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "何", "別", "他", "今",
}
_SCAN_PURE_HIRAGANA_RE = re.compile(r"^[\u3040-\u309Fーぁぃぅぇぉっゃゅょ]+$")
_SCAN_COMMON_KATAKANA = {
    "スマホ", "スマートフォン", "ベッド", "ドア", "クラス", "メール", "トイレ", "テレビ", "パソコン",
    "コンビニ", "バイト", "アルバイト", "テーブル", "カーテン", "ソファー", "ソファ", "エレベーター",
    "エスカレーター", "エアコン", "マンション", "アパート", "メッセージ", "アプリ", "ページ", "ショック",
    "タイミング", "バランス", "パターン", "ポイント", "イメージ", "レベル", "テンション", "リアクション",
    "スケジュール", "カレンダー", "ポケット", "バッグ", "スニーカー", "スカート", "シャツ", "ジャケット",
    "コート", "タオル", "コップ", "グラス", "カップ", "コーヒー", "ミルク", "パン", "ケーキ", "アイス",
    "ジュース", "レストラン", "カフェ", "ホテル", "ビル", "バス", "タクシー", "バイク", "カメラ",
    "ビデオ", "ゲーム", "アニメ", "マンガ", "ドラマ", "ニュース", "ネット", "インターネット", "サイト",
    "プロローグ", "エピローグ", "タイトル", "コメント", "アドバイス", "チャンス", "ルール", "マナー",
    "テスト", "クラスメイト", "クラスメート", "グループ", "メンバー", "チーム", "リーダー", "センター",
    "グラウンド", "プール", "ベンチ", "ノート", "ペン", "シャープペン", "レポート", "プリント",
    "リビング", "キッチン", "ダイニング", "ベランダ", "クローゼット", "シャワー", "シャンプー",
    "ストレス", "プレッシャー", "コンプレックス", "プライド", "ロマンチック", "ドラマチック",
    "シンプル", "リアル", "ノーマル", "オリジナル", "スペシャル", "パーフェクト", "クリア", "スタート",
    "ストップ", "チェック", "セット", "カット", "シフト", "デート", "キス", "ハグ", "プレゼント",
    "サプライズ", "クリスマス", "バレンタイン", "ハロウィン", "イベント", "フェスティバル",
    "メッセージ", "ライン", "アイコン", "アカウント", "パスワード", "イヤホン", "ヘッドホン",
}
_SCAN_COMMON_KANJI_TERMS = {
    "大丈夫", "不思議", "一生懸命", "当たり前", "小学校", "中学校", "高校生", "大学生", "放課後",
    "図書館", "図書室", "保健室", "職員室", "教室内", "通学路", "自転車", "電車内", "地下鉄",
    "一時間", "二時間", "三時間", "十分間", "三十分", "五分間", "数分間", "数秒間", "一日中",
    "何回目", "違和感", "雰囲気", "表情筋", "罪悪感", "達成感", "緊張感", "存在感", "現実感",
    "可能性", "必要性", "関係性", "共通点", "注意点", "問題点", "具体的", "基本的", "一般的",
    "圧倒的", "物理的", "精神的", "個人的", "人間的", "自然的", "必然的", "偶然的", "瞬間的",
}
_FIRST_PERSON_LIST = ("俺", "僕", "私", "あたし", "わたくし", "うち", "自分")




def _load_manifest(work_dir: Path | str) -> tuple[Path, dict[str, Any]]:
    wp = Path(work_dir).resolve()
    manifest_path = wp / MANIFEST_FILENAME
    if not manifest_path.is_file():
        raise FileNotFoundError(
            f"Workspace not initialized (missing {manifest_path}). Run init_book_workspace first."
        )
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "chapters" not in data:
        raise ValueError(f"Invalid manifest.json at {manifest_path}")
    return wp, data


def _load_chapter_paragraphs(work_dir: Path, chapter_entry: dict[str, Any]) -> list[ParagraphItem]:
    payload_rel = chapter_entry.get("payload_file", "")
    payload_path = work_dir / payload_rel
    if not payload_path.is_file():
        raise FileNotFoundError(f"Missing chapter payload file: {payload_path}")
    raw_items = json.loads(payload_path.read_text(encoding="utf-8"))
    return [
        ParagraphItem(
            pid=str(item["pid"]),
            text=str(item["text"]),
            tag_name=str(item.get("tag_name", "p")),
            has_inline_markup=bool(item.get("has_inline_markup", False)),
            scene_break_before=bool(item.get("scene_break_before", False)),
        )
        for item in raw_items
    ]


def _safe_payload_filename(index: int, href: str) -> str:
    safe_href = href.replace("/", "__").replace("\\", "__").replace(":", "_")
    return f"chapters/{index:04d}_{safe_href}.json"




def init_book_workspace(
    input_path: str | Path,
    work_dir: str | Path | None = None,
    preset: str = "lucid_grace",
    strip_furigana: bool = True,
    bilingual: bool = False,
    chunk_max_chars: int = 1600,
    chunk_max_paragraphs: int = 0,
) -> dict[str, Any]:
    """Unpack EPUB or split TXT book, extract metadata, chunk chapters, and build manifest.json."""
    src_path = Path(input_path).resolve()
    if not src_path.is_file():
        raise FileNotFoundError(f"Input file not found: {src_path}")

    suffix = src_path.suffix.lower()
    if suffix not in (".epub", ".txt"):
        raise ValueError(f"Unsupported file type '{suffix}'. Only .epub and .txt are supported.")

    work_p = Path(work_dir).resolve() if work_dir else (src_path.parent / "work" / src_path.stem)
    work_p.mkdir(parents=True, exist_ok=True)
    state = WorkState(work_p)
    state.bind_source(src_path, strip_furigana)
    (work_p / "chapters").mkdir(parents=True, exist_ok=True)

    cfg = load_config()
    epub_cfg = cfg.get("epub") or {}
    pipe_cfg = cfg.get("pipeline") or {}
    force_horizontal = bool(epub_cfg.get("force_horizontal", True))
    target_lang = str(epub_cfg.get("target_lang", "zh-CN"))
    ctx_window = int(pipe_cfg.get("context_window_paragraphs", 5))
    lookahead_window = int(pipe_cfg.get("lookahead_paragraphs", 2))
    chosen_preset = preset if preset in STYLE_PRESETS else "lucid_grace"

    chapters: list[ChapterDoc] = []
    extract_dir_str = ""
    opf_path_str = ""

    if suffix == ".epub":
        source_type = "epub"
        extract_dir = work_p / "epub_unpacked"
        unpack_epub(src_path, extract_dir)
        opf_path, spine_items = get_spine_html_paths(extract_dir)
        meta = get_book_metadata(opf_path, extract_dir)
        extract_dir_str = str(extract_dir)
        opf_path_str = str(opf_path)

        for idx, (href, abs_path) in enumerate(spine_items, 1):
            ch = parse_chapter(idx, href, abs_path, strip_furigana=strip_furigana)
            if ch.paragraphs:
                chapters.append(ch)
    else:
        source_type = "txt"
        meta = BookMetadata(title=src_path.stem, author="", language="ja", cover_path=None)
        parsed = parse_txt_book(src_path, work_dir=work_p)
        chapters = [ch for ch in parsed if ch.paragraphs]

    manifest_chapters: list[dict[str, Any]] = []
    total_paragraphs = 0
    total_chars = 0
    total_chunks = 0
    opening_snippets: list[str] = []
    opening_len = 0
    fallback_opening: list[str] = []
    fallback_len = 0

    for ch in chapters:
        ch_kind = classify_chapter_kind(ch)
        is_story = ch_kind == "story"
        payload_rel = _safe_payload_filename(ch.index, ch.href)
        payload_abs = work_p / payload_rel
        para_dicts = [
            {
                "pid": p.pid,
                "text": p.text,
                "tag_name": p.tag_name,
                "has_inline_markup": p.has_inline_markup,
                "scene_break_before": bool(p.scene_break_before),
            }
            for p in ch.paragraphs
        ]
        _atomic_write_json(payload_abs, para_dicts)

        chunks = chunk_paragraphs(
            ch.paragraphs,
            max_chars=int(chunk_max_chars),
            max_paragraphs=(int(chunk_max_paragraphs) or None),
        )
        chunk_entries = [
            {
                "chunk_index": c_idx,
                "pids": [p.pid for p in chunk],
                "char_count": sum(len(p.text) for p in chunk),
            }
            for c_idx, chunk in enumerate(chunks)
        ]

        ch_chars = sum(len(p.text) for p in ch.paragraphs)
        total_paragraphs += len(ch.paragraphs)
        total_chars += ch_chars
        total_chunks += len(chunk_entries)

        if is_story and opening_len < 1600:
            for p in ch.paragraphs:
                if opening_len >= 1600:
                    break
                opening_snippets.append(p.text)
                opening_len += len(p.text) + 1
        elif not is_story and fallback_len < 1600:
            for p in ch.paragraphs:
                if fallback_len >= 1600:
                    break
                fallback_opening.append(p.text)
                fallback_len += len(p.text) + 1

        manifest_chapters.append(
            {
                "index": ch.index,
                "href": ch.href,
                "title": ch.title,
                "chapter_kind": ch_kind,
                "is_story": is_story,
                "file_path": str(ch.file_path),
                "payload_file": payload_rel,
                "total_paragraphs": len(ch.paragraphs),
                "total_chars": ch_chars,
                "chunks": chunk_entries,
            }
        )

    book_meta_dict = {
        "title": meta.title,
        "author": meta.author,
        "language": meta.language,
        "cover_path": str(meta.cover_path) if meta.cover_path else None,
    }

    manifest = {
        "version": 1,
        "source_path": str(src_path),
        "source_type": source_type,
        "work_dir": str(work_p),
        "extract_dir": extract_dir_str,
        "opf_path": opf_path_str,
        "book_meta": book_meta_dict,
        "settings": {
            "preset": chosen_preset,
            "strip_furigana": bool(strip_furigana),
            "force_horizontal": force_horizontal,
            "target_lang": target_lang,
            "bilingual": bool(bilingual),
            "chunk_max_chars": int(chunk_max_chars),
            "chunk_max_paragraphs": int(chunk_max_paragraphs),
            "context_window_paragraphs": ctx_window,
            "lookahead_paragraphs": lookahead_window,
        },
        "chapters": manifest_chapters,
    }
    _atomic_write_json(work_p / MANIFEST_FILENAME, manifest)

    state.set_book_meta(title=meta.title, author=meta.author, language=meta.language)
    state.set_chapter_order([c["href"] for c in manifest_chapters])
    style_configured = state.has_style_profile()
    non_story_hrefs = [c["href"] for c in manifest_chapters if not c.get("is_story", True)]
    preview_lines = opening_snippets or fallback_opening

    return {
        "status": "ok",
        "work_dir": str(work_p),
        "manifest_path": str(work_p / MANIFEST_FILENAME),
        "glossary_path": str(state.glossary_path),
        "source_path": str(src_path),
        "source_type": source_type,
        "book_meta": book_meta_dict,
        "preset": chosen_preset,
        "total_chapters": len(manifest_chapters),
        "story_chapters_count": len(manifest_chapters) - len(non_story_hrefs),
        "non_story_chapters": non_story_hrefs,
        "style_profile_configured": style_configured,
        "warnings": [] if style_configured else [STYLE_PROFILE_MISSING_WARNING],
        "total_chunks": total_chunks,
        "total_paragraphs": total_paragraphs,
        "total_jp_chars": total_chars,
        "chapters": [
            {
                "index": c["index"],
                "href": c["href"],
                "title": c["title"],
                "chapter_kind": c["chapter_kind"],
                "is_story": c["is_story"],
                "paragraphs": c["total_paragraphs"],
                "chunks": len(c["chunks"]),
                "chars": c["total_chars"],
            }
            for c in manifest_chapters
        ],
        "opening_preview": "\n".join(preview_lines)[:1600],
    }


def scan_book_entities(
    work_dir: str | Path,
    *,
    top_k: int = 30,
) -> dict[str, Any]:
    """Fast local zero-API pre-scan of whole-book characters, terms, POV pronouns, non-story pages, and opening samples."""
    work_p, manifest = _load_manifest(work_dir)
    state = WorkState(work_p)
    chapters = manifest.get("chapters") or []
    limit_k = max(5, min(100, int(top_k)))

    existing_chars = state.glossary.get("characters") or {}
    existing_terms = state.glossary.get("terms") or {}

    char_counts: Counter[str] = Counter()
    char_chapters: dict[str, set[str]] = {}
    char_hints: dict[str, set[str]] = {}

    bracket_counts: Counter[str] = Counter()
    bracket_chapters: dict[str, set[str]] = {}
    kata_counts: Counter[str] = Counter()
    kata_chapters: dict[str, set[str]] = {}
    kanji_counts: Counter[str] = Counter()
    kanji_chapters: dict[str, set[str]] = {}

    fp_narration: Counter[str] = Counter()
    fp_dialogue: Counter[str] = Counter()

    story_list: list[dict[str, Any]] = []
    non_story_list: list[dict[str, Any]] = []
    chapter_samples: list[dict[str, Any]] = []

    for ch in chapters:
        href = ch["href"]
        paras = _load_chapter_paragraphs(work_p, ch)
        ch_kind = str(ch.get("chapter_kind") or classify_chapter_kind(href, ch.get("title", ""), paras))
        is_story = ch_kind == "story"
        ch_summary = {
            "index": ch["index"],
            "href": href,
            "title": ch.get("title", ""),
            "chapter_kind": ch_kind,
            "paragraphs": len(paras),
        }
        if not is_story:
            non_story_list.append(ch_summary)
            continue
        story_list.append(ch_summary)
        if len(chapter_samples) < 3:
            excerpt_lines: list[str] = []
            used = 0
            for p in paras:
                if used and used + len(p.text) > 400:
                    break
                excerpt_lines.append(p.text[:400])
                used += len(p.text) + 1
            chapter_samples.append({**ch_summary, "excerpt": "\n".join(excerpt_lines)})

        for p in paras:
            text = p.text
            for m in _SCAN_HONORIFIC_RE.finditer(text):
                base, suf = m.group(1), m.group(2)
                if base in _SCAN_GENERIC_NAMES:
                    continue
                if len(base) == 1 and (suf in ("様", "殿", "先生") or not re.match(r"^[\u4E00-\u9FFF]$", base)):
                    continue
                char_counts[base] += 1
                char_chapters.setdefault(base, set()).add(href)
                char_hints.setdefault(base, set()).add(base + suf)

            for m in _SCAN_SPEAKER_RE.finditer(text):
                speaker = m.group(1)
                if speaker in _SCAN_GENERIC_NAMES:
                    continue
                char_counts[speaker] += 1
                char_chapters.setdefault(speaker, set()).add(href)
                char_hints.setdefault(speaker, set()).add("对话主语")

            for m in _SCAN_BRACKET_TERM_RE.finditer(text):
                term = m.group(1).strip()
                if not term:
                    continue
                if term.endswith(("？", "！", "?", "!", "。", "、")) or (len(term) <= 4 and _SCAN_PURE_HIRAGANA_RE.match(term)):
                    continue
                if "、" in term and len(term) > 10:
                    continue
                bracket_counts[term] += 1
                bracket_chapters.setdefault(term, set()).add(href)

            for m in _SCAN_KATAKANA_RE.finditer(text):
                kw = m.group(0)
                if kw in _SCAN_COMMON_KATAKANA or kw in char_counts:
                    continue
                kata_counts[kw] += 1
                kata_chapters.setdefault(kw, set()).add(href)

            for m in _SCAN_KANJI_COMPOUND_RE.finditer(text):
                cw = m.group(0)
                if cw in _SCAN_COMMON_KANJI_TERMS or cw in char_counts:
                    continue
                kanji_counts[cw] += 1
                kanji_chapters.setdefault(cw, set()).add(href)

            in_dial = text.startswith(("「", "『"))
            bucket = fp_dialogue if in_dial else fp_narration
            for fp in _FIRST_PERSON_LIST:
                c = text.count(fp)
                if c:
                    bucket[fp] += c

    char_ranked = sorted(
        char_counts.items(),
        key=lambda kv: (len(char_chapters.get(kv[0], ())), kv[1], len(kv[0])),
        reverse=True,
    )
    character_candidates = [
        {
            "jp": name,
            "count": count,
            "chapters": len(char_chapters.get(name, ())),
            "hints": sorted(char_hints.get(name, ()))[:4],
            "in_glossary": name in existing_chars
            or any(name in (inf.get("aliases") or []) or name in k for k, inf in existing_chars.items()),
        }
        for name, count in char_ranked[:limit_k]
    ]

    term_rows: list[dict[str, Any]] = []
    seen_terms: set[str] = set()
    for term, count in bracket_counts.most_common(limit_k):
        if term in seen_terms:
            continue
        seen_terms.add(term)
        term_rows.append(
            {
                "jp": term,
                "kind": "bracketed",
                "count": count,
                "chapters": len(bracket_chapters.get(term, ())),
                "in_glossary": term in existing_terms,
            }
        )
    for term, count in kata_counts.most_common(limit_k * 2):
        if term in seen_terms or term in char_counts:
            continue
        if count < 2 and len(kata_chapters.get(term, ())) < 2:
            continue
        seen_terms.add(term)
        term_rows.append(
            {
                "jp": term,
                "kind": "katakana",
                "count": count,
                "chapters": len(kata_chapters.get(term, ())),
                "in_glossary": term in existing_terms or term in existing_chars,
            }
        )
    for term, count in kanji_counts.most_common(limit_k * 2):
        if term in seen_terms or term in char_counts:
            continue
        ch_n = len(kanji_chapters.get(term, ()))
        if count < 3 or (len(story_list) >= 2 and ch_n < 2):
            continue
        seen_terms.add(term)
        term_rows.append(
            {
                "jp": term,
                "kind": "compound",
                "count": count,
                "chapters": ch_n,
                "in_glossary": term in existing_terms or term in existing_chars,
            }
        )
    term_rows.sort(key=lambda r: (r["kind"] == "bracketed", r["chapters"], r["count"]), reverse=True)
    term_candidates = term_rows[:limit_k]

    style_configured = state.has_style_profile()
    warnings = [] if style_configured else [STYLE_PROFILE_MISSING_WARNING]
    next_steps = [
        "1. 结合 chapter_samples 与 character_candidates/term_candidates，先调用 lookup_official_lore 查验书名、主要角色与专词官方中文译名；",
        "2. 调用 update_glossary 写入并锁定全书 style_profile、characters（含 aliases/声纹）与 terms（可选写入 narrative_skeleton）；",
        "3. 再循环调用 get_next_translation_batch -> submit_translation_batch 推进全书翻译。",
    ]

    return {
        "status": "ok",
        "work_dir": str(work_p),
        "book_meta": state.glossary.get("book_meta") or manifest.get("book_meta") or {},
        "story_chapters_count": len(story_list),
        "non_story_chapters": non_story_list,
        "style_profile_configured": style_configured,
        "style_profile_missing": not style_configured,
        "warnings": warnings,
        "first_person_pronouns": {
            "narration": dict(fp_narration.most_common()),
            "dialogue": dict(fp_dialogue.most_common()),
        },
        "character_candidates": character_candidates,
        "term_candidates": term_candidates,
        "chapter_samples": chapter_samples,
        "recommended_next_steps": next_steps,
    }


def lookup_official_lore(
    work_dir: str | Path,
    terms: list[str | dict[str, Any]] | None = None,
    max_workers: int = 6,
) -> dict[str, Any]:
    """Run online official Chinese translation lookup and merge confirmed entries into glossary.json."""
    work_p, manifest = _load_manifest(work_dir)
    state = WorkState(work_p)
    cfg = load_config()
    searcher = LoreSearcher(search_cfg=cfg.get("search"), state=state)

    book_meta = state.glossary.get("book_meta") or manifest.get("book_meta") or {}
    book_title = str(book_meta.get("title") or "")
    book_title_zh = str(book_meta.get("zh_title") or "")

    results: dict[str, LoreResult] = {}
    try:
        # Look up official Chinese title for the book itself if needed
        if terms is None and book_title and not book_title_zh and KANA_RE.search(book_title):
            title_res = searcher.search_term(book_title, category="book", book_title=book_title)
            results[book_title] = title_res
            if title_res.status in ("official_found", "cached") and title_res.zh_name:
                book_title_zh = title_res.zh_name
                state.set_book_meta(zh_title=book_title_zh)

        if terms is not None:
            parsed_terms: list[tuple[str, str, str]] = []
            for item in terms:
                if isinstance(item, str) and item.strip():
                    jp = item.strip()
                    default_cat = "character" if jp in (state.glossary.get("characters") or {}) else "term"
                    parsed_terms.append((jp, default_cat, ""))
                elif isinstance(item, dict) and str(item.get("jp_term", "")).strip():
                    jp = str(item["jp_term"]).strip()
                    default_cat = "character" if jp in (state.glossary.get("characters") or {}) else "term"
                    cat = str(item.get("category") or default_cat)
                    hint = str(item.get("search_hint") or "")
                    parsed_terms.append((jp, cat, hint))

            if parsed_terms:
                workers = max(1, min(int(max_workers), len(parsed_terms)))
                with ThreadPoolExecutor(max_workers=workers) as pool:
                    fut_map = {
                        pool.submit(
                            searcher.search_term,
                            jp,
                            category=cat,
                            book_title=book_title,
                            search_hint=hint,
                        ): (jp, cat)
                        for jp, cat, hint in parsed_terms
                    }
                    for fut in as_completed(fut_map):
                        jp, cat = fut_map[fut]
                        try:
                            res = fut.result()
                        except Exception as exc:
                            res = LoreResult(jp_term=jp, zh_name="", status="error", snippet=str(exc)[:200])
                        results[jp] = res
                        if res.status in ("official_found", "cached") and res.zh_name:
                            searcher._apply_result_to_state(state, jp, cat, res)
        else:
            batch_res = searcher.batch_lookup_glossary(
                state,
                book_title=book_title,
                max_workers=max_workers,
            )
            results.update(batch_res)
    finally:
        searcher.close()

    status_counts = {"official_found": 0, "cached": 0, "not_found": 0, "error": 0}
    formatted_results: dict[str, Any] = {}
    for jp, r in results.items():
        status_counts[r.status] = status_counts.get(r.status, 0) + 1
        formatted_results[jp] = {
            "zh_name": r.zh_name,
            "status": r.status,
            "source": r.source,
            "evidence_url": r.evidence_url,
            "snippet": r.snippet,
            "candidates": [asdict(c) for c in r.candidates[:3]],
        }

    return {
        "status": "ok",
        "work_dir": str(work_p),
        "book_title": book_title,
        "book_title_zh": book_title_zh,
        "queried_count": len(results),
        "official_found_count": status_counts["official_found"],
        "cached_count": status_counts["cached"],
        "not_found_count": status_counts["not_found"],
        "error_count": status_counts["error"],
        "results": formatted_results,
        "glossary_path": str(state.glossary_path),
    }


def update_glossary_entries(
    work_dir: str | Path,
    characters: dict[str, Any] | None = None,
    terms: dict[str, Any] | None = None,
    lock: bool = True,
    style_profile: dict[str, Any] | None = None,
    narrative_skeleton: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Insert or update character sheets, terms, optional style_profile, and optional narrative_skeleton in glossary.json."""
    work_p, _ = _load_manifest(work_dir)
    state = WorkState(work_p)

    updated_chars = 0
    updated_terms = 0
    updated_profile = False
    updated_skeleton = False

    if isinstance(style_profile, dict) and style_profile:
        state.update_style_profile(style_profile, overwrite=True)
        updated_profile = True

    if isinstance(narrative_skeleton, dict) and narrative_skeleton:
        state.update_narrative_skeleton(narrative_skeleton, overwrite=True)
        updated_skeleton = True

    if isinstance(characters, dict):
        for jp_name, val in characters.items():
            jp = str(jp_name).strip()
            if not jp:
                continue
            payload: dict[str, Any] = (
                {"zh_name": val} if isinstance(val, str) else (dict(val) if isinstance(val, dict) else {})
            )
            if "locked" not in payload:
                payload["locked"] = bool(lock)
            if not payload.get("source"):
                payload["source"] = "user" if payload["locked"] else "ai"
            if not payload.get("confidence"):
                payload["confidence"] = "high"
            state.upsert_character(jp, payload, force=True)
            updated_chars += 1

    if isinstance(terms, dict):
        for jp_term, val in terms.items():
            jp = str(jp_term).strip()
            if not jp:
                continue
            payload = (
                {"zh_name": val} if isinstance(val, str) else (dict(val) if isinstance(val, dict) else {})
            )
            if "locked" not in payload:
                payload["locked"] = bool(lock)
            if not payload.get("source"):
                payload["source"] = "user" if payload["locked"] else "ai"
            if not payload.get("confidence"):
                payload["confidence"] = "high"
            state.upsert_term(jp, payload, force=True)
            updated_terms += 1

    return {
        "status": "ok",
        "work_dir": str(work_p),
        "updated_characters": updated_chars,
        "updated_terms": updated_terms,
        "updated_style_profile": updated_profile,
        "updated_narrative_skeleton": updated_skeleton,
        "total_characters": len(state.glossary.get("characters") or {}),
        "total_terms": len(state.glossary.get("terms") or {}),
        "style_profile": state.glossary.get("style_profile") or {},
        "narrative_skeleton": state.glossary.get("narrative_skeleton") or {},
        "glossary_path": str(state.glossary_path),
    }


def _count_pending(manifest: dict[str, Any], state: WorkState) -> tuple[int, int, int, int]:
    """Return (done_chunks, total_chunks, done_paras, total_paras)."""
    done_chunks = 0
    total_chunks = 0
    done_paras = 0
    total_paras = 0
    for ch in manifest.get("chapters") or []:
        cache = state.load_chapter_cache(ch["href"])
        total_paras += int(ch.get("total_paragraphs", 0))
        chunks = ch.get("chunks") or []
        total_chunks += len(chunks)
        for chunk in chunks:
            pids = chunk.get("pids") or []
            chunk_done = sum(1 for pid in pids if (cache.get(pid) or {}).get("final"))
            done_paras += chunk_done
            if pids and chunk_done == len(pids):
                done_chunks += 1
    return done_chunks, total_chunks, done_paras, total_paras


def get_next_batch(
    work_dir: str | Path,
    batch_chunks: int = 1,
    chapter_href: str | None = None,
) -> dict[str, Any]:
    """Fetch next pending chunk(s) with glossary, summaries, rolling context, and style guide."""
    work_p, manifest = _load_manifest(work_dir)
    state = WorkState(work_p)
    chapters = manifest.get("chapters") or []
    state.set_chapter_order([c["href"] for c in chapters])

    if chapter_href is not None:
        selected_chapters = [c for c in chapters if c["href"] == chapter_href]
        if not selected_chapters:
            valid = [c["href"] for c in chapters]
            raise ValueError(f"Unknown chapter_href '{chapter_href}'. Valid chapters: {valid}")
    else:
        selected_chapters = chapters

    target_chapter: dict[str, Any] | None = None
    target_cache: dict[str, dict[str, Any]] = {}
    selected_chunks: list[dict[str, Any]] = []
    remaining_pending_in_chapter_after = 0

    limit_chunks = max(1, int(batch_chunks))

    for ch in selected_chapters:
        cache = state.load_chapter_cache(ch["href"])
        pending_in_ch = [
            chunk
            for chunk in (ch.get("chunks") or [])
            if any(not (cache.get(pid) or {}).get("final") for pid in (chunk.get("pids") or []))
        ]
        if pending_in_ch:
            target_chapter = ch
            target_cache = cache
            selected_chunks = pending_in_ch[:limit_chunks]
            remaining_pending_in_chapter_after = max(0, len(pending_in_ch) - len(selected_chunks))
            break

    done_chunks, total_chunks, done_paras, total_paras = _count_pending(manifest, state)
    remaining_chunks = total_chunks - done_chunks
    remaining_paras = total_paras - done_paras

    if target_chapter is None:
        return {
            "status": "completed",
            "done": True,
            "has_more": False,
            "work_dir": str(work_p),
            "completed_chunks": done_chunks,
            "total_chunks": total_chunks,
            "completed_paragraphs": done_paras,
            "total_paragraphs": total_paras,
            "remaining_chunks": remaining_chunks,
            "remaining_paragraphs": remaining_paras,
            "message": "本章已完成，可继续领取其他章节。" if remaining_paras else "全书翻译完成，可导出成书。",
        }

    all_paras = _load_chapter_paragraphs(work_p, target_chapter)
    para_by_pid = {p.pid: p for p in all_paras}
    pid_to_pos = {p.pid: idx for idx, p in enumerate(all_paras)}

    batch_pids: list[str] = []
    for chunk in selected_chunks:
        batch_pids.extend(chunk.get("pids") or [])

    pending_pids = [pid for pid in batch_pids if not (target_cache.get(pid) or {}).get("final")]
    first_pos = pid_to_pos[pending_pids[0]]
    batch_paras = []
    for offset, pid in enumerate(pending_pids):
        if pid_to_pos[pid] != first_pos + offset:
            break
        batch_paras.append(para_by_pid[pid])
    included = {p.pid for p in batch_paras}

    settings = manifest.get("settings") or {}
    ctx_size = int(settings.get("context_window_paragraphs", 5))
    lookahead_size = int(settings.get("lookahead_paragraphs", 2))
    ch_kind = str(
        target_chapter.get("chapter_kind")
        or classify_chapter_kind(target_chapter["href"], target_chapter.get("title", ""), all_paras)
    )
    is_story = ch_kind == "story"
    previous = []
    chapter_pos = chapters.index(target_chapter)
    if is_story and chapter_pos and first_pos < ctx_size:
        prior = None
        for idx_back in range(chapter_pos - 1, -1, -1):
            cand = chapters[idx_back]
            cand_kind = str(cand.get("chapter_kind") or ("story" if not is_non_story_chapter(cand["href"], cand.get("title", "")) else "other"))
            if cand_kind == "story":
                prior = cand
                break
        if prior is not None:
            prior_cache = state.load_chapter_cache(prior["href"])
            previous = [(p.text, (prior_cache.get(p.pid) or {}).get("final") or "（此段暂无定稿）")
                        for p in _load_chapter_paragraphs(work_p, prior)[-ctx_size:]]
    context_before_jp, context_before_zh = paragraph_context(all_paras, target_cache, first_pos, ctx_size, previous)

    last_end = pid_to_pos[batch_paras[-1].pid] + 1
    # Keep lookahead within the current chapter to avoid leaking next-chapter titles/spoilers.
    context_after_jp = paragraph_lookahead(all_paras, last_end, lookahead_size)

    cfg = load_config()
    style_cfg = dict(cfg.get("style") or {})
    preset_id = str(settings.get("preset") or style_cfg.get("active_preset") or "lucid_grace")
    style_cfg["active_preset"] = preset_id

    preset_name, voice_guide, few_shot_examples = resolve_style_preset(style_cfg)
    # Expose a lean, positive-only subset (no negative `bad` priming) to Agent/MCP callers.
    valid_examples = [
        {"jp": str(ex.get("jp") or "").strip(), "zh": str(ex.get("zh") or "").strip()}
        for ex in few_shot_examples
        if str(ex.get("jp") or "").strip() or str(ex.get("zh") or "").strip()
    ]
    dialogue_ex = [ex for ex in valid_examples if ex["jp"].startswith(("「", "『"))]
    non_dialogue_ex = [ex for ex in valid_examples if ex not in dialogue_ex]
    if dialogue_ex and non_dialogue_ex:
        clean_few_shot = [*non_dialogue_ex[:2], dialogue_ex[0]]
    else:
        clean_few_shot = valid_examples[:3]
    batch_jp_blob = "\n".join([*context_before_jp, *(p.text for p in batch_paras), *context_after_jp])
    glossary_text = state.format_glossary_for_prompt(
        filter_text=batch_jp_blob,
        tiered=True,
        chapter_href=target_chapter["href"],
    )
    recent_summaries = state.format_recent_summaries(
        up_to_href=target_chapter["href"],
        relevant_text=batch_jp_blob,
        include_skeleton_fallback=True,
    )
    narrative_context = state.format_narrative_context_for_prompt(
        chapter_href=target_chapter["href"],
        filter_text=batch_jp_blob,
    )
    style_configured = state.has_style_profile()
    warnings: list[str] = []
    if is_story and not style_configured:
        warnings.append(STYLE_PROFILE_MISSING_WARNING)

    sys_prompt, user_prompt = build_fused_translate_prompts(
        paragraphs=batch_paras,
        glossary_text=glossary_text,
        recent_summaries=recent_summaries,
        context_before_jp=context_before_jp,
        context_before_zh=context_before_zh,
        style_cfg=style_cfg,
        context_after_jp=context_after_jp,
    )

    is_last_chunk = remaining_pending_in_chapter_after == 0 and len(batch_paras) == len(pending_pids)
    return {
        "status": "pending",
        "done": False,
        "has_more": True,
        "work_dir": str(work_p),
        "chapter_index": target_chapter["index"],
        "chapter_href": target_chapter["href"],
        "chapter_title": target_chapter["title"],
        "chapter_kind": ch_kind,
        "is_story": is_story,
        "chunk_indices": [c["chunk_index"] for c in selected_chunks if included.intersection(c["pids"])],
        "is_last_chunk_of_chapter": is_last_chunk,
        "paragraphs": [
            {
                "pid": p.pid,
                "text": p.text,
                "tag_name": p.tag_name,
                "has_inline_markup": p.has_inline_markup,
                "scene_break_before": bool(p.scene_break_before),
            }
            for p in batch_paras
        ],
        "glossary_text": glossary_text,
        "narrative_context": narrative_context,
        "recent_summaries": recent_summaries,
        "context_before_jp": context_before_jp,
        "context_before_zh": context_before_zh,
        "context_after_jp": context_after_jp,
        "style_profile_configured": style_configured,
        "warnings": warnings,
        "style": {
            "preset_id": preset_id,
            "preset_name": preset_name,
            "principles": voice_guide,
            "few_shot_examples": clean_few_shot,
        },
        "expected_output_schema": {
            "type": "object",
            "description": "Mapping of paragraph ID -> Simplified Chinese translation string.",
            "required_pids": [p.pid for p in batch_paras],
            "summary_recommended": is_last_chunk and is_story,
        },
        "system_prompt": sys_prompt,
        "user_prompt": user_prompt,
        "progress": {
            "completed_chunks": done_chunks,
            "total_chunks": total_chunks,
            "remaining_chunks": remaining_chunks,
            "completed_paragraphs": done_paras,
            "total_paragraphs": total_paras,
            "remaining_paragraphs": remaining_paras,
        },
    }


def submit_translation_batch(
    work_dir: str | Path,
    chapter_href: str,
    translations: dict[str, str],
    summary: str | None = None,
    *,
    reject_hard_qa: bool = False,
    chapter_updates: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate PIDs, clean punctuation, run QA checks, and save atomic checkpoint."""
    if not isinstance(translations, dict) or not translations:
        raise ValueError("translations must be a non-empty dict of {pid: chinese_text}.")

    work_p, manifest = _load_manifest(work_dir)
    chapters = manifest.get("chapters") or []
    ch_entry = next((c for c in chapters if c["href"] == chapter_href), None)
    if ch_entry is None:
        valid = [c["href"] for c in chapters]
        raise ValueError(f"Unknown chapter_href '{chapter_href}'. Valid chapters: {valid}")

    all_paras = _load_chapter_paragraphs(work_p, ch_entry)
    orig_by_pid = {p.pid: p.text for p in all_paras}

    cfg = load_config()
    punct_cfg = cfg.get("punctuation") or {}
    state = WorkState(work_p)
    state.set_chapter_order([c["href"] for c in chapters])
    names = glossary_pairs(state, confirmed_only=True)
    updates = {}
    accepted_pids: list[str] = []
    rejected_pids: list[str] = []
    hard_qa_pids: list[str] = []
    unknown_pids: list[str] = []
    cleaned_map: dict[str, str] = {}
    qa_issues: list[QAIssue] = []
    style_hints: list[dict[str, Any]] = []

    for raw_pid, raw_text in translations.items():
        pid = str(raw_pid).strip()
        if pid not in orig_by_pid:
            unknown_pids.append(pid)
            continue
        cleaned = clean_punctuation(raw_text, punct_cfg) if isinstance(raw_text, str) else ""
        if not cleaned:
            raise ValueError(f"{chapter_href} / {pid} 需要非空译文字符串。")
        issues = check_paragraph_qa(chapter_href, pid, cleaned, source_jp=orig_by_pid[pid], confirmed_names=names)
        qa_issues.extend(issues)
        if issues:
            hard_qa_pids.append(pid)
        hints = collect_style_hints(cleaned, orig_by_pid[pid])
        if hints:
            preview = cleaned[:80] + ("…" if len(cleaned) > 80 else "")
            style_hints.append({"pid": pid, "hints": hints, "text_preview": preview})

        if reject_hard_qa and issues:
            rejected_pids.append(pid)
            continue

        updates[pid] = {"jp": orig_by_pid[pid], "draft": cleaned, "polished": cleaned,
                        "final": cleaned, "source": "agent"}
        accepted_pids.append(pid)
        cleaned_map[pid] = cleaned

    if not accepted_pids and not rejected_pids:
        raise ValueError(
            f"None of the submitted PIDs matched chapter '{chapter_href}'. Unknown PIDs: {unknown_pids}"
        )

    cache = state.update_chapter_cache(chapter_href, updates) if updates else state.load_chapter_cache(chapter_href)

    ch_done_paras = sum(1 for p in all_paras if (cache.get(p.pid) or {}).get("final"))
    ch_kind = str(ch_entry.get("chapter_kind") or classify_chapter_kind(chapter_href, ch_entry.get("title", ""), all_paras))
    is_story = ch_kind == "story"
    parsed_dynamics: dict[str, Any] = {
        "address_shifts": [],
        "recurring_quotes": [],
        "new_characters": {},
        "new_terms": {},
    }
    if ch_done_paras == len(all_paras) and summary and str(summary).strip():
        clean_summary, parsed_dynamics = parse_chapter_summary_response(str(summary))
        if clean_summary:
            state.record_chapter_summary(chapter_href, clean_summary, non_story=not is_story)
    if isinstance(chapter_updates, dict):
        if isinstance(chapter_updates.get("address_shifts"), list):
            parsed_dynamics["address_shifts"].extend(chapter_updates["address_shifts"])
        if isinstance(chapter_updates.get("recurring_quotes"), list):
            parsed_dynamics["recurring_quotes"].extend(chapter_updates["recurring_quotes"])
        if isinstance(chapter_updates.get("new_characters"), dict):
            parsed_dynamics["new_characters"].update(chapter_updates["new_characters"])
        if isinstance(chapter_updates.get("new_terms"), dict):
            parsed_dynamics["new_terms"].update(chapter_updates["new_terms"])
    if any(parsed_dynamics.values()):
        state.record_chapter_dynamics(
            chapter_href,
            address_shifts=parsed_dynamics["address_shifts"],
            recurring_quotes=parsed_dynamics["recurring_quotes"],
            new_characters=parsed_dynamics["new_characters"],
            new_terms=parsed_dynamics["new_terms"],
        )

    summary_stale = state.is_chapter_summary_stale(chapter_href)
    touched_pids = set(accepted_pids) | set(rejected_pids)
    missing_chunk_pids: list[str] = []
    for chunk in ch_entry.get("chunks") or []:
        c_pids = chunk.get("pids") or []
        if touched_pids.intersection(c_pids):
            for pid in c_pids:
                if not (cache.get(pid) or {}).get("final") and pid not in missing_chunk_pids:
                    missing_chunk_pids.append(pid)

    actions: list[str] = []
    if rejected_pids:
        actions.append(f"存在硬伤 QA 被拒收的段落（未写入定稿）：{', '.join(rejected_pids)}")
    elif hard_qa_pids:
        actions.append(f"请优先复核并修正存在硬伤 QA 的段落：{', '.join(hard_qa_pids)}")
    if missing_chunk_pids:
        actions.append(f"当前分块仍有待补齐段落：{', '.join(missing_chunk_pids)}")
    if summary_stale:
        actions.append("本章译文已修订，原有摘要已保留并标为待刷新（stale），建议重传最新 summary。")

    done_chunks, total_chunks, done_paras, total_paras = _count_pending(manifest, state)
    pct = round(100.0 * done_paras / max(total_paras, 1), 2)

    return {
        "status": "rejected" if (reject_hard_qa and not accepted_pids) else "ok",
        "work_dir": str(work_p),
        "chapter_href": chapter_href,
        "accepted_count": len(accepted_pids),
        "accepted_pids": accepted_pids,
        "rejected_pids": rejected_pids,
        "hard_qa_pids": hard_qa_pids,
        "missing_chunk_pids": missing_chunk_pids,
        "unknown_pids": unknown_pids,
        "cleaned_translations": cleaned_map,
        "qa_issues": [asdict(iss) for iss in qa_issues],
        "qa_issue_count": len(qa_issues),
        "style_hints": style_hints,
        "style_hint_count": len(style_hints),
        "summary_stale": summary_stale,
        "action_required": "；".join(actions),
        "chapter_completed_paragraphs": ch_done_paras,
        "chapter_total_paragraphs": len(all_paras),
        "remaining_chunks": total_chunks - done_chunks,
        "remaining_paragraphs": total_paras - done_paras,
        "book_progress_pct": pct,
    }


def get_workflow_status(work_dir: str | Path) -> dict[str, Any]:
    """Return full workspace progress, glossary stats, and QA issue counts."""
    work_p, manifest = _load_manifest(work_dir)
    state = WorkState(work_p)
    chapters = manifest.get("chapters") or []

    chapter_statuses: list[dict[str, Any]] = []
    total_qa_issues = 0
    names = glossary_pairs(state, confirmed_only=True)
    done_chunks = 0
    total_chunks = 0
    done_paras = 0
    total_paras = 0

    for ch in chapters:
        href = ch["href"]
        all_paras = _load_chapter_paragraphs(work_p, ch)
        cache = state.load_chapter_cache(href)

        ch_done_paras = 0
        ch_issues = 0
        for p in all_paras:
            zh = str((cache.get(p.pid) or {}).get("final") or "")
            if zh:
                ch_done_paras += 1
                ch_issues += len(check_paragraph_qa(href, p.pid, zh, source_jp=p.text, confirmed_names=names))

        chunks = ch.get("chunks") or []
        ch_done_chunks = sum(
            1
            for c in chunks
            if (c.get("pids") or [])
            and all((cache.get(pid) or {}).get("final") for pid in c["pids"])
        )

        done_chunks += ch_done_chunks
        total_chunks += len(chunks)
        done_paras += ch_done_paras
        total_paras += len(all_paras)
        total_qa_issues += ch_issues

        chapter_statuses.append(
            {
                "index": ch["index"],
                "href": href,
                "title": ch["title"],
                "done_paragraphs": ch_done_paras,
                "total_paragraphs": len(all_paras),
                "done_chunks": ch_done_chunks,
                "total_chunks": len(chunks),
                "qa_issue_count": ch_issues,
            }
        )

    chars = state.glossary.get("characters") or {}
    terms = state.glossary.get("terms") or {}
    official_count = sum(
        1 for entry in (*chars.values(), *terms.values()) if isinstance(entry, dict) and entry.get("source") == "official_web"
    )
    locked_count = sum(
        1 for entry in (*chars.values(), *terms.values()) if isinstance(entry, dict) and entry.get("locked")
    )
    uncertain_count = len(state.get_uncertain_entries())
    style_configured = state.has_style_profile()
    skeleton_chapters = len((state.glossary.get("narrative_skeleton") or {}).get("chapters") or {})
    warnings = [] if style_configured else [STYLE_PROFILE_MISSING_WARNING]
    pct = round(100.0 * done_paras / max(total_paras, 1), 2)

    return {
        "status": "ok",
        "work_dir": str(work_p),
        "source_path": manifest.get("source_path", ""),
        "source_type": manifest.get("source_type", ""),
        "book_meta": state.glossary.get("book_meta") or manifest.get("book_meta") or {},
        "settings": manifest.get("settings") or {},
        "completed_chunks": done_chunks,
        "total_chunks": total_chunks,
        "remaining_chunks": total_chunks - done_chunks,
        "completed_paragraphs": done_paras,
        "total_paragraphs": total_paras,
        "remaining_paragraphs": total_paras - done_paras,
        "progress_pct": pct,
        "qa_issue_count": total_qa_issues,
        "style_profile_configured": style_configured,
        "warnings": warnings,
        "glossary": {
            "characters_count": len(chars),
            "terms_count": len(terms),
            "official_web_count": official_count,
            "locked_count": locked_count,
            "uncertain_count": uncertain_count,
            "style_profile_configured": style_configured,
            "narrative_skeleton_chapters": skeleton_chapters,
        },
        "chapters": chapter_statuses,
    }


def pack_translated_book(
    work_dir: str | Path,
    output_path: str | Path | None = None,
    *, allow_partial: bool = False,
) -> dict[str, Any]:
    """Write checkpointed translations back into EPUB/TXT, generate qa_report.md, and repack."""
    work_p, manifest = _load_manifest(work_dir)
    state = WorkState(work_p)
    cfg = load_config()
    settings = manifest.get("settings") or {}
    epub_cfg = cfg.get("epub") or {}

    source_path = Path(manifest["source_path"])
    source_type = manifest.get("source_type", "epub")
    strip_furigana = bool(settings.get("strip_furigana", epub_cfg.get("strip_furigana", True)))
    force_horizontal = bool(settings.get("force_horizontal", epub_cfg.get("force_horizontal", True)))
    bilingual = bool(settings.get("bilingual", epub_cfg.get("bilingual", False)))
    target_lang = str(settings.get("target_lang", epub_cfg.get("target_lang", "zh-CN")))

    if output_path is not None:
        out_p = Path(output_path).resolve()
    else:
        ext = ".txt" if source_type == "txt" else ".epub"
        out_p = source_path.parent / f"{source_path.stem}_zh{ext}"
    out_p.parent.mkdir(parents=True, exist_ok=True)

    all_issues: list[QAIssue] = []
    final_maps: dict[str, dict[str, str]] = {}
    audit_chapters: list[ChapterDoc] = []
    total_paras = 0
    done_paras = 0
    names = glossary_pairs(state, confirmed_only=True)

    for ch in manifest.get("chapters") or []:
        href = ch["href"]
        paras = _load_chapter_paragraphs(work_p, ch)
        audit_chapters.append(
            ChapterDoc(
                index=int(ch["index"]),
                href=str(href),
                title=str(ch["title"]),
                file_path=Path(ch["file_path"]),
                soup=None,
                elements=[],
                paragraphs=paras,
            )
        )
        cache = state.load_chapter_cache(href)
        fmap: dict[str, str] = {}
        total_paras += len(paras)
        for p in paras:
            zh = str((cache.get(p.pid) or {}).get("final") or "").strip()
            if zh:
                fmap[p.pid] = zh
                done_paras += 1
                all_issues.extend(check_paragraph_qa(href, p.pid, zh, source_jp=p.text, confirmed_names=names))
            elif allow_partial:
                all_issues.extend(check_paragraph_qa(href, p.pid, "", source_jp=p.text))
        final_maps[href] = fmap

    consistency_issues = audit_book_consistency(audit_chapters, final_maps, glossary=state)
    all_issues.extend(consistency_issues)

    if done_paras < total_paras and not allow_partial:
        raise ValueError(f"仍有 {total_paras - done_paras} 段待译。继续翻译，或使用 --allow-partial 导出预览。")
    if out_p == source_path.resolve():
        raise ValueError("输出路径与原书相同，请选择另一文件名。")
    if source_type == "epub":
        extract_dir = Path(manifest["extract_dir"])
        if not extract_dir.is_dir():
            raise FileNotFoundError(f"Unpacked EPUB directory not found: {extract_dir}")

        # Stage a fresh copy so repeated pack calls stay idempotent
        with tempfile.TemporaryDirectory(prefix="pack-", dir=work_p) as folder:
            staging_dir = Path(folder)
            shutil.copytree(extract_dir, staging_dir, dirs_exist_ok=True)

            opf_path, spine_items = get_spine_html_paths(staging_dir)
            for idx, (href, abs_path) in enumerate(spine_items, 1):
                fmap = final_maps.get(href)
                if not fmap:
                    continue
                ch_doc = parse_chapter(idx, href, abs_path, strip_furigana=strip_furigana)
                if ch_doc.paragraphs:
                    apply_translations_to_chapter(
                        ch_doc,
                        fmap,
                        bilingual=bilingual,
                        target_lang=target_lang,
                    )

            if force_horizontal:
                convert_epub_to_horizontal(staging_dir, opf_path, target_lang=target_lang)

            repack_epub(staging_dir, out_p)
    else:
        chapter_docs: list[ChapterDoc] = []
        for ch in manifest.get("chapters") or []:
            paras = _load_chapter_paragraphs(work_p, ch)
            chapter_docs.append(
                ChapterDoc(
                    index=int(ch["index"]),
                    href=str(ch["href"]),
                    title=str(ch["title"]),
                    file_path=Path(ch["file_path"]),
                    soup=None,
                    elements=[],
                    paragraphs=paras,
                )
            )
        export_txt_book(chapter_docs, final_maps, out_p, bilingual=bilingual)

    qa_report_path = write_qa_report(work_p, all_issues)
    pct = round(100.0 * done_paras / max(total_paras, 1), 2)

    return {
        "status": "ok" if done_paras == total_paras else "partial",
        "work_dir": str(work_p),
        "output_path": str(out_p),
        "qa_report_path": str(qa_report_path),
        "qa_issue_count": len(all_issues),
        "consistency_issue_count": len(consistency_issues),
        "translated_paragraphs": done_paras,
        "total_paragraphs": total_paras,
        "completion_pct": pct,
    }
