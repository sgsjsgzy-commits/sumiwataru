#!/usr/bin/env python3
"""Unified CLI entrypoint for 澄渡 · Sumiwataru（清澄灵气流日语轻小说 EPUB 翻译器）.

Supports:
  1. Direct translation (v4 compatible):
     python translate_epub.py book.epub -o book_zh.epub --mode turbo --concurrency 6
     python translate_epub.py book.txt --preset lucid_grace
  2. Desktop GUI launch:
     python translate_epub.py gui
  3. Zero-API subscribed AI Agent workflow:
     python translate_epub.py agent init book.epub -w work/book
     python translate_epub.py agent lookup-lore -w work/book
     python translate_epub.py agent next -w work/book
     python translate_epub.py agent submit -w work/book --chapter-href ch1.xhtml --translations-file out.json
     python translate_epub.py agent status -w work/book
     python translate_epub.py agent pack -w work/book -o book_zh.epub
  4. Stdio MCP server:
     python translate_epub.py mcp
"""
from __future__ import annotations

import argparse
import inspect
import json
import os
from pathlib import Path
import sys
from typing import Any

from sumiwataru import __version__
from sumiwataru.config import (
    UserProfile,
    get_active_profile,
    load_config,
    load_env_file,
    load_profiles,
    profile_from_env,
)
from sumiwataru.llm_client import LLMClient
from sumiwataru.pipeline import TranslationEvent, TranslationRunner
from sumiwataru.prompts import resolve_style_preset


