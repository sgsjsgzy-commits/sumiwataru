"""Tests for EPUB/TXT reading, ruby stripping, translation writeback, horizontal conversion, and repacking."""

from __future__ import annotations

import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path

from lxml import etree

from sumiwataru.epub_io import (
    apply_translations_to_chapter,
    chunk_paragraphs,
    convert_epub_to_horizontal,
    export_txt_book,
    find_opf_path,
    get_book_metadata,
    get_spine_html_paths,
    parse_chapter,
    parse_txt_book,
    repack_epub,
    unpack_epub,
)


def create_synthetic_jp_epub(
    epub_path: Path,
    *,
    title: str = "異世界転生と星屑の剣",
    author: str = "星野アキラ",
    language: str = "ja",
    rtl: bool = True,
) -> Path:
    """Build a realistic vertical-rl Japanese EPUB archive with ruby, inline img/em/br, CSS, and cover."""
    src_dir = epub_path.parent / (epub_path.stem + "_src")
    if src_dir.exists():
        shutil.rmtree(src_dir)
    (src_dir / "META-INF").mkdir(parents=True)
    (src_dir / "OEBPS" / "Text").mkdir(parents=True)
    (src_dir / "OEBPS" / "Styles").mkdir(parents=True)
    (src_dir / "OEBPS" / "Images").mkdir(parents=True)

    (src_dir / "mimetype").write_bytes(b"application/epub+zip")
    (src_dir / "META-INF" / "container.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n",
        encoding="utf-8",
    )

    # Minimal 1x1 PNG bytes for cover + inline illustration
    png_1x1 = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?"
        b"\x03\x00\x08\xfc\x02\xfe\xa7\x9a\xa0\xa0\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    (src_dir / "OEBPS" / "Images" / "cover.png").write_bytes(png_1x1)
    (src_dir / "OEBPS" / "Images" / "sword.png").write_bytes(png_1x1)

    (src_dir / "OEBPS" / "Styles" / "vertical.css").write_text(
        "html, body {\n"
        "  writing-mode: vertical-rl;\n"
        "  -webkit-writing-mode: vertical-rl;\n"
        "  -epub-writing-mode: tb-rl;\n"
        "}\n",
        encoding="utf-8",
    )

    spine_dir_attr = ' page-progression-direction="rtl"' if rtl else ""
    (src_dir / "OEBPS" / "content.opf").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="BookId">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f"    <dc:title>{title}</dc:title>\n"
        f"    <dc:creator>{author}</dc:creator>\n"
        f"    <dc:language>{language}</dc:language>\n"
        '    <meta name="cover" content="cover-img"/>\n'
        "  </metadata>\n"
        "  <manifest>\n"
        '    <item id="css" href="Styles/vertical.css" media-type="text/css"/>\n'
        '    <item id="cover-img" href="Images/cover.png" media-type="image/png" properties="cover-image"/>\n'
        '    <item id="sword-img" href="Images/sword.png" media-type="image/png"/>\n'
        '    <item id="ch1" href="Text/chapter01.xhtml" media-type="application/xhtml+xml"/>\n'
        '    <item id="ch2" href="Text/chapter02.xhtml" media-type="application/xhtml+xml"/>\n'
        "  </manifest>\n"
        f"  <spine{spine_dir_attr}>\n"
        '    <itemref idref="ch1"/>\n'
        '    <itemref idref="ch2"/>\n'
        "  </spine>\n"
        "</package>\n",
        encoding="utf-8",
    )

    (src_dir / "OEBPS" / "Text" / "chapter01.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ja" lang="ja">\n'
        "<head>\n"
        "  <title>第一章 星屑の覚醒</title>\n"
        '  <link rel="stylesheet" type="text/css" href="../Styles/vertical.css"/>\n'
        "  <style type=\"text/css\">body { writing-mode: vertical-rl; }</style>\n"
        "</head>\n"
        "<body>\n"
        "  <h1>第一章　<ruby>星屑<rt>ほしくず</rt></ruby>の<ruby>覚醒<rt>かくせい</rt></ruby></h1>\n"
        "  <p>「待って、それは『<ruby>蒼穹<rt>そうきゅう</rt></ruby>の剣』なの！？」と<ruby>莉乃<rt>りの</rt></ruby>が叫んだ。</p>\n"
        '  <p><em>（まさか、本当に目覚めるなんて……）</em></p>\n'
        '  <p>彼女は光の剣を掲げた。<img src="../Images/sword.png" alt="sword"/>静寂が広場を包む。</p>\n'
        '  <p><img src="../Images/cover.png" alt="only-img"/></p>\n'
        "  <p>一行目。<br/>二行目。</p>\n"
        "</body>\n"
        "</html>\n",
        encoding="utf-8",
    )

    (src_dir / "OEBPS" / "Text" / "chapter02.xhtml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ja" lang="ja">\n'
        "<head>\n"
        "  <title>第二章 夜明けの旅立ち</title>\n"
        '  <link rel="stylesheet" type="text/css" href="../Styles/vertical.css"/>\n'
        "</head>\n"
        "<body>\n"
        "  <h2>第二章　夜明けの旅立ち</h2>\n"
        "  <p>東の空が白み始めた頃、二人は王都の門をくぐった。</p>\n"
        "</body>\n"
        "</html>\n",
        encoding="utf-8",
    )

    repack_epub(src_dir, epub_path)
    shutil.rmtree(src_dir)
    return epub_path


