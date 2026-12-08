"""Tests for LLMClient, TranslationRunner (turbo/precision/fast), concurrency speedup, checkpoint resume, quality gate, and QA report."""

from __future__ import annotations

import json
import re
import shutil
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

from sumiwataru.config import DEFAULT_CONFIG, deep_merge
from sumiwataru.epub_io import repack_epub
from sumiwataru.llm_client import LLMClient
from sumiwataru.lore_search import LoreResult
from sumiwataru.pipeline import TranslationEvent, TranslationRunner


class _MockLLMServerState:
    def __init__(self, delay_sec: float = 0.0) -> None:
        self.delay_sec = delay_sec
        self.lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        self.fail_429_once = False
        self.flag_pid_for_critic: str | None = None
        self.flag_chapter_marker: str | None = None
        self.stop_trigger_event: threading.Event | None = None
        self.stop_after_fused_calls: int = 0
        self.fused_count = 0


def _start_mock_llm_server(state: _MockLLMServerState) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, obj: dict[str, Any], extra_headers: dict[str, str] | None = None) -> None:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            if self.path.endswith("/models"):
                self._send_json(
                    200,
                    {"data": [{"id": "mock-chat"}, {"id": "mock-critic"}]},
                )
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length).decode("utf-8")
            payload = json.loads(raw) if raw else {}

            if state.delay_sec > 0:
                time.sleep(state.delay_sec)

            with state.lock:
                state.requests.append(
                    {
                        "path": self.path,
                        "headers": dict(self.headers),
                        "payload": payload,
                    }
                )
                if state.fail_429_once:
                    state.fail_429_once = False
                    self._send_json(429, {"error": "rate limit"}, extra_headers={"Retry-After": "0.02"})
                    return

            is_anthropic = self.path.endswith("/messages")
            if is_anthropic:
                sys_prompt = str(payload.get("system") or "")
                msgs = payload.get("messages") or []
                user_prompt = str(msgs[-1].get("content") or "") if msgs else ""
            else:
                msgs = payload.get("messages") or []
                sys_prompt = "\n".join(str(m.get("content") or "") for m in msgs if m.get("role") == "system")
                user_prompt = "\n".join(str(m.get("content") or "") for m in msgs if m.get("role") == "user")

            reply_text = _craft_mock_reply(sys_prompt, user_prompt, state)
            if is_anthropic:
                self._send_json(
                    200,
                    {
                        "id": "msg_mock",
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "text", "text": reply_text}],
                        "usage": {"input_tokens": 120, "output_tokens": 45},
                    },
                )
            else:
                self._send_json(
                    200,
                    {
                        "id": "chatcmpl_mock",
                        "object": "chat.completion",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": reply_text}}],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 45},
                    },
                )

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, thread, f"http://{host}:{port}/v1"


