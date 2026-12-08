"""Pure-Python stdlib stdio JSON-RPC 2.0 MCP Server for Sumiwataru (澄渡).

Allows subscribed AI coding agents (Antigravity, Claude Code, Codex, Cursor,
OpenClaw) to translate full Japanese EPUB/TXT light novels via MCP tools with
zero external API keys.

Run via:
    python -m sumiwataru.mcp_server
"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable


SERVER_NAME = "sumiwataru"
SERVER_TITLE = "澄渡 · Sumiwataru"
SERVER_VERSION = "2.2.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"


TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "init_book",
        "description": (
            "Unpack a Japanese EPUB or split a TXT novel into a Sumiwataru workspace, "
            "extract metadata, chunk chapters, and prepare manifest.json + glossary.json."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_path": {
                    "type": "string",
                    "description": "Path to input Japanese .epub or .txt file.",
                },
                "work_dir": {
                    "type": "string",
                    "description": "Optional workspace directory for checkpoints and glossary.",
                },
                "preset": {
                    "type": "string",
                    "enum": [
                        "lucid_grace",
                        "crisp_modern",
                        "literary_cinematic",
                        "snappy_banter",
                    ],
                    "default": "lucid_grace",
                    "description": "Chinese literary style preset.",
                },
                "strip_furigana": {
                    "type": "boolean",
                    "default": True,
                    "description": "Strip Japanese <ruby><rt> furigana before extracting text.",
                },
                "bilingual": {
                    "type": "boolean",
                    "default": False,
                    "description": "Output Japanese + Simplified Chinese bilingual paragraphs.",
                },
                "chunk_max_chars": {
                    "type": "integer",
                    "default": 1600,
                    "description": "Maximum Japanese characters per translation batch chunk.",
                },
                "chunk_max_paragraphs": {
                    "type": "integer",
                    "default": 0,
                    "description": "Optional max paragraphs per chunk (0 = auto-derived from chunk_max_chars, ~33).",
                },
            },
            "required": ["input_path"],
        },
    },
    {
        "name": "get_book_status",
        "description": (
            "Return translation progress, chapter completion counts, glossary stats, "
            "style_profile guardrail status, and QA summary for a book workspace."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {
                    "type": "string",
                    "description": "Book workspace directory created by init_book.",
                },
            },
            "required": ["work_dir"],
        },
    },
    {
        "name": "scan_book_entities",
        "description": (
            "Fast local whole-book entity & POV pre-scanner: classifies story vs non-story pages "
            "(toc/caution/colophon/reference), ranks frequent character/term candidates, reports "
            "first-person pronoun distribution, provides opening story samples, and flags missing style_profile."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {
                    "type": "string",
                    "description": "Book workspace directory created by init_book.",
                },
                "top_k": {
                    "type": "integer",
                    "default": 30,
                    "description": "Maximum ranked candidates to return per category (5-100).",
                },
            },
            "required": ["work_dir"],
        },
    },
    {
        "name": "lookup_official_lore",
        "description": (
            "Search Bangumi, Wikipedia (ja->zh langlinks & zhwiki), Moegirlpedia, "
            "and web search FIRST for official Chinese names of characters, items, "
            "skills, places, or the book title before falling back to creative translation."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {
                    "type": "string",
                    "description": "Book workspace directory created by init_book.",
                },
                "terms": {
                    "type": "array",
                    "description": (
                        "Optional list of terms (strings or {jp_term, category, search_hint} objects). "
                        "Omit to search uncertain glossary entries & unlocked characters."
                    ),
                    "items": {
                        "oneOf": [
                            {"type": "string"},
                            {
                                "type": "object",
                                "properties": {
                                    "jp_term": {"type": "string"},
                                    "category": {"type": "string"},
                                    "search_hint": {"type": "string"},
                                },
                                "required": ["jp_term"],
                            },
                        ]
                    },
                },
                "max_workers": {
                    "type": "integer",
                    "default": 6,
                    "description": "Concurrent search workers.",
                },
            },
            "required": ["work_dir"],
        },
    },
    {
        "name": "update_glossary",
        "description": (
            "Upsert character persona sheets and term/item translations into glossary.json. "
            "Supports full metadata objects or simple {jp: zh} mappings."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {
                    "type": "string",
                    "description": "Book workspace directory created by init_book.",
                },
                "characters": {
                    "type": "object",
                    "description": "Mapping of Japanese character name -> character info dict or zh_name string.",
                    "additionalProperties": True,
                },
                "terms": {
                    "type": "object",
                    "description": "Mapping of Japanese term -> term info dict or zh_name string.",
                    "additionalProperties": True,
                },
                "style_profile": {
                    "type": "object",
                    "description": "Optional whole-book narrative style profile (genre_tone, narrative_pov, dialogue_rhythm, address_rules, motifs_and_wordplay).",
                    "additionalProperties": True,
                },
                "narrative_skeleton": {
                    "type": "object",
                    "description": "Optional whole-book narrative skeleton (chapters POV/outlines, foreshadowing_items, recurring_quotes, address_shifts).",
                    "additionalProperties": True,
                },
                "lock": {
                    "type": "boolean",
                    "default": True,
                    "description": "Lock updated entries to protect them from automatic overwrites.",
                },
            },
            "required": ["work_dir"],
        },
    },
    {
        "name": "get_next_translation_batch",
        "description": (
            "Fetch the next pending chunk(s) to translate along with pre-assembled glossary, "
            "chapter summaries, rolling JP/ZH context, style principles, few-shot examples, "
            "and expected output PID schema."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {
                    "type": "string",
                    "description": "Book workspace directory created by init_book.",
                },
                "batch_chunks": {
                    "type": "integer",
                    "default": 1,
                    "description": "Number of consecutive pending chunks in one chapter to fetch.",
                },
                "chapter_href": {
                    "type": "string",
                    "description": "Optional specific chapter href to pull pending chunks from.",
                },
            },
            "required": ["work_dir"],
        },
    },
    {
        "name": "submit_translation_batch",
        "description": (
            "Submit translated Chinese paragraphs {pid: text} for a chapter batch. "
            "Validates PIDs, applies deterministic punctuation cleanup & QA checks, "
            "saves atomic checkpoint, and optionally records chapter summary."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {
                    "type": "string",
                    "description": "Book workspace directory created by init_book.",
                },
                "chapter_href": {
                    "type": "string",
                    "description": "Chapter href returned by get_next_translation_batch.",
                },
                "translations": {
                    "type": "object",
                    "description": "Mapping of paragraph ID (e.g. 'P0001') to Simplified Chinese text.",
                    "additionalProperties": {"type": "string"},
                },
                "summary": {
                    "type": "string",
                    "description": "Optional concise Chinese chapter summary (submit when finishing a chapter).",
                },
                "reject_hard_qa": {
                    "type": "boolean",
                    "default": False,
                    "description": "If true, reject paragraphs with hard QA defects instead of committing them to final.",
                },
                "chapter_updates": {
                    "type": "object",
                    "description": "Optional post-chapter dynamic ledger updates (address_shifts, recurring_quotes, new_characters, new_terms).",
                    "additionalProperties": True,
                },
            },
            "required": ["work_dir", "chapter_href", "translations"],
        },
    },
    {
        "name": "pack_translated_book",
        "description": (
            "Write all checkpointed translations back into XHTML/TXT, convert EPUB layout "
            "to horizontal-tb if enabled, generate qa_report.md, and pack final EPUB/TXT."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "work_dir": {
                    "type": "string",
                    "description": "Book workspace directory created by init_book.",
                },
                "output_path": {
                    "type": "string",
                    "description": "Optional output .epub or .txt path.",
                },
                "allow_partial": {
                    "type": "boolean",
                    "description": "Export an unfinished preview with untranslated passages listed in the QA report.",
                    "default": False,
                },
            },
            "required": ["work_dir"],
        },
    },
]


def _call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    from sumiwataru import agent_workflow

    handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
        "init_book": lambda args: agent_workflow.init_book_workspace(
            input_path=args["input_path"],
            work_dir=args.get("work_dir"),
            preset=args.get("preset", "lucid_grace"),
            strip_furigana=bool(args.get("strip_furigana", True)),
            bilingual=bool(args.get("bilingual", False)),
            chunk_max_chars=int(args.get("chunk_max_chars", 1600)),
            chunk_max_paragraphs=int(args.get("chunk_max_paragraphs", 0)),
        ),
        "get_book_status": lambda args: agent_workflow.get_workflow_status(
            work_dir=args["work_dir"],
        ),
        "scan_book_entities": lambda args: agent_workflow.scan_book_entities(
            work_dir=args["work_dir"],
            top_k=int(args.get("top_k", 30)),
        ),
        "lookup_official_lore": lambda args: agent_workflow.lookup_official_lore(
            work_dir=args["work_dir"],
            terms=args.get("terms"),
            max_workers=int(args.get("max_workers", 6)),
        ),
        "update_glossary": lambda args: agent_workflow.update_glossary_entries(
            work_dir=args["work_dir"],
            characters=args.get("characters"),
            terms=args.get("terms"),
            lock=bool(args.get("lock", True)),
            style_profile=args.get("style_profile"),
            narrative_skeleton=args.get("narrative_skeleton"),
        ),
        "get_next_translation_batch": lambda args: agent_workflow.get_next_batch(
            work_dir=args["work_dir"],
            batch_chunks=int(args.get("batch_chunks", 1)),
            chapter_href=args.get("chapter_href"),
        ),
        "submit_translation_batch": lambda args: agent_workflow.submit_translation_batch(
            work_dir=args["work_dir"],
            chapter_href=args["chapter_href"],
            translations=args["translations"],
            summary=args.get("summary"),
            reject_hard_qa=bool(args.get("reject_hard_qa", False)),
            chapter_updates=args.get("chapter_updates"),
        ),
        "pack_translated_book": lambda args: agent_workflow.pack_translated_book(
            work_dir=args["work_dir"],
            output_path=args.get("output_path"),
            allow_partial=args.get("allow_partial", False),
        ),
    }
    fn = handlers.get(name)
    if fn is None:
        raise KeyError(f"Unknown tool: {name}")
    return fn(arguments)


def _jsonrpc_result(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def handle_request(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Process a single JSON-RPC 2.0 request/notification dict and return response or None."""
    if not isinstance(msg, dict):
        return _jsonrpc_error(None, -32600, "Invalid Request")

    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}
    is_notification = "id" not in msg

    if not isinstance(method, str):
        return None if is_notification else _jsonrpc_error(req_id, -32600, "Missing method")

    if method == "initialize":
        proto = params.get("protocolVersion") if isinstance(params, dict) else None
        protocol_version = proto if isinstance(proto, str) and proto else DEFAULT_PROTOCOL_VERSION
        return _jsonrpc_result(
            req_id,
            {
                "protocolVersion": protocol_version,
                "capabilities": {
                    "tools": {"listChanged": False},
                },
                "serverInfo": {
                    "name": SERVER_NAME,
                    "title": SERVER_TITLE,
                    "version": SERVER_VERSION,
                },
            },
        )

    if method in ("notifications/initialized", "notifications/cancelled"):
        return None

    if method == "ping":
        return None if is_notification else _jsonrpc_result(req_id, {})

    if method == "tools/list":
        return _jsonrpc_result(req_id, {"tools": TOOLS_SPEC})

    if method == "tools/call":
        if not isinstance(params, dict) or not isinstance(params.get("name"), str):
            return _jsonrpc_error(req_id, -32602, "Invalid params: missing tool name")
        tool_name = params["name"]
        tool_args = params.get("arguments") or {}
        if not isinstance(tool_args, dict):
            return _jsonrpc_error(req_id, -32602, "Invalid params: arguments must be an object")

        known = {t["name"] for t in TOOLS_SPEC}
        if tool_name not in known:
            return _jsonrpc_error(req_id, -32602, f"Unknown tool: {tool_name}")

        try:
            payload = _call_tool(tool_name, tool_args)
            return _jsonrpc_result(
                req_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(payload, ensure_ascii=False, indent=2),
                        }
                    ],
                    "isError": False,
                },
            )
        except Exception as exc:
            err_payload = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
            return _jsonrpc_result(
                req_id,
                {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps(err_payload, ensure_ascii=False, indent=2),
                        }
                    ],
                    "isError": True,
                },
            )

    if is_notification:
        return None
    return _jsonrpc_error(req_id, -32601, f"Method not found: {method}")


