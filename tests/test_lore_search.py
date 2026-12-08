"""Tests for LoreSearcher across mocked Bangumi/Wikipedia/Moegirl/Bing/DDG, live cache, and error resilience."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import requests

from sumiwataru.lore_search import LoreSearcher
from sumiwataru.state import WorkState


class _FakeResponse:
    def __init__(self, *, json_data: Any = None, text: str = "", status_code: int = 200) -> None:
        self._json_data = json_data
        self.text = text
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self) -> Any:
        return self._json_data


class _FakeLLMClient:
    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply
        self.calls: list[dict[str, Any]] = []

    def chat_json(self, *, model: str, system_prompt: str, user_prompt: str, temperature: float = 0.1) -> dict[str, Any]:
        self.calls.append(
            {
                "model": model,
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "temperature": temperature,
            }
        )
        return dict(self.reply)


class TestLoreSearch(unittest.TestCase):
    def test_bangumi_wikipedia_moegirl_bing_ddg_and_live_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work_dir = Path(tmp) / "work"
            state = WorkState(work_dir)
            state.upsert_character("エミリア", zh_name="艾米莉亚_AI猜测", source="ai", confidence="uncertain")
            state.upsert_character("レム", zh_name="人工锁定蕾姆", source="user", locked=True)
            state.upsert_term("アストラル・ブレイド", zh_name="星界刀_AI猜测", category="item", source="ai", confidence="uncertain")
            state.upsert_term("完全オリジナル呪文", zh_name="完全原创咒文", category="magic", source="ai", confidence="uncertain")

            def fake_get(url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> _FakeResponse:
                params = params or {}
                if "api.bgm.tv/search/subject/" in url:
                    return _FakeResponse(
                        json_data={
                            "list": [
                                {
                                    "id": 999,
                                    "name": "Re:ゼロから始める異世界生活",
                                    "name_cn": "Re：从零开始的异世界生活",
                                    "url": "https://bgm.tv/subject/999",
                                    "summary": "轻小说作品",
                                }
                            ]
                        }
                    )
                if "api.bgm.tv/v0/subjects/999/characters" in url:
                    return _FakeResponse(
                        json_data=[
                            {
                                "id": 101,
                                "name": "エミリア",
                                "name_cn": "爱蜜莉雅",
                                "relation": "主角",
                                "url": "https://bgm.tv/character/101",
                            }
                        ]
                    )
                if "ja.wikipedia.org/w/api.php" in url:
                    if params.get("action") == "opensearch":
                        return _FakeResponse(json_data=["", [], [], []])
                    return _FakeResponse(json_data={"query": {"pages": {}}})
                if "zh.wikipedia.org/w/api.php" in url:
                    if params.get("action") == "opensearch":
                        q = params.get("search", "")
                        if "アストラル" in q:
                            return _FakeResponse(
                                json_data=[
                                    q,
                                    ["星辰之刃"],
                                    [""],
                                    ["https://zh.wikipedia.org/wiki/%E6%98%9F%E8%BE%B0%E4%B9%8B%E5%88%83"],
                                ]
                            )
                        return _FakeResponse(json_data=[q, [], [], []])
                    if params.get("prop") == "extracts":
                        return _FakeResponse(
                            json_data={
                                "query": {
                                    "pages": {
                                        "1": {
                                            "title": "星辰之刃",
                                            "extract": "星辰之刃（日语：アストラル・ブレイド）是作品中的传说武装。",
                                        }
                                    }
                                }
                            }
                        )
                    return _FakeResponse(json_data={"query": {"search": []}})
                if "zh.moegirl.org.cn/api.php" in url:
                    if params.get("action") == "opensearch":
                        q = params.get("search", "")
                        if "エミリア" in q:
                            return _FakeResponse(
                                json_data=[q, ["爱蜜莉雅"], [""], ["https://zh.moegirl.org.cn/%E7%88%B1%E8%9C%9C%E8%8E%89%E9%9B%85"]]
                            )
                        return _FakeResponse(json_data=[q, [], [], []])
                    if params.get("prop") == "extracts":
                        return _FakeResponse(
                            json_data={
                                "query": {
                                    "pages": {
                                        "1": {
                                            "title": "爱蜜莉雅",
                                            "extract": "爱蜜莉雅（日语：エミリア）是Re：从零开始的异世界生活女主角。",
                                        }
                                    }
                                }
                            }
                        )
                    return _FakeResponse(json_data={"query": {"search": []}})
                if "bing.com/search" in url:
                    return _FakeResponse(text="<html><body><ul></ul></body></html>")
                if "duckduckgo.com/html" in url:
                    return _FakeResponse(text="<html><body></body></html>")
                return _FakeResponse(json_data={})

            def fake_post(url: str, json: dict[str, Any] | None = None, timeout: float | None = None) -> _FakeResponse:
                return _FakeResponse(json_data={"data": []})

            searcher = LoreSearcher(search_cfg={"enabled": True, "timeout_sec": 3}, state=state)
            try:
                with (
                    patch.object(searcher.session, "get", side_effect=fake_get),
                    patch.object(searcher.session, "post", side_effect=fake_post),
                ):
                    results = searcher.batch_lookup_glossary(
                        state,
                        book_title="Re:ゼロから始める異世界生活",
                        max_workers=4,
                    )

                # Official match overrides AI guess, while locked entry stays untouched
                self.assertIn("エミリア", results)
                self.assertEqual(results["エミリア"].status, "official_found")
                self.assertEqual(results["エミリア"].zh_name, "爱蜜莉雅")
                self.assertEqual(state.glossary["characters"]["エミリア"]["zh_name"], "爱蜜莉雅")
                self.assertEqual(state.glossary["characters"]["エミリア"]["source"], "official_web")

                # Locked character was NOT queried or overwritten
                self.assertNotIn("レム", results)
                self.assertEqual(state.glossary["characters"]["レム"]["zh_name"], "人工锁定蕾姆")

                # Wikipedia match overrides AI item guess
                self.assertEqual(results["アストラル・ブレイド"].status, "official_found")
                self.assertEqual(results["アストラル・ブレイド"].zh_name, "星辰之刃")
                self.assertEqual(state.glossary["terms"]["アストラル・ブレイド"]["zh_name"], "星辰之刃")

                # Unknown term returns not_found cleanly, keeping AI placeholder in glossary
                self.assertEqual(results["完全オリジナル呪文"].status, "not_found")
                self.assertEqual(state.glossary["terms"]["完全オリジナル呪文"]["zh_name"], "完全原创咒文")

                # Live cache file exists on disk and serves cached results without HTTP requests
                self.assertTrue((work_dir / "lore_cache.json").is_file())
                cache_json = json.loads((work_dir / "lore_cache.json").read_text(encoding="utf-8"))
                self.assertIn("エミリア", cache_json)

                with patch.object(searcher.session, "get", side_effect=AssertionError("Should hit cache")):
                    cached_hit = searcher.search_term("エミリア", category="character", book_title="Re:ゼロから始める異世界生活")
                    self.assertEqual(cached_hit.status, "cached")
                    self.assertEqual(cached_hit.zh_name, "爱蜜莉雅")

                    cached_miss = searcher.search_term("完全オリジナル呪文", category="magic", book_title="Re:ゼロから始める異世界生活")
                    self.assertEqual(cached_miss.status, "not_found")
            finally:
                searcher.close()

    def test_bing_ddg_fallback_and_llm_disambiguation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = WorkState(Path(tmp) / "work")
            fake_llm = _FakeLLMClient(
                {
                    "found": True,
                    "zh_name": "苍穹圣剑",
                    "source_url": "https://example.com/wiki",
                    "reason": "匹配作品官方译名",
                }
            )
            searcher = LoreSearcher(
                search_cfg={"enabled": True, "sources": ["bing", "ddg"]},
                llm_client=fake_llm,
                lore_model="mock-lore",
                state=state,
            )
            bing_html = (
                "<html><body><ol>"
                '<li class="b_algo"><h2><a href="https://example.com/wiki">苍穹圣剑官方设定</a></h2>'
                '<div class="b_caption"><p>ソラノツルギ中文译名：苍穹圣剑。</p></div></li>'
                "</ol></body></html>"
            )
            ddg_html = (
                "<html><body>"
                '<div class="result"><a class="result__a" href="https://duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fddg">测试标题</a>'
                '<a class="result__snippet">ソラノツルギ（中文：苍穹圣剑）</a></div>'
                "</body></html>"
            )

            def fake_get(url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> _FakeResponse:
                if "bing.com" in url:
                    return _FakeResponse(text=bing_html)
                return _FakeResponse(text=ddg_html)

            try:
                with patch.object(searcher.session, "get", side_effect=fake_get):
                    res = searcher.search_term("ソラノツルギ", category="item", book_title="テスト作品")
                self.assertEqual(res.status, "official_found")
                self.assertEqual(res.zh_name, "苍穹圣剑")
                self.assertEqual(len(fake_llm.calls), 1)
                self.assertIn("ソラノツルギ", fake_llm.calls[0]["user_prompt"])
            finally:
                searcher.close()

    def test_network_timeout_and_partial_failure_resilience(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = WorkState(Path(tmp) / "work")
            searcher = LoreSearcher(search_cfg={"enabled": True, "timeout_sec": 1}, state=state)
            try:
                # 1. All sources raise Timeout -> returns status='error' without crashing
                with (
                    patch.object(searcher.session, "get", side_effect=requests.Timeout("timed out")),
                    patch.object(searcher.session, "post", side_effect=requests.Timeout("timed out")),
                ):
                    err_res = searcher.search_term("タイムアウト語", category="term", book_title="本")
                self.assertEqual(err_res.status, "error")
                self.assertEqual(err_res.zh_name, "")

                # 2. Bangumi/Bing timeout while Moegirl succeeds with an official result -> still succeeds!
                def partial_get(url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> _FakeResponse:
                    if "zh.moegirl.org.cn/api.php" in url:
                        if (params or {}).get("action") == "opensearch":
                            return _FakeResponse(json_data=["", ["星尘魔女"], [""], ["https://zh.moegirl.org.cn/星尘魔女"]])
                        return _FakeResponse(
                            json_data={
                                "query": {
                                    "pages": {
                                        "1": {
                                            "title": "星尘魔女",
                                            "extract": "星尘魔女（日语：ホシクズの魔女）是小说主角。",
                                        }
                                    }
                                }
                            }
                        )
                    raise requests.ConnectionError("network unreachable")

                with (
                    patch.object(searcher.session, "get", side_effect=partial_get),
                    patch.object(searcher.session, "post", side_effect=requests.ConnectionError("network unreachable")),
                ):
                    ok_res = searcher.search_term("ホシクズの魔女", category="character", book_title="本")
                self.assertEqual(ok_res.status, "official_found")
                self.assertEqual(ok_res.zh_name, "星尘魔女")
            finally:
                searcher.close()

    def test_zhwiki_variant_spaced_name_bangumi_anime_fallback_and_confidence_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = WorkState(Path(tmp) / "work")
            seen_params: list[dict[str, Any]] = []

            def fake_get(url: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> _FakeResponse:
                params = params or {}
                seen_params.append({"url": url, "params": dict(params)})
                if "api.bgm.tv/search/subject/" in url:
                    if "type=1" in url:
                        return _FakeResponse(json_data={"list": [{"id": 11, "name": "学園ラブ", "name_cn": "学园恋曲"}]})
                    if "type=2" in url:
                        return _FakeResponse(json_data={"list": [{"id": 22, "name": "学園ラブ", "name_cn": "学园恋曲"}]})
                if "api.bgm.tv/v0/subjects/11/characters" in url:
                    return _FakeResponse(json_data=[])
                if "api.bgm.tv/v0/subjects/22/characters" in url:
                    return _FakeResponse(
                        json_data=[{"id": 301, "name": "星野みなみ", "name_cn": "星野南", "relation": "主角"}]
                    )
                if "ja.wikipedia.org/w/api.php" in url:
                    if params.get("action") == "opensearch":
                        return _FakeResponse(json_data=["", ["レプリカだって、恋をする。"], [""], [""]])
                    return _FakeResponse(
                        json_data={
                            "query": {
                                "pages": {
                                    "1": {
                                        "title": "レプリカだって、恋をする。",
                                        "langlinks": [{"lang": "zh", "*": "复制品的我也会谈恋爱。"}],
                                        "extract": "轻小说",
                                    }
                                }
                            }
                        }
                    )
                if "zh.wikipedia.org/w/api.php" in url:
                    if params.get("prop") == "extracts" and params.get("exchars", 0) >= 10000:
                        return _FakeResponse(
                            json_data={
                                "query": {
                                    "pages": {
                                        "1": {
                                            "title": "复制品的我也会谈恋爱。",
                                            "extract": "登场人物：爱川素直（日语：愛川 素直）是本尊。",
                                        }
                                    }
                                }
                            }
                        )
                    if params.get("action") == "opensearch":
                        return _FakeResponse(json_data=["", [], [], []])
                    return _FakeResponse(json_data={"query": {"search": []}})
                if "bing.com/search" in url:
                    return _FakeResponse(
                        text=(
                            "<html><body><ol>"
                            '<li class="b_algo"><h2><a href="https://example.com/noisy">杂谈</a></h2>'
                            '<div class="b_caption"><p>译名：胡乱猜测词</p></div></li>'
                            "</ol></body></html>"
                        )
                    )
                return _FakeResponse(json_data={"query": {"search": []}})

            searcher = LoreSearcher(search_cfg={"enabled": True, "sources": ["bangumi", "wikipedia", "bing"]}, state=state)
            try:
                with (
                    patch.object(searcher.session, "get", side_effect=fake_get),
                    patch.object(searcher.session, "post", return_value=_FakeResponse(json_data={"data": []})),
                ):
                    # 1. Bangumi type=2 anime fallback finds character when type=1 novel has empty roster
                    r_bgm = searcher.search_term("星野みなみ", category="character", book_title="学園ラブ 1")
                    self.assertEqual(r_bgm.status, "official_found")
                    self.assertEqual(r_bgm.zh_name, "星野南")

                    # 2. Space-tolerant zhwiki scan matches '愛川 素直' for '愛川素直' and sends variant=zh-cn
                    r_wiki = searcher.search_term("愛川素直", category="character", book_title="レプリカだって、恋をする。 (1)")
                    self.assertEqual(r_wiki.status, "official_found")
                    self.assertEqual(r_wiki.zh_name, "爱川素直")
                    self.assertTrue(
                        any(
                            "zh.wikipedia.org" in item["url"] and item["params"].get("variant") == "zh-cn"
                            for item in seen_params
                        )
                    )

                # 3. Without LLM disambiguator, low-confidence (<0.72) noisy Bing hit is NOT auto-confirmed
                searcher_web = LoreSearcher(search_cfg={"enabled": True, "sources": ["bing"]}, state=state)
                try:
                    with patch.object(searcher_web.session, "get", side_effect=fake_get):
                        r_noise = searcher_web.search_term("未收录原创词", category="item", book_title="未知作品")
                    self.assertEqual(r_noise.status, "not_found")
                    self.assertEqual(r_noise.zh_name, "")
                finally:
                    searcher_web.close()
            finally:
                searcher.close()


if __name__ == "__main__":
    unittest.main()