def _craft_mock_reply(sys_prompt: str, user_prompt: str, state: _MockLLMServerState) -> str:
    if user_prompt.strip() == "Reply OK.":
        return "OK"

    if "抽取" in sys_prompt or "提炼" in sys_prompt or '"characters"' in user_prompt:
        return json.dumps(
            {
                "characters": {
                    "エミリア": {
                        "zh_name": "艾米莉亚_AI猜测",
                        "gender": "女",
                        "first_person": "私",
                        "speech_style": "温柔礼貌",
                        "notes": "主角",
                        "confidence": "uncertain",
                        "search_hint": "Reゼロ エミリア",
                    }
                },
                "terms": {
                    "蒼穹の剣": {
                        "zh_name": "苍穹之剑",
                        "category": "item",
                        "confidence": "high",
                        "search_hint": "",
                        "notes": "传说武器",
                    }
                },
            },
            ensure_ascii=False,
        )

    if "概括以下章节" in user_prompt:
        return "主角们踏上旅程并获得了新的线索。"

    if "终审" in sys_prompt or '"fixes"' in user_prompt:
        pids = re.findall(r"\[(P\d{4})\]", user_prompt)
        fixes = {pid: "“爱蜜莉雅拔出了苍穹之剑。”" for pid in pids[:1]}
        return json.dumps({"fixes": fixes}, ensure_ascii=False)

    # Extract PIDs for translation / polish
    pids = list(dict.fromkeys(re.findall(r"\[(P\d{4})\]", user_prompt)))
    if not pids:
        return json.dumps({"ok": True})

    if "一次成稿" in sys_prompt:
        with state.lock:
            state.fused_count += 1
            if state.stop_trigger_event is not None and state.stop_after_fused_calls > 0:
                if state.fused_count >= state.stop_after_fused_calls:
                    state.stop_trigger_event.set()

    out: dict[str, str] = {}
    for pid in pids:
        if (
            state.flag_pid_for_critic
            and pid == state.flag_pid_for_critic
            and (not state.flag_chapter_marker or state.flag_chapter_marker in user_prompt)
            and "一次成稿" in sys_prompt
        ):
            # Trigger quality gate: violate glossary (omit 爱蜜莉雅) + untranslated kana >=3
            out[pid] = "“エミリアさん、拔剑吧！”"
        elif "初译" in sys_prompt:
            out[pid] = f"“爱蜜莉雅拿起了苍穹之剑。”({pid})"
        else:
            out[pid] = "“爱蜜莉雅握紧了苍穹之剑。”"

    # Wrap occasionally in fenced block + trailing comma to also exercise JSON repair
    return "```json\n" + json.dumps(out, ensure_ascii=False) + "\n```"


def _build_multi_chapter_epub(epub_path: Path, num_chapters: int = 6) -> Path:
    src_dir = epub_path.parent / (epub_path.stem + "_src")
    if src_dir.exists():
        shutil.rmtree(src_dir)
    (src_dir / "META-INF").mkdir(parents=True)
    (src_dir / "OEBPS" / "Text").mkdir(parents=True)
    (src_dir / "OEBPS" / "Styles").mkdir(parents=True)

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
    (src_dir / "OEBPS" / "Styles" / "vertical.css").write_text(
        "body { writing-mode: vertical-rl; }\n",
        encoding="utf-8",
    )

    manifest_items = ['    <item id="css" href="Styles/vertical.css" media-type="text/css"/>']
    spine_refs = []
    for i in range(1, num_chapters + 1):
        manifest_items.append(
            f'    <item id="ch{i}" href="Text/ch{i:02d}.xhtml" media-type="application/xhtml+xml"/>'
        )
        spine_refs.append(f'    <itemref idref="ch{i}"/>')

        (src_dir / "OEBPS" / "Text" / f"ch{i:02d}.xhtml").write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="ja" lang="ja">\n'
            f"<head><title>第{i}章</title></head>\n"
            "<body>\n"
            f"  <h1>第{i}章　章節マーカー{i:02d}</h1>\n"
            f"  <p>「エミリア、蒼穹の剣を抜いて！」と第{i}章で叫んだ。</p>\n"
            "</body>\n"
            "</html>\n",
            encoding="utf-8",
        )

    (src_dir / "OEBPS" / "content.opf").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="BookId">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        "    <dc:title>星屑テスト戦記</dc:title>\n"
        "    <dc:creator>テスト作者</dc:creator>\n"
        "    <dc:language>ja</dc:language>\n"
        "  </metadata>\n"
        "  <manifest>\n"
        + "\n".join(manifest_items)
        + "\n  </manifest>\n"
        '  <spine page-progression-direction="rtl">\n'
        + "\n".join(spine_refs)
        + "\n  </spine>\n"
        "</package>\n",
        encoding="utf-8",
    )
    repack_epub(src_dir, epub_path)
    shutil.rmtree(src_dir)
    return epub_path


