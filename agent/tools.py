"""Tool definitions and execution sandbox for the TDS sleep agent."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import sys
from typing import Any, Awaitable, Callable
import requests


SendMessageFn = Callable[[str, str, int | None], Awaitable[dict[str, Any]]]
ReadMessagesFn = Callable[[str, int], Awaitable[dict[str, Any]]]


def _truncate(text: str, limit: int = 12000) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n\n...[truncated {len(text) - limit} chars]...\n\n{text[-half:]}"


def _resolve_workspace_path(workspace: Path, relative_path: str) -> Path:
    target = (workspace / relative_path).resolve()
    ws_resolved = workspace.resolve()
    if target != ws_resolved and ws_resolved not in target.parents:
        raise ValueError(f"Path '{relative_path}' escapes task workspace")
    return target


TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "type": "function",
        "name": "run_python",
        "description": (
            "Execute Python code in the task workspace directory. "
            "Use this to compute answers, parse files, call APIs, run data analysis, "
            "and verify your solution before submitting."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Python source code to execute."},
                "timeout_seconds": {
                    "type": "integer",
                    "description": "Execution timeout in seconds (default 60, max 180).",
                },
            },
            "required": ["code"],
        },
    },
    {
        "type": "function",
        "name": "run_shell",
        "description": "Run a shell command in the task workspace directory.",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "Shell command to execute."},
                "timeout_seconds": {
                    "type": "integer",
                    "description": "Execution timeout in seconds (default 60, max 180).",
                },
            },
            "required": ["command"],
        },
    },
    {
        "type": "function",
        "name": "read_file",
        "description": "Read a text file from the task workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path inside the task workspace."},
                "max_chars": {"type": "integer", "description": "Maximum characters to return (default 12000)."},
            },
            "required": ["path"],
        },
    },
    {
        "type": "function",
        "name": "write_file",
        "description": "Write text content to a file in the task workspace.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Relative path inside the task workspace."},
                "content": {"type": "string", "description": "Text content to write."},
            },
            "required": ["path", "content"],
        },
    },
    {
        "type": "function",
        "name": "list_files",
        "description": "List all files currently in the task workspace.",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "type": "function",
        "name": "fetch_url",
        "description": "Make an HTTP request (GET/POST/etc.) and return status code, headers, and body.",
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Target URL."},
                "method": {"type": "string", "description": "HTTP method (GET, POST, PUT, etc.). Default GET."},
                "headers": {"type": "object", "description": "Optional HTTP headers."},
                "body": {"type": "string", "description": "Optional raw request body string."},
            },
            "required": ["url"],
        },
    },
    {
        "type": "function",
        "name": "send_telegram_message",
        "description": (
            "Send a message from the user's Telegram account to 'bot' (@tdsiitmbot) "
            "or 'p2_group' (the configured Project 2 group)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["bot", "p2_group"],
                    "description": "Recipient: 'bot' for @tdsiitmbot or 'p2_group' for the P2 group.",
                },
                "text": {"type": "string", "description": "Message text to send."},
                "reply_to_msg_id": {
                    "type": "integer",
                    "description": "Optional Telegram message ID to reply to.",
                },
            },
            "required": ["target", "text"],
        },
    },
    {
        "type": "function",
        "name": "read_telegram_messages",
        "description": (
            "Read recent messages from 'bot' (@tdsiitmbot) or 'p2_group' (the configured Project 2 group) "
            "to check task context, peer discussion, or bot validation replies."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "target": {
                    "type": "string",
                    "enum": ["bot", "p2_group"],
                    "description": "Chat to read: 'bot' or 'p2_group'.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Number of recent messages to fetch (default 10, max 30).",
                },
            },
            "required": ["target"],
        },
    },
]


class ToolExecutor:
    """Executes agent tool calls scoped to a task workspace."""

    def __init__(
        self,
        workspace: Path,
        send_message_fn: SendMessageFn,
        read_messages_fn: ReadMessagesFn,
    ) -> None:
        self.workspace = workspace
        self.workspace.mkdir(parents=True, exist_ok=True)
        self._send_message_fn = send_message_fn
        self._read_messages_fn = read_messages_fn

    async def execute(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        try:
            if name == "run_python":
                return await self._run_python(
                    code=str(args.get("code", "")),
                    timeout=min(int(args.get("timeout_seconds") or 60), 180),
                )
            if name == "run_shell":
                return await self._run_shell(
                    command=str(args.get("command", "")),
                    timeout=min(int(args.get("timeout_seconds") or 60), 180),
                )
            if name == "read_file":
                return self._read_file(
                    path=str(args.get("path", "")),
                    max_chars=int(args.get("max_chars") or 12000),
                )
            if name == "write_file":
                return self._write_file(
                    path=str(args.get("path", "")),
                    content=str(args.get("content", "")),
                )
            if name == "list_files":
                return self._list_files()
            if name == "fetch_url":
                return await asyncio.to_thread(
                    self._fetch_url,
                    url=str(args.get("url", "")),
                    method=str(args.get("method") or "GET"),
                    headers=args.get("headers") or {},
                    body=args.get("body"),
                )
            if name == "send_telegram_message":
                target = str(args.get("target", "bot"))
                text = str(args.get("text", ""))
                reply_to = args.get("reply_to_msg_id")
                return await self._send_message_fn(target, text, reply_to)
            if name == "read_telegram_messages":
                target = str(args.get("target", "bot"))
                limit = min(int(args.get("limit") or 10), 30)
                return await self._read_messages_fn(target, limit)
            return {"error": f"Unknown tool: {name}"}
        except Exception as exc:
            return {"error": f"{type(exc).__name__}: {exc}"}

    async def _run_python(self, code: str, timeout: int) -> dict[str, Any]:
        script_path = self.workspace / "_agent_run.py"
        script_path.write_text(code, encoding="utf-8")

        def _run() -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, str(script_path)],
                cwd=str(self.workspace),
                capture_output=True,
                text=True,
                timeout=timeout,
            )

        proc = await asyncio.to_thread(_run)
        return {
            "exit_code": proc.returncode,
            "stdout": _truncate(proc.stdout),
            "stderr": _truncate(proc.stderr),
        }

    async def _run_shell(self, command: str, timeout: int) -> dict[str, Any]:
        def _run() -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                command,
                shell=True,
                cwd=str(self.workspace),
                capture_output=True,
                text=True,
                timeout=timeout,
            )

        proc = await asyncio.to_thread(_run)
        return {
            "exit_code": proc.returncode,
            "stdout": _truncate(proc.stdout),
            "stderr": _truncate(proc.stderr),
        }

    def _read_file(self, path: str, max_chars: int) -> dict[str, Any]:
        target = _resolve_workspace_path(self.workspace, path)
        if not target.exists():
            return {"error": f"File not found: {path}"}
        content = target.read_text(encoding="utf-8", errors="replace")
        return {"path": path, "content": _truncate(content, max_chars)}

    def _write_file(self, path: str, content: str) -> dict[str, Any]:
        target = _resolve_workspace_path(self.workspace, path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return {"path": path, "bytes_written": len(content.encode("utf-8"))}

    def _list_files(self) -> dict[str, Any]:
        files = [
            str(p.relative_to(self.workspace)).replace("\\", "/")
            for p in self.workspace.rglob("*")
            if p.is_file() and p.name != "_agent_run.py"
        ]
        return {"files": sorted(files)}

    def _fetch_url(
        self,
        url: str,
        method: str,
        headers: dict[str, str],
        body: str | None,
    ) -> dict[str, Any]:
        resp = requests.request(
            method=method.upper(),
            url=url,
            headers=headers,
            data=body,
            timeout=30,
        )
        return {
            "status_code": resp.status_code,
            "headers": dict(resp.headers),
            "body": _truncate(resp.text),
        }
