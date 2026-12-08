"""澄渡 · Sumiwataru — EPUB and TXT reading, ruby/furigana stripping, translation writeback, and horizontal layout conversion."""

from __future__ import annotations

from contextlib import contextmanager
import os
import posixpath
import re
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import unquote
from xml.etree import ElementTree as ET

from lxml import etree, html as lxml_html

try:
    from bs4 import BeautifulSoup as _BeautifulSoup  # type: ignore  # optional fallback only
except ImportError:  # pragma: no cover
    _BeautifulSoup = None  # type: ignore

XHTML_NS = "http://www.w3.org/1999/xhtml"
XML_LANG_ATTR = "{http://www.w3.org/XML/1998/namespace}lang"

BLOCK_TAGS = ("p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote")
BLOCK_TAG_SET = set(BLOCK_TAGS)
MEDIA_TAG_SET = {"img", "svg", "image"}
INLINE_MARKUP_SET = {"img", "svg", "image", "br", "em", "strong", "i", "b", "a"}
WRAPPER_EMPHASIS_SET = {"em", "strong", "i", "b"}

JP_CHAR_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
_SCENE_BREAK_RE = re.compile(r"^[\s　*＊・･◇◇◆■□○●☆★―—\-＝=～~]{1,32}$")

TXT_CHAPTER_HEADING_RE = re.compile(
    r"^(?:"
    r"第[一二三四五六七八九十百千万〇零0-9０-９]+[章話部節幕巻回節篇](?:[\s　：:\-—].*)?|"
    r"第[一二三四五六七八九十百千万〇零0-9０-９]+[章节回卷部集篇](?:[\s　：:\-—].*)?|"
    r"(?:プロローグ|エピローグ|インタールード|サイドストーリー|あとがき|幕間|序章|終章|間章|外伝|番外編)(?:[\s　：:\-—].*)?|"
    r"(?:序章|楔子|尾声|终章|幕间|番外|后记)(?:[\s　：:\-—].*)?|"
    r"(?:Chapter|CHAPTER|Prologue|PROLOGUE|Epilogue|EPILOGUE|Interlude|Part|PART|Act|ACT)\s*(?:[0-9IVXLCDM]+)?(?:[\s：:\-—.].*)?|"
    r"[【\[「『](?:第[一二三四五六七八九十百千万〇零0-9０-９]+[章話節回]|序章|終章|プロローグ|エピローグ|幕間|Chapter\s*[0-9IVXLCDM]+).*[】\]」』]"
    r")$"
)


@dataclass
class BookMetadata:
    title: str = ""
    author: str = ""
    language: str = "ja"
    cover_path: Path | None = None


@dataclass
class ParagraphItem:
    pid: str
    text: str
    tag_name: str
    has_inline_markup: bool = False
    scene_break_before: bool = False


@dataclass
class ChapterDoc:
    index: int
    href: str
    title: str
    file_path: Path
    soup: Any
    elements: list[Any]
    paragraphs: list[ParagraphItem]


_NON_STORY_HREF_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("toc", re.compile(r"(?:^|[/_-])(?:p-)?(?:toc|mokuji|contents|nav)(?:[0-9_-]*)(?:\.[^.]+)?$", re.I)),
    ("caution", re.compile(r"(?:^|[/_-])(?:p-)?(?:caution|notice|warning|chui|attention)(?:[0-9_-]*)(?:\.[^.]+)?$", re.I)),
    ("colophon", re.compile(r"(?:^|[/_-])(?:p-)?(?:colophon|okuduke|okuzuke|copyright|credit)(?:[0-9_-]*)(?:\.[^.]+)?$", re.I)),
    ("reference", re.compile(r"(?:^|[/_-])(?:p-)?(?:references?|biblio(?:graphy)?|citation)(?:[0-9_-]*)(?:\.[^.]+)?$", re.I)),
    ("frontmatter", re.compile(r"(?:^|[/_-])(?:p-)?(?:cover|titlepage|tobira|ad|advert)(?:[0-9_-]*)(?:\.[^.]+)?$", re.I)),
)
_TOC_TITLE_EXACT = {"目次", "もくじ", "目录", "目錄", "contents", "table of contents"}
_CAUTION_TITLE_HINTS = ("ご注意", "お断り", "本電子書籍", "電子書籍版について", "阅读提示", "阅读说明")
_COLOPHON_TITLE_EXACT = {"奥付", "おくづけ", "著作権", "版权", "版權", "版权页", "書誌情報"}
_REFERENCE_TITLE_HINTS = ("参考文献", "引用文献", "出典", "参考资料")
_FRONTMATTER_TITLE_EXACT = {"表紙", "カバー", "扉", "扉頁", "封面", "书名页"}
_CAUTION_BODY_KEYWORDS = (
    "電子書籍",
    "閲覧環境",
    "無断転載",
    "複製",
    "底本",
    "本文中の表現",
    "文字サイズ",
    "端末により",
    "リフロー",
    "フィクションであり",
    "実在の人物",
    "制作時の",
    "ご注意ください",
    "あらかじめご了承ください",
    "あらかじめご諒承ください",
)
_COLOPHON_BODY_KEYWORDS = (
    "著者",
    "発行者",
    "発行所",
    "株式会社",
    "ISBN",
    "初版",
    "印刷所",
    "製本",
    "装丁",
    "装幀",
    "イラスト",
    "Copyright",
    "©",
    "All rights reserved",
    "定価",
    "電子版",
    "KADOKAWA",
    "講談社",
    "集英社",
    "小学館",
    "新潮社",
    "早川書房",
    "SBクリエイティブ",
    "オーバーラップ",
    "ホビージャパン",
    "宝島社",
    "一迅社",
)
_TOC_LINE_EXTRA_RE = re.compile(
    r"^(?:[0-9０-９一二三四五六七八九十]+[\s　.．、]+.{1,30}|"
    r"(?:カバー|口絵|表紙|扉|目次|奥付|あとがき|プロローグ|エピローグ|序章|終章|幕間|解説|参考文献|引用文献).*)$"
)