def _configure_stdio_utf8() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _print_json(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _load_json_arg(raw_json: str | None, file_path: str | None, label: str) -> Any:
    if file_path:
        if file_path == "-":
            content = sys.stdin.read()
        else:
            p = Path(file_path)
            if not p.is_file():
                raise FileNotFoundError(f"{label} file not found: {p}")
            content = p.read_text(encoding="utf-8")
        return json.loads(content)
    if raw_json is not None:
        if raw_json == "-":
            return json.loads(sys.stdin.read())
        maybe_path = Path(raw_json)
        if not raw_json.lstrip().startswith(("{", "[")) and maybe_path.is_file():
            return json.loads(maybe_path.read_text(encoding="utf-8"))
        return json.loads(raw_json)
    return None


def _resolve_work_dir(args: argparse.Namespace) -> Path:
    wd = getattr(args, "work_dir", None) or getattr(args, "work_dir_pos", None)
    if not wd:
        raise ValueError("Missing work_dir: pass -w/--work-dir or positional work_dir.")
    return Path(wd)


def _run_gui(argv: list[str]) -> int:
    try:
        from sumiwataru.gui import ensure_qt_dll_path

        ensure_qt_dll_path()
        from sumiwataru.gui import app as gui_app
    except ImportError as exc:
        print(
            f"错误：当前 CLI 运行环境未包含 PyQt6 桌面组件（{exc}）。\n"
            "请运行桌面版 Sumiwataru.exe，或安装 PyQt6 后再执行 gui 子命令。",
            file=sys.stderr,
        )
        return 1

    run_fn = getattr(gui_app, "run_gui", None) or getattr(gui_app, "main")
    sig = inspect.signature(run_fn)
    if len(sig.parameters) == 0:
        return int(run_fn() or 0)
    qt_argv = [sys.argv[0], *argv]
    return int(run_fn(qt_argv) or 0)


def _run_mcp() -> int:
    from sumiwataru.mcp_server import main as mcp_main

    return int(mcp_main() or 0)


def _build_agent_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="translate_epub.py agent",
        description="澄渡 · Sumiwataru — 订阅智能体原生工作流 CLI（零额外 API Key）",
    )
    sub = parser.add_subparsers(dest="agent_cmd", required=True)

    # init
    p_init = sub.add_parser("init", help="解包 EPUB/切分 TXT 并初始化翻译工作区")
    p_init.add_argument("input_path", type=Path, help="输入的日文 EPUB 或 TXT 文件路径")
    p_init.add_argument("-w", "--work-dir", type=Path, default=None, help="工作区目录")
    p_init.add_argument("--preset", type=str, default="lucid_grace", help="文风预设 ID")
    p_init.add_argument("--bilingual", action="store_true", help="开启日汉双语对照")
    p_init.add_argument(
        "--no-strip-furigana",
        action="store_true",
        help="保留日文假名注音（默认自动剥离 <rt>/<rp>）",
    )
    p_init.add_argument("--chunk-max-chars", type=int, default=1600, help="单分块最大日文字符数")
    p_init.add_argument("--chunk-max-paragraphs", type=int, default=0, help="单分块最大段落数（0 为自动折算）")

    # scan-entities
    p_scan = sub.add_parser("scan-entities", help="本地快速预扫全书候选人物、术语、第一人称视角与非正文页")
    p_scan.add_argument("work_dir_pos", nargs="?", default=None, help="工作区目录")
    p_scan.add_argument("-w", "--work-dir", type=Path, default=None, help="工作区目录")
    p_scan.add_argument("--top-k", type=int, default=30, help="每类返回的最大候选条目数")

    # lookup-lore
    p_lore = sub.add_parser("lookup-lore", help="联网检索官方中文人名/书名/专有名词")
    p_lore.add_argument("work_dir_pos", nargs="?", default=None, help="工作区目录")
    p_lore.add_argument("-w", "--work-dir", type=Path, default=None, help="工作区目录")
    p_lore.add_argument("--terms", nargs="+", default=None, help="指定检索词条（空格分隔）")
    p_lore.add_argument("--terms-json", type=str, default=None, help="JSON 数组形式的待查词条")
    p_lore.add_argument("--max-workers", type=int, default=6, help="并发检索线程数")

    # update-glossary
    p_gloss = sub.add_parser("update-glossary", help="写入并锁定角色设定与术语译名")
    p_gloss.add_argument("work_dir_pos", nargs="?", default=None, help="工作区目录")
    p_gloss.add_argument("-w", "--work-dir", type=Path, default=None, help="工作区目录")
    p_gloss.add_argument("--characters-json", type=str, default=None, help="角色表 JSON 字符串或路径")
    p_gloss.add_argument("--terms-json", type=str, default=None, help="术语表 JSON 字符串或路径")
    p_gloss.add_argument("--style-profile-json", type=str, default=None, help="全书文体定调档案 JSON 字符串或路径")
    p_gloss.add_argument("--narrative-skeleton-json", type=str, default=None, help="全书叙事骨架 JSON 字符串或路径")
    p_gloss.add_argument("--no-lock", action="store_true", help="写入时不锁定条目")

    # next
    p_next = sub.add_parser("next", help="获取下一个待翻译分块（含词表、摘要、上下文与预设提示词）")
    p_next.add_argument("work_dir_pos", nargs="?", default=None, help="工作区目录")
    p_next.add_argument("-w", "--work-dir", type=Path, default=None, help="工作区目录")
    p_next.add_argument("--batch-chunks", "--chunks", type=int, default=1, help="一次拉取的分块数量")
    p_next.add_argument("--chapter-href", "--chapter", type=str, default=None, help="限定章节 href")

    # submit
    p_sub = sub.add_parser("submit", help="提交翻译结果并执行标点规范化、QA 检查与断点落盘")
    p_sub.add_argument("work_dir_pos", nargs="?", default=None, help="工作区目录")
    p_sub.add_argument("-w", "--work-dir", type=Path, default=None, help="工作区目录")
    p_sub.add_argument("--chapter-href", "--chapter", required=True, type=str, help="章节 href")
    p_sub.add_argument("--translations", type=str, default=None, help="译文 JSON 对象 {pid: text} 或 '-'")
    p_sub.add_argument("--translations-file", type=str, default=None, help="译文 JSON 文件路径或 '-'")
    p_sub.add_argument("--summary", type=str, default=None, help="可选章节中文摘要")
    p_sub.add_argument("--summary-file", type=str, default=None, help="可选章节摘要文件路径")

    # status
    p_stat = sub.add_parser("status", help="查看当前翻译进度、词表统计与 QA 状态")
    p_stat.add_argument("work_dir_pos", nargs="?", default=None, help="工作区目录")
    p_stat.add_argument("-w", "--work-dir", type=Path, default=None, help="工作区目录")

    # pack
    p_pack = sub.add_parser("pack", help="回写译文、转换中文横排、生成 qa_report.md 并打包输出")
    p_pack.add_argument("work_dir_pos", nargs="?", default=None, help="工作区目录")
    p_pack.add_argument("-w", "--work-dir", type=Path, default=None, help="工作区目录")
    p_pack.add_argument("-o", "--output", type=Path, default=None, help="输出 EPUB/TXT 路径")
    p_pack.add_argument("--allow-partial", action="store_true", help="导出试读本，待译段保留日文并列入 QA 报告")

    return parser