def _configure_stdio_utf8() -> None:
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def serve_stdio(
    stdin: Any | None = None,
    stdout: Any | None = None,
) -> int:
    """Run newline-delimited JSON-RPC 2.0 MCP loop over stdin/stdout."""
    if stdin is None or stdout is None:
        _configure_stdio_utf8()
    in_stream = stdin or sys.stdin
    out_stream = stdout or sys.stdout

    while True:
        line = in_stream.readline()
        if not line:
            break
        raw = line.strip()
        if not raw:
            continue

        # Also tolerate Content-Length framing if a client uses LSP-style headers
        if raw.lower().startswith("content-length:"):
            try:
                length = int(raw.split(":", 1)[1].strip())
                while True:
                    hdr = in_stream.readline()
                    if not hdr or not hdr.strip():
                        break
                raw = in_stream.read(length).strip()
                if not raw:
                    continue
            except Exception as exc:
                err = _jsonrpc_error(None, -32700, f"Malformed Content-Length frame: {exc}")
                out_stream.write(json.dumps(err, ensure_ascii=False) + "\n")
                out_stream.flush()
                continue

        try:
            msg = json.loads(raw)
        except json.JSONDecodeError as exc:
            err = _jsonrpc_error(None, -32700, f"Parse error: {exc}")
            out_stream.write(json.dumps(err, ensure_ascii=False) + "\n")
            out_stream.flush()
            continue

        if isinstance(msg, list):
            responses = []
            for item in msg:
                resp = handle_request(item)
                if resp is not None:
                    responses.append(resp)
            if responses:
                out_stream.write(json.dumps(responses, ensure_ascii=False) + "\n")
                out_stream.flush()
        else:
            resp = handle_request(msg)
            if resp is not None:
                out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_stream.flush()

    return 0


def main() -> int:
    return serve_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