def classify_chapter_kind(
    chapter_or_href: ChapterDoc | str,
    title: str = "",
    paragraphs: Iterable[ParagraphItem | str] | None = None,
) -> str:
    """Classify a chapter as 'story' or a non-story kind ('toc', 'caution', 'colophon', 'reference', 'frontmatter')."""
    if isinstance(chapter_or_href, ChapterDoc):
        href = chapter_or_href.href
        ch_title = chapter_or_href.title or title
        raw_paras: Iterable[ParagraphItem | str] = chapter_or_href.paragraphs if paragraphs is None else paragraphs
    else:
        href = str(chapter_or_href or "")
        ch_title = title
        raw_paras = paragraphs or ()

    # 1. Href segment match (most reliable for Japanese publisher EPUBs)
    norm_href = href.replace("\\", "/").strip()
    if norm_href:
        for kind, pat in _NON_STORY_HREF_PATTERNS:
            if pat.search(norm_href):
                return kind

    texts: list[str] = []
    for item in raw_paras:
        t = item.text if isinstance(item, ParagraphItem) else str(item or "")
        t = t.strip()
        if t:
            texts.append(t)

    # 2. Title or opening heading match
    title_clean = re.sub(r"[\s　:：\[\]【】「」『』]+", "", (ch_title or "").strip()).lower()
    first_clean = re.sub(r"[\s　:：\[\]【】「」『』]+", "", texts[0]).lower() if texts else ""
    for candidate in (title_clean, first_clean):
        if not candidate:
            continue
        if candidate in _TOC_TITLE_EXACT:
            return "toc"
        if candidate in _COLOPHON_TITLE_EXACT:
            return "colophon"
        if candidate in _FRONTMATTER_TITLE_EXACT:
            return "frontmatter"
        if any(h in candidate for h in _REFERENCE_TITLE_HINTS) and len(candidate) <= 12:
            return "reference"
        if any(h in candidate for h in _CAUTION_TITLE_HINTS) and len(candidate) <= 20:
            return "caution"

    if not texts:
        return "story"

    joined = "\n".join(texts)
    total_chars = sum(len(t) for t in texts)
    has_dialogue = ("「" in joined) or ("“" in joined)

    # 3. Content heuristics (guarded against false-flagging narrative prose/dialogue)
    if not has_dialogue:
        if total_chars <= 1800 and len(texts) <= 20:
            caution_hits = sum(1 for kw in _CAUTION_BODY_KEYWORDS if kw in joined)
            if caution_hits >= 2 or (
                caution_hits >= 1
                and total_chars <= 600
                and any(k in joined for k in ("電子書籍", "フィクションであり", "無断転載"))
            ):
                return "caution"

        if total_chars <= 2200 and len(texts) <= 35:
            colophon_hits = sum(1 for kw in _COLOPHON_BODY_KEYWORDS if kw in joined)
            strong_colophon = any(k in joined for k in ("©", "Copyright", "ISBN", "発行所", "株式会社", "All rights reserved"))
            if colophon_hits >= 3 or (colophon_hits >= 2 and strong_colophon):
                return "colophon"

        if 3 <= len(texts) <= 50:
            avg_len = total_chars / len(texts)
            period_ratio = sum(1 for t in texts if "。" in t) / len(texts)
            heading_hits = sum(
                1 for t in texts if TXT_CHAPTER_HEADING_RE.match(t) or _TOC_LINE_EXTRA_RE.match(t)
            )
            if avg_len <= 28 and period_ratio < 0.15 and heading_hits >= 2 and (heading_hits / len(texts)) >= 0.45:
                return "toc"

    return "story"