def _run_agent(argv: list[str]) -> int:
    from sumiwataru import agent_workflow

    parser = _build_agent_parser()
    args = parser.parse_args(argv)

    try:
        if args.agent_cmd == "init":
            res = agent_workflow.init_book_workspace(
                input_path=args.input_path,
                work_dir=args.work_dir,
                preset=args.preset,
                strip_furigana=not args.no_strip_furigana,
                bilingual=args.bilingual,
                chunk_max_chars=args.chunk_max_chars,
                chunk_max_paragraphs=args.chunk_max_paragraphs,
            )
            _print_json(res)
            return 0

        work_dir = _resolve_work_dir(args)

        if args.agent_cmd == "scan-entities":
            res = agent_workflow.scan_book_entities(work_dir=work_dir, top_k=args.top_k)
            _print_json(res)
            return 0

        if args.agent_cmd == "lookup-lore":
            terms: list[Any] | None = None
            if args.terms_json:
                parsed = _load_json_arg(args.terms_json, None, "terms-json")
                if not isinstance(parsed, list):
                    raise ValueError("--terms-json must be a JSON list")
                terms = parsed
            elif args.terms:
                terms = list(args.terms)
            res = agent_workflow.lookup_official_lore(
                work_dir=work_dir,
                terms=terms,
                max_workers=args.max_workers,
            )
            _print_json(res)
            return 0

        if args.agent_cmd == "update-glossary":
            chars = _load_json_arg(args.characters_json, None, "characters-json")
            terms_dict = _load_json_arg(args.terms_json, None, "terms-json")
            style_prof = _load_json_arg(args.style_profile_json, None, "style-profile-json")
            skeleton = _load_json_arg(args.narrative_skeleton_json, None, "narrative-skeleton-json")
            res = agent_workflow.update_glossary_entries(
                work_dir=work_dir,
                characters=chars,
                terms=terms_dict,
                lock=not args.no_lock,
                style_profile=style_prof,
                narrative_skeleton=skeleton,
            )
            _print_json(res)
            return 0

        if args.agent_cmd == "next":
            res = agent_workflow.get_next_batch(
                work_dir=work_dir,
                batch_chunks=args.batch_chunks,
                chapter_href=args.chapter_href,
            )
            _print_json(res)
            return 0

        if args.agent_cmd == "submit":
            translations = _load_json_arg(args.translations, args.translations_file, "translations")
            if not isinstance(translations, dict):
                raise ValueError("Must supply --translations or --translations-file containing a JSON object.")
            summary = args.summary
            if args.summary_file:
                summary = Path(args.summary_file).read_text(encoding="utf-8").strip()
            res = agent_workflow.submit_translation_batch(
                work_dir=work_dir,
                chapter_href=args.chapter_href,
                translations=translations,
                summary=summary,
            )
            _print_json(res)
            return 0

        if args.agent_cmd == "status":
            res = agent_workflow.get_workflow_status(work_dir=work_dir)
            _print_json(res)
            return 0

        if args.agent_cmd == "pack":
            res = agent_workflow.pack_translated_book(
                work_dir=work_dir,
                output_path=args.output,
                allow_partial=args.allow_partial,
            )
            _print_json(res)
            return 0

    except Exception as exc:  # noqa: BLE001
        _print_json({"status": "error", "error": str(exc)})
        return 1

    return 0