class TestEpubAndTxtIO(unittest.TestCase):
    def test_epub_unpack_parse_ruby_writeback_horizontal_and_repack(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_epub = create_synthetic_jp_epub(tmp_path / "sample_rtl.epub")
            extract_dir = tmp_path / "extracted"
            unpack_epub(src_epub, extract_dir)

            opf_path = find_opf_path(extract_dir)
            self.assertEqual(opf_path.name, "content.opf")

            meta = get_book_metadata(opf_path, extract_dir)
            self.assertEqual(meta.title, "異世界転生と星屑の剣")
            self.assertEqual(meta.author, "星野アキラ")
            self.assertEqual(meta.language, "ja")
            self.assertIsNotNone(meta.cover_path)
            self.assertTrue(meta.cover_path.is_file())

            _, spine_items = get_spine_html_paths(extract_dir)
            self.assertEqual(len(spine_items), 2)
            self.assertEqual(spine_items[0][0], "Text/chapter01.xhtml")
            self.assertEqual(spine_items[1][0], "Text/chapter02.xhtml")

            # Parse with furigana stripping
            ch1 = parse_chapter(1, spine_items[0][0], spine_items[0][1], strip_furigana=True)
            self.assertEqual(ch1.title, "第一章 星屑の覚醒")
            # Image-only paragraph must be skipped, keeping 5 JP text paragraphs
            self.assertEqual(len(ch1.paragraphs), 5)
            self.assertEqual(ch1.paragraphs[0].text, "第一章　星屑の覚醒")
            self.assertIn("『蒼穹の剣』", ch1.paragraphs[1].text)
            self.assertIn("莉乃が叫んだ", ch1.paragraphs[1].text)
            self.assertNotIn("ほしくず", ch1.paragraphs[0].text)
            self.assertNotIn("りの", ch1.paragraphs[1].text)
            self.assertTrue(ch1.paragraphs[2].has_inline_markup)  # <em>
            self.assertTrue(ch1.paragraphs[3].has_inline_markup)  # <img>
            self.assertEqual(ch1.paragraphs[4].text, "一行目。\n二行目。")

            # Parse without furigana stripping keeps <rt> out of pure ruby? Actually _extract_block_text keeps rt when strip_furigana=False
            ch1_keep = parse_chapter(1, spine_items[0][0], spine_items[0][1], strip_furigana=False)
            self.assertIn("ほしくず", ch1_keep.paragraphs[0].text)

            # Chunking respects max_chars
            chunks = chunk_paragraphs(ch1.paragraphs, max_chars=25)
            self.assertGreaterEqual(len(chunks), 2)
            self.assertEqual([p.pid for c in chunks for p in c], [p.pid for p in ch1.paragraphs])

            # Writeback in bilingual mode preserving <em>, <img>, <br/>
            translations = {
                "P0001": "第一章 星尘的觉醒",
                "P0002": "“等等，那是《苍穹之剑》吗！？”莉乃喊道。",
                "P0003": "没想到，竟真的苏醒了……",
                "P0004": "她举起了光之剑。静寂笼罩着广场。",
                "P0005": "第一行。\n第二行。",
            }
            apply_translations_to_chapter(ch1, translations, bilingual=True, target_lang="zh-CN")

            written_xml = etree.fromstring(spine_items[0][1].read_bytes())
            ns = {"x": "http://www.w3.org/1999/xhtml"}
            self.assertEqual(written_xml.attrib.get("lang"), "zh-CN")
            orig_nodes = written_xml.xpath("//x:*[@class='ln-orig-jp']", namespaces=ns)
            self.assertEqual(len(orig_nodes), 5)

            # <em> wrapper preserved on P0003
            em_texts = ["".join(el.itertext()) for el in written_xml.xpath("//x:em", namespaces=ns)]
            self.assertIn("没想到，竟真的苏醒了……", em_texts)

            # Inline <img> preserved on P0004 and image-only <p> untouched
            imgs = written_xml.xpath("//x:img", namespaces=ns)
            self.assertEqual(len(imgs), 2)
            srcs = [img.attrib.get("src") for img in imgs]
            self.assertIn("../Images/sword.png", srcs)
            self.assertIn("../Images/cover.png", srcs)

            # <br/> preserved for newline translation in P0005
            brs = written_xml.xpath("//x:p/x:br", namespaces=ns)
            self.assertGreaterEqual(len(brs), 1)

            # Horizontal conversion (OPF rtl -> ltr, dc:language -> zh-CN, CSS vertical-rl -> horizontal-tb)
            convert_epub_to_horizontal(extract_dir, opf_path, target_lang="zh-CN")
            opf_after = opf_path.read_text(encoding="utf-8")
            self.assertIn('page-progression-direction="ltr"', opf_after)
            self.assertNotIn('page-progression-direction="rtl"', opf_after)
            self.assertIn("<dc:language>zh-CN</dc:language>", opf_after)

            css_after = (extract_dir / "OEBPS" / "Styles" / "vertical.css").read_text(encoding="utf-8")
            self.assertNotIn("vertical-rl", css_after)
            self.assertNotIn("tb-rl", css_after)
            self.assertIn("horizontal-tb", css_after)

            ch1_raw_after = spine_items[0][1].read_text(encoding="utf-8")
            self.assertNotIn("vertical-rl", ch1_raw_after)
            self.assertIn("horizontal-tb", ch1_raw_after)

            # Repack EPUB and verify OCF spec: mimetype MUST be first and ZIP_STORED
            out_epub = tmp_path / "out_horizontal.epub"
            repack_epub(extract_dir, out_epub)
            self.assertTrue(out_epub.is_file())
            with zipfile.ZipFile(out_epub, "r") as zf:
                infos = zf.infolist()
                self.assertGreater(len(infos), 3)
                self.assertEqual(infos[0].filename, "mimetype")
                self.assertEqual(infos[0].compress_type, zipfile.ZIP_STORED)
                self.assertEqual(zf.read("mimetype"), b"application/epub+zip")
                for info in infos[1:]:
                    self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)

    def test_txt_book_split_and_bilingual_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            txt_path = tmp_path / "novel.txt"
            txt_path.write_text(
                "プロローグ　始まりの鐘\n"
                "風が吹いていた。\n"
                "「行くよ」と彼は言った。\n\n"
                "第1章　王都への道\n"
                "長い石畳が続いている。\n"
                "馬車がゆっくりと進んだ。\n",
                encoding="utf-8",
            )

            work_dir = tmp_path / "work"
            chapters = parse_txt_book(txt_path, work_dir=work_dir)
            self.assertEqual(len(chapters), 2)
            self.assertEqual(chapters[0].title, "プロローグ　始まりの鐘")
            self.assertEqual(chapters[1].title, "第1章　王都への道")
            self.assertEqual(chapters[0].paragraphs[0].tag_name, "h1")
            self.assertEqual(len(chapters[0].paragraphs), 3)
            self.assertEqual(len(chapters[1].paragraphs), 3)

            final_maps = {
                chapters[0].href: {
                    "P0001": "序章 起始之钟",
                    "P0002": "微风轻拂而过。",
                    "P0003": "“走吧。”他说道。",
                },
                chapters[1].href: {
                    "P0001": "第1章 通往王都之路",
                    "P0002": "长长的石板路向前延伸。",
                    "P0003": "马车缓缓前行。",
                },
            }

            out_mono = tmp_path / "out_cn.txt"
            export_txt_book(chapters, final_maps, out_mono, bilingual=False)
            mono_text = out_mono.read_text(encoding="utf-8")
            self.assertIn("序章 起始之钟", mono_text)
            self.assertIn("“走吧。”他说道。", mono_text)
            self.assertNotIn("風が吹いていた。", mono_text)

            out_bi = tmp_path / "out_bi.txt"
            export_txt_book(chapters, final_maps, out_bi, bilingual=True)
            bi_text = out_bi.read_text(encoding="utf-8")
            self.assertIn("風が吹いていた。", bi_text)
            self.assertIn("微风轻拂而过。", bi_text)
            self.assertIn("第1章 通往王都之路", bi_text)

    def test_txt_book_without_headings_splits_by_size(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            txt_path = tmp_path / "no_headings.txt"
            # Generate >15000 chars so _split_large_section_by_size splits into >=2 sections
            lines = [f"これはテスト用の長い段落番号{i:04d}であり、章区切りの挙動を確認します。" * 3 for i in range(180)]
            txt_path.write_text("\n".join(lines), encoding="utf-8")

            chapters = parse_txt_book(txt_path, work_dir=tmp_path / "work")
            self.assertGreaterEqual(len(chapters), 2)
            self.assertTrue(all(ch.paragraphs for ch in chapters))


if __name__ == "__main__":
    unittest.main()