def is_non_story_chapter(
    chapter_or_href: ChapterDoc | str,
    title: str = "",
    paragraphs: Iterable[ParagraphItem | str] | None = None,
) -> bool:
    """Return True when the chapter is non-story front/back matter (TOC, caution, colophon, references, cover)."""
    return classify_chapter_kind(chapter_or_href, title=title, paragraphs=paragraphs) != "story"


def _local_name(elem: Any) -> str:
    tag = getattr(elem, "tag", None)
    if not isinstance(tag, str):
        return ""
    if "}" in tag:
        return tag.split("}", 1)[1].lower()
    return tag.lower()


def _qualify_tag(reference_elem: Any, local: str) -> str:
    tag = getattr(reference_elem, "tag", "")
    if isinstance(tag, str) and tag.startswith("{") and "}" in tag:
        ns = tag[1 : tag.index("}")]
        return f"{{{ns}}}{local}"
    return local


def unpack_epub(epub_path: Path | str, extract_dir: Path | str) -> Path:
    """Safely unpack an EPUB archive into extract_dir."""
    epub_path = Path(epub_path)
    extract_dir = Path(extract_dir)
    if extract_dir.exists():
        shutil.rmtree(extract_dir)
    extract_dir.mkdir(parents=True, exist_ok=True)
    root_resolved = extract_dir.resolve()
    with zipfile.ZipFile(epub_path, "r") as zf:
        for member in zf.infolist():
            target = (extract_dir / member.filename).resolve()
            if target != root_resolved and root_resolved not in target.parents:
                raise ValueError(f"Unsafe zip entry path: {member.filename}")
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(member, "r") as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst)
    return extract_dir