def _build_translate_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="澄渡 · Sumiwataru — 清澄灵气流日语轻小说 EPUB 翻译器",
        epilog=(
            "子命令模式：\n"
            "  python translate_epub.py gui                  启动桌面图形工作台\n"
            "  python translate_epub.py agent <subcommand>   订阅智能体零 API Key 工作流\n"
            "  python translate_epub.py mcp                  启动纯标准库 stdio MCP 服务\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"澄渡 · Sumiwataru v{__version__}",
    )
    parser.add_argument("input_epub", type=Path, help="输入的日文 EPUB 或 TXT 文件路径")
    parser.add_argument("-o", "--output", type=Path, default=None, help="输出中文 EPUB/TXT 路径")
    parser.add_argument("-c", "--config", type=Path, default=None, help="配置文件路径（默认读取 config.yaml）")
    parser.add_argument("-w", "--work-dir", type=Path, default=None, help="断点缓存与词表工作目录")
    parser.add_argument(
        "--preset",
        type=str,
        default=None,
        help="覆盖文风预设：lucid_grace | crisp_modern | literary_cinematic | snappy_banter",
    )
    parser.add_argument(
        "--chapters",
        type=str,
        default=None,
        help="仅处理指定章节序号（1-based），如 '1' 或 '1-3,5'",
    )
    parser.add_argument("--extract-only", action="store_true", help="仅抽取全书角色与术语表（并查官方译名），不翻译正文")
    parser.add_argument("--bilingual", action="store_true", help="开启日汉双语对照输出")
    parser.add_argument("--no-polish", action="store_true", help="跳过 Pass 2 润色与 Pass 2.5 终审")
    parser.add_argument("--no-critic", action="store_true", help="跳过 Pass 2.5 忠实度终审")

    # v5 high-speed & lore flags
    parser.add_argument(
        "--mode",
        choices=["turbo", "precision", "fast"],
        default=None,
        help="翻译流水线模式：turbo（默认推荐）| precision（三阶精译）| fast（单阶极速）",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=None,
        help="并发工作线程数（默认读取配置，推荐 4-12）",
    )
    parser.add_argument(
        "--no-web-search",
        action="store_true",
        help="禁用 Phase 1 官方人名/专有名词联网检索",
    )
    parser.add_argument(
        "--critic-mode",
        choices=["targeted", "all", "off"],
        default=None,
        help="终审策略：targeted（质量门控）| all（全量）| off（关闭）",
    )
    parser.add_argument(
        "--no-chapter-summary",
        action="store_true",
        help="关闭跨章摘要衔接，以启用多章高并发加速翻译",
    )
    parser.add_argument(
        "--parallel-chapters",
        action="store_true",
        help="开启多章并发连贯模式：并发翻译时仍携带 Phase 1.5 全书叙事骨架与前章大纲/衔接上下文",
    )
    parser.add_argument(
        "--chunk-max-chars",
        type=int,
        default=None,
        help="覆盖单分块最大日文字符数（默认 1600）",
    )
    parser.add_argument("--no-horizontal", action="store_true", help="保留原书排版方向，不强制转为中文横排")
    parser.add_argument("--profile", type=str, default=None, help="指定本地已保存 API 配置档（id 或名称）")
    parser.add_argument("--api-key", type=str, default=None, help="临时覆盖 API Key")
    parser.add_argument("--base-url", type=str, default=None, help="临时覆盖 API Base URL")
    parser.add_argument("--protocol", choices=["openai", "anthropic"], default=None, help="临时覆盖接口协议")
    parser.add_argument("--model", type=str, default=None, help="临时覆盖所有阶段的模型名称")
    parser.add_argument("--proxy", type=str, default=None, help="HTTP/HTTPS 代理地址")
    parser.add_argument("--rps", type=float, default=None, help="每秒最大请求数限流（0 表示不限）")
    return parser


def _resolve_cli_profile(args: argparse.Namespace) -> UserProfile:
    if args.profile:
        for prof in load_profiles():
            if prof.id == args.profile or prof.name == args.profile:
                return prof
        raise ValueError(f"Profile not found in profiles vault: {args.profile}")

    env_has_key = bool(os.getenv("LLM_API_KEY", "").strip() or os.getenv("LLM_BASE_URL", "").strip())
    if not env_has_key and not args.api_key and not args.base_url:
        saved = get_active_profile()
        if saved is not None:
            return saved

    return profile_from_env()


