"""Minimal zero-dependency MCP JSON-RPC 2.0 stdio server & config generator for Desk MCP tools."""
from __future__ import annotations

import json
import os
import sys
from typing import Any, Callable

MCP_PROTOCOL_VERSION = "2024-11-05"
REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def build_mcp_config(
    *,
    db_path: str,
    demo: bool = False,
    python_executable: str | None = None,
    repo_root: str | None = None,
) -> dict[str, Any]:
    """Build standard MCP JSON config mapping all 3 read-only Desk MCP servers."""
    py = python_executable or sys.executable or "python3"
    root = os.path.abspath(repo_root or REPO_ROOT)
    abs_db = os.path.abspath(db_path)
    base_env = {"PYTHONPATH": root}

    mkt_args = ["-m", "desk.mcp_servers.mcp_market_data", "--db-path", abs_db]
    news_args = ["-m", "desk.mcp_servers.mcp_news_web"]
    if demo:
        mkt_args.append("--demo")
        news_args.append("--demo")

    return {
        "mcpServers": {
            "mcp_market_data": {
                "command": py,
                "args": mkt_args,
                "env": dict(base_env),
            },
            "mcp_journal": {
                "command": py,
                "args": ["-m", "desk.mcp_servers.mcp_journal", "--db-path", abs_db],
                "env": dict(base_env),
            },
            "mcp_news_web": {
                "command": py,
                "args": news_args,
                "env": dict(base_env),
            },
        }
    }


def write_mcp_config_file(
    config_path: str,
    *,
    db_path: str,
    demo: bool = False,
    python_executable: str | None = None,
    repo_root: str | None = None,
) -> str:
    """Write Desk MCP config JSON to disk atomically and return its absolute path."""
    abs_cfg = os.path.abspath(config_path)
    cfg_dir = os.path.dirname(abs_cfg)
    if cfg_dir:
        os.makedirs(cfg_dir, exist_ok=True)
    payload = build_mcp_config(
        db_path=db_path,
        demo=demo,
        python_executable=python_executable,
        repo_root=repo_root,
    )
    tmp_path = f"{abs_cfg}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
    os.replace(tmp_path, abs_cfg)
    return abs_cfg


def handle_jsonrpc_message(
    msg: dict[str, Any],
    *,
    server_name: str,
    tools: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Handle one MCP JSON-RPC 2.0 request and return a response dict (None for notifications)."""
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

    if not isinstance(method, str):
        if req_id is None:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32600, "message": "Invalid Request"},
        }

    # Notifications have no id and expect no reply
    if method.startswith("notifications/") or req_id is None:
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": server_name, "version": "1.0.0"},
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        tool_defs = [
            {
                "name": name,
                "description": spec.get("description", ""),
                "inputSchema": spec.get(
                    "inputSchema",
                    {"type": "object", "properties": {}, "additionalProperties": False},
                ),
            }
            for name, spec in tools.items()
        ]
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tool_defs}}

    if method == "tools/call":
        tool_name = params.get("name")
        args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        spec = tools.get(str(tool_name))
        if spec is None:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Unknown tool: {tool_name}"},
            }
        handler: Callable[[dict[str, Any]], Any] = spec["handler"]
        try:
            result_obj = handler(args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps(result_obj, default=str)}
                    ],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio_server(
    *,
    server_name: str,
    tools: dict[str, dict[str, Any]],
    in_stream: Any = None,
    out_stream: Any = None,
) -> None:
    """Serve newline-delimited JSON-RPC 2.0 MCP requests over stdin/stdout."""
    inp = in_stream or sys.stdin
    out = out_stream or sys.stdout
    for raw_line in inp:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except Exception:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
            out.write(json.dumps(err) + "\n")
            out.flush()
            continue
        if not isinstance(msg, dict):
            continue
        resp = handle_jsonrpc_message(msg, server_name=server_name, tools=tools)
        if resp is not None:
            out.write(json.dumps(resp, default=str) + "\n")
            out.flush()