@contextmanager
def atomic_output(path: Path) -> Iterator[Path]:
    """Publish a complete file by replacing it from the same directory."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".sumiwataru-", suffix=".tmp", dir=path.parent)
    os.close(fd)
    temp = Path(name)
    try:
        yield temp
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def repack_epub(source_dir: Path | str, output_epub: Path | str) -> Path:
    """Repack EPUB adhering to OCF spec: uncompressed mimetype file first."""
    source_dir = Path(source_dir)
    output_epub = Path(output_epub)
    if source_dir.resolve() in output_epub.resolve().parents:
        raise ValueError("EPUB 输出位置须在解包目录之外。")
    mimetype_path = source_dir / "mimetype"
    with atomic_output(output_epub) as temp, zipfile.ZipFile(temp, "w") as zf:
        if mimetype_path.is_file():
            zf.write(mimetype_path, "mimetype", compress_type=zipfile.ZIP_STORED)
        else:
            zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        for file_path in sorted(source_dir.rglob("*")):
            if file_path.is_dir():
                continue
            rel = file_path.relative_to(source_dir).as_posix()
            if rel == "mimetype":
                continue
            zf.write(file_path, rel, compress_type=zipfile.ZIP_DEFLATED)
    return output_epub


def find_opf_path(extract_dir: Path | str) -> Path:
    extract_dir = Path(extract_dir)
    container_xml = extract_dir / "META-INF" / "container.xml"
    if not container_xml.is_file():
        raise FileNotFoundError(f"Missing META-INF/container.xml in {extract_dir}")
    tree = ET.parse(container_xml)
    root = tree.getroot()
    for elem in root.iter():
        if elem.tag.endswith("rootfile") and "full-path" in elem.attrib:
            return extract_dir / unquote(elem.attrib["full-path"])
    raise ValueError("Could not locate OPF rootfile in container.xml")


def get_book_metadata(opf_path: Path | str, extract_dir: Path | str | None = None) -> BookMetadata:
    """Extract title, author, language, and cover image path from an OPF file."""
    opf_path = Path(opf_path)
    opf_dir = opf_path.parent
    raw_bytes = opf_path.read_bytes()
    root = etree.fromstring(raw_bytes)

    titles: list[str] = []
    creators: list[str] = []
    languages: list[str] = []
    cover_id: str | None = None
    manifest_items: list[tuple[str, str, str, str]] = []  # (id, href, media_type, properties)

    for elem in root.iter():
        lname = _local_name(elem)
        if not lname:
            continue  # comments / processing instructions have no element tag
        text = "".join(elem.itertext()).strip()
        if lname == "title" and text:
            titles.append(text)
        elif lname == "creator" and text:
            creators.append(text)
        elif lname == "language" and text:
            languages.append(text)
        elif lname == "meta":
            if (elem.attrib.get("name") or "").lower() == "cover" and elem.attrib.get("content"):
                cover_id = elem.attrib["content"].strip()
        elif lname == "item" and "href" in elem.attrib:
            manifest_items.append(
                (
                    elem.attrib.get("id", ""),
                    elem.attrib.get("href", ""),
                    elem.attrib.get("media-type", ""),
                    elem.attrib.get("properties", ""),
                )
            )

    cover_href: str | None = None
    for item_id, href, media_type, props in manifest_items:
        if "cover-image" in props.split():
            cover_href = href
            break
    if cover_href is None and cover_id:
        for item_id, href, media_type, _ in manifest_items:
            if item_id == cover_id:
                cover_href = href
                break
    if cover_href is None:
        for item_id, href, media_type, _ in manifest_items:
            if media_type.startswith("image/") and ("cover" in item_id.lower() or "cover" in href.lower()):
                cover_href = href
                break

    cover_path: Path | None = None
    if cover_href:
        candidate = (opf_dir / posixpath.normpath(unquote(cover_href))).resolve()
        if candidate.is_file():
            cover_path = candidate
        elif extract_dir is not None:
            alt = (Path(extract_dir) / posixpath.normpath(unquote(cover_href))).resolve()
            if alt.is_file():
                cover_path = alt

    return BookMetadata(
        title=titles[0] if titles else opf_path.stem,
        author=", ".join(dict.fromkeys(creators)),
        language=languages[0] if languages else "ja",
        cover_path=cover_path,
    )


def get_spine_html_paths(extract_dir: Path | str) -> tuple[Path, list[tuple[str, Path]]]:
    """Return (opf_path, [(href_relative_to_opf, absolute_path), ...]) in reading order."""
    extract_dir = Path(extract_dir)
    opf_path = find_opf_path(extract_dir)
    opf_dir = opf_path.parent
    tree = ET.parse(opf_path)
    root = tree.getroot()

    manifest: dict[str, tuple[str, str]] = {}
    for elem in root.iter():
        if _local_name(elem) == "item" and "id" in elem.attrib and "href" in elem.attrib:
            manifest[elem.attrib["id"]] = (
                elem.attrib["href"],
                elem.attrib.get("media-type", ""),
            )

    spine_items: list[tuple[str, Path]] = []
    for elem in root.iter():
        if _local_name(elem) == "itemref" and "idref" in elem.attrib:
            idref = elem.attrib["idref"]
            if idref not in manifest:
                continue
            href, media_type = manifest[idref]
            if "html" in media_type or href.lower().endswith((".xhtml", ".html", ".htm")):
                norm_href = posixpath.normpath(unquote(href))
                abs_path = (opf_dir / norm_href).resolve()
                if abs_path.is_file():
                    spine_items.append((norm_href, abs_path))

    return opf_path, spine_items


def _remove_element_keep_tail(el: Any) -> None:
    parent = el.getparent()
    if parent is None:
        return
    tail = el.tail or ""
    if tail:
        prev = el.getprevious()
        if prev is not None:
            prev.tail = (prev.tail or "") + tail
        else:
            parent.text = (parent.text or "") + tail
    parent.remove(el)


def _unwrap_element_keep_text_and_tail(el: Any) -> None:
    parent = el.getparent()
    if parent is None:
        return
    idx = parent.index(el)
    prev = el.getprevious()

    if el.text:
        if prev is not None:
            prev.tail = (prev.tail or "") + el.text
        else:
            parent.text = (parent.text or "") + el.text

    children = list(el)
    for offset, child in enumerate(children):
        parent.insert(idx + offset, child)

    if el.tail:
        if children:
            last_child = children[-1]
            last_child.tail = (last_child.tail or "") + el.tail
        elif prev is not None:
            prev.tail = (prev.tail or "") + el.tail
        else:
            parent.text = (parent.text or "") + el.tail

    parent.remove(el)


def _strip_furigana_lxml(root_tag: Any) -> None:
    """Remove <rt> and <rp> annotations and unwrap <ruby>/<rb> while keeping base text."""
    for target_name in ("rt", "rp"):
        for el in [e for e in root_tag.iter() if _local_name(e) == target_name]:
            _remove_element_keep_tail(el)
    for target_name in ("rb", "ruby"):
        # Unwrap deepest-first in case of nested markup
        for el in reversed([e for e in root_tag.iter() if _local_name(e) == target_name]):
            _unwrap_element_keep_text_and_tail(el)


def _has_nested_block(tag: Any) -> bool:
    for child in tag.iter():
        if child is not tag and _local_name(child) in BLOCK_TAG_SET:
            return True
    return False


def _extract_block_text(tag: Any, strip_furigana: bool = True) -> str:
    """Extract readable text from an element, turning <br> into newline and ignoring <rt>/<rp>."""
    parts: list[str] = []

    def _clean_chunk(s: str | None) -> str:
        if not s:
            return ""
        return re.sub(r"[\r\n]+\s*", "", s)

    def _walk(node: Any) -> None:
        lname = _local_name(node)
        if not lname:
            # Comment or ProcessingInstruction: skip content, keep tail
            if node is not tag and node.tail:
                parts.append(_clean_chunk(node.tail))
            return
        if strip_furigana and lname in ("rt", "rp"):
            if node is not tag and node.tail:
                parts.append(_clean_chunk(node.tail))
            return
        if lname == "br":
            parts.append("\n")
            if node.text:
                parts.append(_clean_chunk(node.text))
            for child in node:
                _walk(child)
            if node is not tag and node.tail:
                parts.append(_clean_chunk(node.tail))
            return

        if node.text:
            parts.append(_clean_chunk(node.text))
        for child in node:
            _walk(child)
        if node is not tag and node.tail:
            parts.append(_clean_chunk(node.tail))

    _walk(tag)
    return "".join(parts).strip()


def _contains_only_media(tag: Any) -> bool:
    has_media = any(_local_name(ch) in MEDIA_TAG_SET for ch in tag.iter() if ch is not tag)
    if not has_media:
        return False
    return not _extract_block_text(tag, strip_furigana=True)


def _has_inline_markup(tag: Any, strip_furigana: bool = True) -> bool:
    check_set = set(INLINE_MARKUP_SET)
    if not strip_furigana:
        check_set.add("ruby")
    for ch in tag.iter():
        if ch is not tag and _local_name(ch) in check_set:
            return True
    return False


def _parse_xhtml_root(file_path: Path) -> tuple[Any, bool]:
    """Parse XHTML/HTML into (root_element, is_xml_mode)."""
    raw_bytes = file_path.read_bytes()
    try:
        parser = etree.XMLParser(recover=False, remove_blank_text=False, resolve_entities=False)
        root = etree.fromstring(raw_bytes, parser=parser)
        return root, True
    except etree.XMLSyntaxError:
        pass

    # Fallback to proper HTML parser with explicit UTF-8 encoding so void tags (<br>, <img>) stay valid
    try:
        html_parser = lxml_html.HTMLParser(encoding="utf-8")
        root = lxml_html.fromstring(raw_bytes, parser=html_parser)
        if root is not None and any(_local_name(e) == "body" for e in root.iter()):
            return root, False
    except Exception:
        pass

    parser = etree.XMLParser(recover=True, remove_blank_text=False, resolve_entities=False)
    root = etree.fromstring(raw_bytes, parser=parser)
    return root, True


def _find_first_by_local(root: Any, name: str) -> Any | None:
    if _local_name(root) == name:
        return root
    for elem in root.iter():
        if _local_name(elem) == name:
            return elem
    return None


def parse_chapter(
    index: int,
    href: str,
    file_path: Path | str,
    strip_furigana: bool = True,
) -> ChapterDoc:
    """Parse an EPUB XHTML/HTML chapter into ChapterDoc using lxml."""
    file_path = Path(file_path)
    root, is_xml = _parse_xhtml_root(file_path)
    # Attach lightweight serialization metadata directly via weak-free wrapper?
    # lxml Elements don't accept arbitrary Python attributes; store tree state via root.getroottree()
    body = _find_first_by_local(root, "body")

    title_el = _find_first_by_local(root, "title")
    doc_title = "".join(title_el.itertext()).strip() if title_el is not None else ""

    elements: list[Any] = []
    paragraphs: list[ParagraphItem] = []

    if body is not None:
        seq = 0
        pending_scene_break = False
        for tag in list(body.iter()):
            lname = _local_name(tag)
            if lname == "hr":
                if paragraphs:
                    pending_scene_break = True
                continue
            if lname not in BLOCK_TAG_SET:
                continue
            if _has_nested_block(tag) or _contains_only_media(tag):
                continue
            if strip_furigana:
                _strip_furigana_lxml(tag)
            has_inline = _has_inline_markup(tag, strip_furigana=strip_furigana)
            text = _extract_block_text(tag, strip_furigana=strip_furigana)
            if not text or bool(_SCENE_BREAK_RE.match(text)):
                if paragraphs:
                    pending_scene_break = True
                continue
            if not JP_CHAR_RE.search(text):
                continue
            seq += 1
            pid = f"P{seq:04d}"
            elements.append(tag)
            paragraphs.append(
                ParagraphItem(
                    pid=pid,
                    text=text,
                    tag_name=lname,
                    has_inline_markup=has_inline,
                    scene_break_before=pending_scene_break,
                )
            )
            pending_scene_break = False
            if not doc_title and lname in ("h1", "h2", "h3"):
                doc_title = text

    if not doc_title:
        for p in paragraphs:
            if p.tag_name in ("h1", "h2", "h3"):
                doc_title = p.text
                break
    if not doc_title:
        doc_title = Path(href).stem or f"Chapter {index}"

    # Remember whether file was parsed as XML via root's XML tree presence
    # (lxml html roots serialize cleanly with lxml_html.tostring, xml with etree.tostring)
    _ = is_xml
    return ChapterDoc(
        index=index,
        href=href,
        title=doc_title,
        file_path=file_path,
        soup=root,
        elements=elements,
        paragraphs=paragraphs,
    )


def _collect_top_level_media(tag: Any) -> list[Any]:
    """Collect top-level img/svg/image elements inside tag without duplicating nested children."""
    collected: list[Any] = []

    def _walk(node: Any) -> None:
        for child in list(node):
            lname = _local_name(child)
            if lname in MEDIA_TAG_SET:
                parent = child.getparent()
                if parent is not None:
                    parent.remove(child)
                child.tail = None
                collected.append(child)
            elif lname:
                _walk(child)

    _walk(tag)
    return collected


def _detect_whole_emphasis_wrapper(tag: Any) -> tuple[str, dict[str, str]] | None:
    """Detect if tag's entire non-media text is wrapped inside a single <em>/<strong>/<i>/<b>."""
    if (tag.text or "").strip():
        return None
    children = [ch for ch in tag if _local_name(ch)]
    if len(children) != 1:
        return None
    only = children[0]
    if (only.tail or "").strip():
        return None
    if _local_name(only) not in WRAPPER_EMPHASIS_SET:
        return None
    if any(_local_name(desc) in MEDIA_TAG_SET for desc in only.iter()):
        return None
    return only.tag, dict(only.attrib)