def _run_translate(argv: list[str]) -> int:
    load_env_file()
    parser = _build_translate_parser()
    args = parser.parse_args(argv)

    if not args.input_epub.is_file():
        print(f"错误：找不到输入文件 {args.input_epub}", file=sys.stderr)
        return 1

    cfg = load_config(args.config)
    pipe_cfg = cfg.setdefault("pipeline", {})
    epub_cfg = cfg.setdefault("epub", {})
    search_cfg = cfg.setdefault("search", {})
    style_cfg = cfg.setdefault("style", {})

    if args.preset:
        style_cfg["active_preset"] = args.preset
    if args.bilingual:
        epub_cfg["bilingual"] = True
    if args.no_horizontal:
        epub_cfg["force_horizontal"] = False
    if args.no_polish:
        pipe_cfg["enable_polish"] = False
    if args.no_critic:
        pipe_cfg["enable_critic"] = False
    if args.critic_mode:
        pipe_cfg["critic_mode"] = args.critic_mode
        if args.critic_mode == "off":
            pipe_cfg["enable_critic"] = False
    if args.no_chapter_summary:
        pipe_cfg["enable_chapter_summary"] = False
    if args.parallel_chapters:
        pipe_cfg["parallel_chapter_continuity"] = True
    if args.chunk_max_chars is not None:
        pipe_cfg["chunk_max_chars"] = max(200, int(args.chunk_max_chars))
    if args.mode:
        pipe_cfg["mode"] = args.mode
    if args.concurrency is not None:
        pipe_cfg["concurrency"] = max(1, int(args.concurrency))
    if args.no_web_search:
        pipe_cfg["enable_web_lore_search"] = False
        search_cfg["enabled"] = False
    if args.proxy is not None:
        search_cfg["proxy"] = args.proxy

    profile = _resolve_cli_profile(args)
    api_key = args.api_key if args.api_key is not None else profile.api_key
    base_url = args.base_url if args.base_url is not None else profile.base_url
    protocol = args.protocol if args.protocol is not None else profile.protocol
    proxy = args.proxy if args.proxy is not None else profile.proxy
    rps = args.rps if args.rps is not None else profile.rps_limit
    timeout_sec = profile.timeout_sec

    models = dict(profile.models)
    if args.model:
        for role in ("extract", "draft", "polish", "critic", "lore"):
            models[role] = args.model

    llm = LLMClient(
        api_key=api_key,
        base_url=base_url,
        protocol=protocol,
        max_retries=int(pipe_cfg.get("max_retries", 3)),
        timeout=float(timeout_sec),
        proxy=proxy,
        rps=float(rps),
    )

    preset_name, _, _ = resolve_style_preset(style_cfg)
    mode = pipe_cfg.get("mode", "turbo")
    concurrency = pipe_cfg.get("concurrency", 6)
    print(
        f"[Sumiwataru] 输入: {args.input_epub.name} | 模式: {mode} | "
        f"并发: {concurrency} | 文风: {preset_name}"
    )

    last_chunk_print = 0

    def _on_progress(evt: TranslationEvent) -> None:
        nonlocal last_chunk_print
        if evt.kind in ("phase", "chapter", "done", "stopped", "warning", "error"):
            print(f"[{evt.kind}] {evt.message}")
        elif evt.kind == "lore":
            print(f"[lore] {evt.message}")
        elif evt.kind == "chunk" and evt.total_chunks > 0:
            step = max(1, evt.total_chunks // 10)
            if (
                evt.completed_chunks == evt.total_chunks
                or evt.completed_chunks - last_chunk_print >= step
            ):
                last_chunk_print = evt.completed_chunks
                pct = 100.0 * evt.completed_chunks / evt.total_chunks
                print(
                    f"[progress] {evt.completed_chunks}/{evt.total_chunks} ({pct:.1f}%) "
                    f"| tokens={evt.prompt_tokens + evt.completion_tokens:,}"
                )

    runner = TranslationRunner(cfg=cfg, llm=llm, models=models, progress_cb=_on_progress)
    try:
        res = runner.run(
            input_path=args.input_epub,
            output_path=args.output,
            work_dir=args.work_dir,
            selected_chapters=args.chapters,
            extract_only=args.extract_only,
        )
    finally:
        llm.close()

    if args.extract_only:
        print(f"[完成] 角色与术语表已保存至: {res.glossary_path}")
        return 0

    print("\n=== 任务完成 ===")
    print(f"输出文件 : {res.output_path}")
    print(f"术语词表 : {res.glossary_path}")
    print(f"质检报告 : {res.qa_report_path} (疑似问题: {res.qa_issue_count} 处)")
    print(
        f"Token统计: input={res.prompt_tokens:,}, output={res.completion_tokens:,}, "
        f"est_cost=${res.estimated_cost_usd:.4f}, elapsed={res.elapsed_sec:.2f}s"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    _configure_stdio_utf8()
    args_list = list(sys.argv[1:] if argv is None else argv)

    if not args_list:
        _build_translate_parser().print_help()
        return 0

    head = args_list[0]
    if head in ("gui", "agent", "mcp") and not Path(head).is_file():
        if head == "gui":
            return _run_gui(args_list[1:])
        if head == "mcp":
            return _run_mcp()
        return _run_agent(args_list[1:])

    return _run_translate(args_list)


if __name__ == "__main__":
    raise SystemExit(main())