class TestPipelinePerformanceAndModes(unittest.TestCase):
    def test_llm_client_openai_anthropic_retry_and_stats(self) -> None:
        state = _MockLLMServerState(delay_sec=0.0)
        state.fail_429_once = True
        server, thread, base_url = _start_mock_llm_server(state)
        try:
            oa = LLMClient(api_key="sk-oa", base_url=base_url, protocol="openai", max_retries=2, backoff_base=0.05)
            try:
                ok, latency_ms, msg = oa.test_connection("mock-chat")
                self.assertTrue(ok, msg)
                self.assertGreaterEqual(latency_ms, 0.0)
                models = oa.list_models()
                self.assertEqual(models, ["mock-chat", "mock-critic"])

                # First request hit 429 and recovered on retry
                stats = oa.get_stats()
                self.assertEqual(stats.failed_requests, 1)
                self.assertEqual(stats.total_tokens, 165)
            finally:
                oa.close()

            ant = LLMClient(api_key="sk-ant", base_url=base_url, protocol="anthropic", max_retries=1)
            try:
                res = ant.chat_json(
                    model="claude-sonnet-4-20250514",
                    system_prompt="测试",
                    user_prompt="[P0001] テスト",
                )
                self.assertIn("P0001", res)
                ant_reqs = [r for r in state.requests if r["path"].endswith("/messages")]
                self.assertGreaterEqual(len(ant_reqs), 1)
                hdrs = {k.lower(): v for k, v in ant_reqs[-1]["headers"].items()}
                self.assertEqual(hdrs.get("x-api-key"), "sk-ant")
                self.assertEqual(hdrs.get("anthropic-version"), "2023-06-01")
                self.assertGreater(ant.get_stats().total_tokens, 0)
            finally:
                ant.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_turbo_concurrency_speedup_lore_and_targeted_critic(self) -> None:
        state_srv = _MockLLMServerState(delay_sec=0.08)
        state_srv.flag_pid_for_critic = "P0002"
        state_srv.flag_chapter_marker = "章節マーカー03"
        server, thread, base_url = _start_mock_llm_server(state_srv)

        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                epub_in = _build_multi_chapter_epub(tmp_path / "book6.epub", num_chapters=6)

                def make_cfg(concurrency: int) -> dict[str, Any]:
                    return deep_merge(
                        DEFAULT_CONFIG,
                        {
                            "pipeline": {
                                "mode": "turbo",
                                "concurrency": concurrency,
                                "critic_mode": "targeted",
                                "enable_web_lore_search": True,
                                "enable_chapter_summary": False,
                            },
                            "search": {"enabled": True},
                        },
                    )

                with patch("sumiwataru.lore_search.LoreSearcher.search_term") as mock_lore:
                    mock_lore.return_value = LoreResult(
                        jp_term="エミリア",
                        zh_name="爱蜜莉雅",
                        status="official_found",
                        source="bangumi",
                        evidence_url="https://bgm.tv/character/1",
                    )

                    # Sequential baseline (concurrency=1)
                    llm1 = LLMClient(api_key="k", base_url=base_url, protocol="openai")
                    try:
                        r1 = TranslationRunner(cfg=make_cfg(1), llm=llm1, models={"draft": "mock-chat"})
                        res1 = r1.run(epub_in, output_path=tmp_path / "out1.epub", work_dir=tmp_path / "w1")
                    finally:
                        llm1.close()

                    # Concurrent run (concurrency=4)
                    events: list[TranslationEvent] = []
                    llm4 = LLMClient(api_key="k", base_url=base_url, protocol="openai")
                    try:
                        r4 = TranslationRunner(
                            cfg=make_cfg(4),
                            llm=llm4,
                            models={"draft": "mock-chat"},
                            progress_cb=events.append,
                        )
                        res4 = r4.run(epub_in, output_path=tmp_path / "out4.epub", work_dir=tmp_path / "w4")
                    finally:
                        llm4.close()

                self.assertEqual(res1.status, "ok")
                self.assertEqual(res4.status, "ok")
                self.assertEqual(res4.completed_chapters, 6)
                self.assertEqual(res4.completed_chunks, 6)

                # Verify concurrency speedup vs sequential baseline
                self.assertLess(
                    res4.elapsed_sec,
                    res1.elapsed_sec * 0.65,
                    f"Expected concurrency=4 ({res4.elapsed_sec}s) significantly faster than concurrency=1 ({res1.elapsed_sec}s)",
                )

                # Verify LoreSearcher official result overrode AI guess
                glossary = json.loads(Path(res4.glossary_path).read_text(encoding="utf-8"))
                self.assertEqual(glossary["characters"]["エミリア"]["zh_name"], "爱蜜莉雅")
                self.assertEqual(glossary["characters"]["エミリア"]["source"], "official_web")

                # Verify targeted quality gate only called Critic on the 1 flagged chunk (out of 6)
                self.assertEqual(res4.fused_calls, 6)
                self.assertEqual(res4.critic_calls, 1)

                # Verify tokens & QA report & horizontal EPUB output
                self.assertGreater(res4.prompt_tokens, 0)
                self.assertGreater(res4.completion_tokens, 0)
                self.assertTrue(Path(res4.qa_report_path or "").is_file())
                with zipfile.ZipFile(res4.output_path, "r") as zf:
                    opf = zf.read("OEBPS/content.opf").decode("utf-8")
                    self.assertIn('page-progression-direction="ltr"', opf)
                self.assertTrue(any(e.kind == "done" for e in events))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_precision_fast_and_atomic_checkpoint_resume(self) -> None:
        state_srv = _MockLLMServerState(delay_sec=0.01)
        server, thread, base_url = _start_mock_llm_server(state_srv)

        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                txt_in = tmp_path / "novel.txt"
                txt_in.write_text(
                    "第1章　始まり\n「おはよう」とエミリアが言った。\n\n"
                    "第2章　旅路\n蒼穹の剣が輝いた。\n",
                    encoding="utf-8",
                )

                # 1. Precision mode (Draft -> Polish -> Critic) on TXT
                cfg_prec = deep_merge(
                    DEFAULT_CONFIG,
                    {
                        "pipeline": {
                            "mode": "precision",
                            "concurrency": 2,
                            "enable_web_lore_search": False,
                            "enable_chapter_summary": True,
                        },
                        "search": {"enabled": False},
                    },
                )
                llm_p = LLMClient(api_key="k", base_url=base_url, protocol="openai")
                try:
                    runner_p = TranslationRunner(cfg=cfg_prec, llm=llm_p, models={"draft": "mock-chat"})
                    res_p = runner_p.run(txt_in, output_path=tmp_path / "prec_zh.txt", work_dir=tmp_path / "w_prec")
                finally:
                    llm_p.close()

                self.assertEqual(res_p.status, "ok")
                self.assertEqual(res_p.draft_calls, 2)
                self.assertEqual(res_p.polish_calls, 2)
                self.assertEqual(res_p.critic_calls, 2)
                self.assertTrue(Path(res_p.output_path or "").is_file())
                self.assertTrue(Path(res_p.qa_report_path or "").is_file())

                # 2. Fast mode (no extract, no lore, no polish, no critic)
                cfg_fast = deep_merge(
                    DEFAULT_CONFIG,
                    {
                        "pipeline": {"mode": "fast", "concurrency": 2},
                        "search": {"enabled": False},
                    },
                )
                llm_f = LLMClient(api_key="k", base_url=base_url, protocol="openai")
                try:
                    runner_f = TranslationRunner(cfg=cfg_fast, llm=llm_f, models={"draft": "mock-chat"})
                    res_f = runner_f.run(txt_in, output_path=tmp_path / "fast_zh.txt", work_dir=tmp_path / "w_fast")
                finally:
                    llm_f.close()

                self.assertEqual(res_f.status, "ok")
                self.assertEqual(res_f.extract_calls, 0)
                self.assertEqual(res_f.polish_calls, 0)
                self.assertEqual(res_f.critic_calls, 0)
                self.assertEqual(res_f.fused_calls, 2)

                # 3. Atomic checkpoint resume after simulated interruption
                epub_in = _build_multi_chapter_epub(tmp_path / "resume4.epub", num_chapters=4)
                work_resume = tmp_path / "w_resume"
                stop_ev = threading.Event()
                state_srv.fused_count = 0
                state_srv.stop_after_fused_calls = 2
                state_srv.stop_trigger_event = stop_ev

                cfg_res = deep_merge(
                    DEFAULT_CONFIG,
                    {
                        "pipeline": {
                            "mode": "turbo",
                            "concurrency": 1,
                            "critic_mode": "off",
                            "enable_web_lore_search": False,
                            "enable_chapter_summary": False,
                        },
                        "search": {"enabled": False},
                    },
                )
                llm_r1 = LLMClient(api_key="k", base_url=base_url, protocol="openai")
                try:
                    r_interrupt = TranslationRunner(
                        cfg=cfg_res,
                        llm=llm_r1,
                        models={"draft": "mock-chat"},
                        stop_event=stop_ev,
                    )
                    res_stop = r_interrupt.run(epub_in, output_path=tmp_path / "resumed.epub", work_dir=work_resume)
                finally:
                    llm_r1.close()
                    state_srv.stop_trigger_event = None
                    state_srv.stop_after_fused_calls = 0

                self.assertTrue(res_stop.stopped)
                self.assertEqual(res_stop.status, "stopped")
                self.assertGreaterEqual(res_stop.completed_chunks, 1)
                self.assertLess(res_stop.completed_chunks, 4)

                # Resume without stop_event -> only remaining chunks translate!
                llm_r2 = LLMClient(api_key="k", base_url=base_url, protocol="openai")
                try:
                    r_cont = TranslationRunner(cfg=cfg_res, llm=llm_r2, models={"draft": "mock-chat"})
                    res_done = r_cont.run(epub_in, output_path=tmp_path / "resumed.epub", work_dir=work_resume)
                finally:
                    llm_r2.close()

                self.assertEqual(res_done.status, "ok")
                self.assertEqual(res_done.completed_chunks, 4)
                self.assertEqual(res_done.fused_calls, 4 - res_stop.completed_chunks)
                self.assertTrue(Path(res_done.output_path or "").is_file())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_turbo_uses_dedicated_polish_model_when_configured(self) -> None:
        state_srv = _MockLLMServerState(delay_sec=0.0)
        server, thread, base_url = _start_mock_llm_server(state_srv)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_path = Path(tmp)
                txt_in = tmp_path / "model_route.txt"
                txt_in.write_text("第一章　夜\n「おはよう」と彼女は言った。\n", encoding="utf-8")
                cfg = deep_merge(
                    DEFAULT_CONFIG,
                    {
                        "pipeline": {
                            "mode": "turbo",
                            "enable_glossary_extract": False,
                            "enable_web_lore_search": False,
                            "enable_critic": False,
                            "enable_chapter_summary": False,
                        },
                        "search": {"enabled": False},
                    },
                )
                llm = LLMClient(api_key="k", base_url=base_url, protocol="openai")
                try:
                    runner = TranslationRunner(
                        cfg=cfg,
                        llm=llm,
                        models={"draft": "fast-draft-model", "polish": "strong-literary-model"},
                    )
                    res = runner.run(txt_in, output_path=tmp_path / "out.txt", work_dir=tmp_path / "w")
                finally:
                    llm.close()
                self.assertEqual(res.status, "ok")
                used_models = [r["payload"].get("model") for r in state_srv.requests]
                self.assertIn("strong-literary-model", used_models)
                self.assertNotIn("fast-draft-model", used_models)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