def _set_text_preserving_breaks(target_el: Any, text: str) -> None:
    if "\n" not in text:
        target_el.text = text
        return
    lines = text.split("\n")
    target_el.text = lines[0]
    br_tag = _qualify_tag(target_el, "br")
    for line in lines[1:]:
        br_el = target_el.makeelement(br_tag)
        br_el.tail = line
        target_el.append(br_el)


def apply_translations_to_chapter(
    chapter: ChapterDoc,
    translated_map: dict[str, str],
    bilingual: bool = False,
    target_lang: str = "zh-CN",
) -> None:
    """Write translated text back into chapter XHTML, preserving inline img/svg/br/em gracefully."""
    if chapter.soup is None or not chapter.elements:
        return

    for tag, para in zip(chapter.elements, chapter.paragraphs):
        zh_text = translated_map.get(para.pid)
        if not zh_text:
            continue

        wrapper_info = _detect_whole_emphasis_wrapper(tag)
        saved_media = _collect_top_level_media(tag)

        if bilingual:
            parent = tag.getparent()
            if parent is not None:
                orig_el = tag.makeelement(
                    tag.tag,
                    {
                        "class": "ln-orig-jp",
                        "style": "font-size: 0.85em; color: #666; margin-bottom: 0.15em;",
                    },
                )
                _set_text_preserving_breaks(orig_el, para.text)
                orig_el.tail = "\n"
                idx = parent.index(tag)
                parent.insert(idx, orig_el)

        saved_tail = tag.tail
        for child in list(tag):
            tag.remove(child)
        tag.text = None

        if wrapper_info is not None:
            w_tag, w_attrib = wrapper_info
            w_el = tag.makeelement(w_tag, w_attrib)
            _set_text_preserving_breaks(w_el, zh_text)
            tag.append(w_el)
        else:
            _set_text_preserving_breaks(tag, zh_text)

        for media_el in saved_media:
            tag.append(media_el)

        tag.tail = saved_tail

    html_tag = _find_first_by_local(chapter.soup, "html")
    if html_tag is not None:
        html_tag.attrib["lang"] = target_lang
        if XML_LANG_ATTR in html_tag.attrib or XHTML_NS in str(html_tag.tag):
            html_tag.attrib[XML_LANG_ATTR] = target_lang

    if isinstance(chapter.soup, lxml_html.HtmlElement):
        out_bytes = lxml_html.tostring(chapter.soup, encoding="utf-8", method="html")
        chapter.file_path.write_bytes(out_bytes)
    else:
        tree = chapter.soup.getroottree()
        has_xml_decl = bool(getattr(tree.docinfo, "xml_version", None))
        out_bytes = etree.tostring(
            tree,
            encoding="utf-8",
            xml_declaration=has_xml_decl or True,
        )
        chapter.file_path.write_bytes(out_bytes)


def convert_epub_to_horizontal(
    extract_dir: Path | str,
    opf_path: Path | str,
    target_lang: str = "zh-CN",
) -> None:
    """Convert Japanese vertical-rl EPUB layout to comfortable Chinese horizontal-tb layout."""
    extract_dir = Path(extract_dir)
    opf_path = Path(opf_path)

    opf_text = opf_path.read_text(encoding="utf-8", errors="replace")
    opf_text = re.sub(
        r'page-progression-direction\s*=\s*["\']rtl["\']',
        'page-progression-direction="ltr"',
        opf_text,
        flags=re.IGNORECASE,
    )
    opf_text = re.sub(
        r"<dc:language[^>]*>.*?</dc:language>",
        f"<dc:language>{target_lang}</dc:language>",
        opf_text,
        count=1,
        flags=re.IGNORECASE | re.DOTALL,
    )
    opf_path.write_text(opf_text, encoding="utf-8")

    override_css = (
        "\n/* Auto-patched by sumiwataru for Chinese horizontal reading */\n"
        "html, body {\n"
        "  writing-mode: horizontal-tb !important;\n"
        "  -webkit-writing-mode: horizontal-tb !important;\n"
        "  -epub-writing-mode: horizontal-tb !important;\n"
        "  line-height: 1.75;\n"
        "}\n"
        "p {\n"
        "  text-indent: 2em;\n"
        "  margin-top: 0.35em;\n"
        "  margin-bottom: 0.35em;\n"
        "}\n"
    )
    for css_path in extract_dir.rglob("*.css"):
        css = css_path.read_text(encoding="utf-8", errors="replace")
        css = re.sub(r"vertical-rl|tb-rl", "horizontal-tb", css, flags=re.IGNORECASE)
        if (
            "Auto-patched by sumiwataru" not in css
            and "Auto-patched by ShioriFlow" not in css
            and "Auto-patched by ln-epub-translator" not in css
        ):
            css += override_css
        css_path.write_text(css, encoding="utf-8")

    # Also update inline <style> blocks inside XHTML/HTML if they specify vertical-rl
    for html_path in extract_dir.rglob("*"):
        if html_path.suffix.lower() not in (".xhtml", ".html", ".htm"):
            continue
        raw = html_path.read_text(encoding="utf-8", errors="replace")
        if "vertical-rl" in raw.lower() or "tb-rl" in raw.lower():
            patched = re.sub(
                r"(<style\b[^>]*>)(.*?)(</style>)",
                lambda m: m.group(1)
                + re.sub(r"vertical-rl|tb-rl", "horizontal-tb", m.group(2), flags=re.IGNORECASE)
                + m.group(3),
                raw,
                flags=re.IGNORECASE | re.DOTALL,
            )
            if patched != raw:
                html_path.write_text(patched, encoding="utf-8")


def _is_dialogue_paragraph(text: str) -> bool:
    stripped = (text or "").strip()
    return stripped.startswith(("「", "『", "“", "（"))


def chunk_paragraphs(
    paragraphs: Iterable[ParagraphItem],
    max_chars: int = 1200,
    max_paragraphs: int | None = None,
) -> list[list[ParagraphItem]]:
    """Group paragraphs into bounded chunks by chars and paragraph count, preferring clean scene breaks."""
    chunks: list[list[ParagraphItem]] = []
    current: list[ParagraphItem] = []
    cur_len = 0
    if max_paragraphs is None or int(max_paragraphs) <= 0:
        # Auto-cap dialogue-heavy bursts (~25 paras at 1200 chars, ~33 at 1600) while preserving large-chunk callers.
        para_limit = max(22, int(max_chars) // 48)
    else:
        para_limit = max(1, int(max_paragraphs))
    soft_chars = int(max_chars * 0.72)
    soft_paras = max(1, int(para_limit * 0.72))
    scene_min_chars = min(200, int(max_chars * 0.25))
    scene_min_paras = min(4, para_limit)

    for p in paragraphs:
        p_len = len(p.text)
        exceeds_chars = bool(current) and (cur_len + p_len > max_chars)
        exceeds_paras = bool(current) and (len(current) >= para_limit)

        at_soft_boundary = False
        if current and not exceeds_chars and not exceeds_paras:
            is_heading = p.tag_name in ("h1", "h2", "h3", "h4", "h5", "h6")
            is_explicit_break = bool(getattr(p, "scene_break_before", False)) or bool(
                _SCENE_BREAK_RE.match((p.text or "").strip())
            )
            if (is_heading or is_explicit_break) and (
                cur_len >= scene_min_chars or len(current) >= scene_min_paras
            ):
                at_soft_boundary = True
            else:
                reached_soft = (cur_len >= soft_chars) or (len(current) >= soft_paras)
                if reached_soft:
                    prev_dialogue = _is_dialogue_paragraph(current[-1].text)
                    cur_dialogue = _is_dialogue_paragraph(p.text)
                    if prev_dialogue and not cur_dialogue:
                        at_soft_boundary = True

        if exceeds_chars or exceeds_paras or at_soft_boundary:
            chunks.append(current)
            current = [p]
            cur_len = p_len
        else:
            current.append(p)
            cur_len += p_len

    if current:
        chunks.append(current)
    return chunks


# ---------------------------------------------------------------------------
# Whole-Book TXT Support
# ---------------------------------------------------------------------------

def _read_text_auto_encoding(txt_path: Path) -> str:
    raw = txt_path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp932", "shift_jis", "utf-16", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _split_large_section_by_size(
    title_prefix: str,
    lines: list[tuple[str, str, bool]],
    target_chars: int = 8000,
) -> list[tuple[str, list[tuple[str, str, bool]]]]:
    if sum(len(t) for _, t, _ in lines) <= target_chars * 1.6:
        return [(title_prefix, lines)]
    sections: list[tuple[str, list[tuple[str, str, bool]]]] = []
    buf: list[tuple[str, str, bool]] = []
    acc = 0
    part = 1
    for tag, line, scene_break in lines:
        if buf and acc + len(line) > target_chars:
            sections.append((f"{title_prefix} ({part})", buf))
            part += 1
            buf = []
            acc = 0
        buf.append((tag, line, scene_break))
        acc += len(line)
    if buf:
        suffix = f" ({part})" if part > 1 else ""
        sections.append((f"{title_prefix}{suffix}", buf))
    return sections


def parse_txt_book(txt_path: Path | str, work_dir: Path | str | None = None) -> list[ChapterDoc]:
    """Split a whole JP/CN/EN plain-text novel into ChapterDoc objects by chapter headings or size."""
    txt_path = Path(txt_path)
    content = _read_text_auto_encoding(txt_path)
    raw_lines = content.splitlines()

    raw_sections: list[tuple[str, list[tuple[str, str, bool]]]] = []
    cur_title = txt_path.stem or "Chapter 1"
    cur_lines: list[tuple[str, str, bool]] = []
    saw_heading = False
    blank_run = 0

    for raw_line in raw_lines:
        stripped = raw_line.strip()
        if not stripped:
            blank_run += 1
            continue
        if len(stripped) <= 80 and TXT_CHAPTER_HEADING_RE.match(stripped):
            if cur_lines:
                raw_sections.append((cur_title, cur_lines))
            cur_title = stripped
            cur_lines = [("h1", stripped, False)]
            saw_heading = True
            blank_run = 0
        else:
            scene_break = bool(cur_lines) and blank_run >= 2
            cur_lines.append(("p", stripped, scene_break))
            blank_run = 0

    if cur_lines:
        raw_sections.append((cur_title, cur_lines))

    # If no headings matched (or a section is enormous), split into manageable size chunks
    final_sections: list[tuple[str, list[tuple[str, str, bool]]]] = []
    if not saw_heading:
        for sec_title, sec_lines in raw_sections:
            final_sections.extend(_split_large_section_by_size(sec_title, sec_lines, target_chars=7500))
    else:
        for sec_title, sec_lines in raw_sections:
            if sum(len(t) for _, t, _ in sec_lines) > 28000:
                final_sections.extend(_split_large_section_by_size(sec_title, sec_lines, target_chars=12000))
            else:
                final_sections.append((sec_title, sec_lines))

    txt_dir: Path | None = None
    if work_dir is not None:
        txt_dir = Path(work_dir) / "txt_chapters"
        txt_dir.mkdir(parents=True, exist_ok=True)

    chapters: list[ChapterDoc] = []
    for idx, (sec_title, sec_lines) in enumerate(final_sections, 1):
        href = f"txt_chapter_{idx:04d}.txt"
        ch_file = (txt_dir / href) if txt_dir is not None else txt_path
        if txt_dir is not None:
            ch_file.write_text("\n".join(text for _, text, _ in sec_lines) + "\n", encoding="utf-8")

        paragraphs: list[ParagraphItem] = []
        for seq, (tag_name, line_text, scene_break) in enumerate(sec_lines, 1):
            paragraphs.append(
                ParagraphItem(
                    pid=f"P{seq:04d}",
                    text=line_text,
                    tag_name=tag_name,
                    has_inline_markup=False,
                    scene_break_before=scene_break,
                )
            )

        chapters.append(
            ChapterDoc(
                index=idx,
                href=href,
                title=sec_title,
                file_path=ch_file,
                soup=None,
                elements=[],
                paragraphs=paragraphs,
            )
        )
    return chapters


def export_txt_book(
    chapters: Iterable[ChapterDoc],
    final_maps: dict[Any, dict[str, str]],
    output_txt: Path | str,
    bilingual: bool = False,
) -> Path:
    """Export translated ChapterDoc items and paragraph maps into a UTF-8 TXT novel."""
    output_txt = Path(output_txt)
    output_txt.parent.mkdir(parents=True, exist_ok=True)

    blocks: list[str] = []
    for ch in chapters:
        ch_map = final_maps.get(ch.href) or final_maps.get(ch.index) or {}
        ch_lines: list[str] = []
        has_heading_para = bool(ch.paragraphs and ch.paragraphs[0].tag_name in ("h1", "h2", "h3"))
        if ch.title and not has_heading_para:
            ch_lines.append(ch.title)

        for para in ch.paragraphs:
            zh = (ch_map.get(para.pid) or "").strip()
            if bilingual:
                ch_lines.append(para.text)
                if zh:
                    ch_lines.append(zh)
            else:
                ch_lines.append(zh or para.text)

        if ch_lines:
            blocks.append("\n\n".join(ch_lines))

    with atomic_output(output_txt) as temp:
        temp.write_text("\n\n\n".join(blocks) + "\n", encoding="utf-8")
    return output_txt
