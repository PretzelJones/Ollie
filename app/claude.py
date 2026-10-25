"""One place that runs headless Claude Code (`claude -p`) on the owner's subscription."""
from __future__ import annotations

import json
import os
import subprocess
import threading
from dataclasses import dataclass

from .config import Settings

_lock = threading.Lock()   # one Claude run at a time: keeps the subscription's usage gentle


@dataclass
class ClaudeReply:
    text: str
    input_tokens: int
    output_tokens: int


def run_claude(settings: Settings, prompt: str, *, cwd: str, model: str, tools: str = "", allowed: str | None = None,
               system_prompt: str | None = None, max_turns: int = 12, effort: str | None = None,
               timeout: int | None = None, runner=None, environ=None) -> ClaudeReply:
    """tools="" means no built-in tools at all; tools="Read" plus allowed="Read" lets it open files. Raises RuntimeError
    with a short human-readable reason on any failure. The login token goes only in the child's environment."""
    runner = runner or subprocess.run
    environ = environ if environ is not None else os.environ
    settings.claude_home.mkdir(parents=True, exist_ok=True)
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(settings.claude_home), "LANG": "C.UTF-8",
           "CLAUDE_CODE_OAUTH_TOKEN": environ["CLAUDE_CODE_OAUTH_TOKEN"],
           "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_TELEMETRY": "1"}
    cmd = [settings.claude_bin, "-p", prompt, "--output-format", "json", "--model", model, "--tools", tools,
           "--max-turns", str(max_turns), "--no-session-persistence", "--disable-slash-commands"]
    if allowed:
        cmd += ["--allowedTools", allowed]
    if system_prompt:
        cmd += ["--system-prompt", system_prompt]
    if effort:
        cmd += ["--effort", effort]
    with _lock:
        try:
            proc = runner(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout or settings.claude_timeout)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"Claude took longer than {timeout or settings.claude_timeout}s")
    try:
        data = json.loads(proc.stdout)
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("is_error"):     # e.g. "Not logged in": show Claude's own words
        raise RuntimeError("Claude reported an error: " + str(data.get("result", ""))[:200])
    if proc.returncode != 0:
        raise RuntimeError("Claude exited with an error: " + (proc.stderr or "")[:200].strip())
    if not isinstance(data, dict):
        raise RuntimeError("Claude's answer was not readable")
    u = data.get("usage") or {}
    tokens_in = int(u.get("input_tokens", 0)) + int(u.get("cache_creation_input_tokens", 0)) + int(u.get("cache_read_input_tokens", 0))
    return ClaudeReply(str(data.get("result", "")), tokens_in, int(u.get("output_tokens", 0)))


def extract_json(text: str):
    """Pull the first JSON object out of a reply that may be wrapped in a code fence or chatter."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("the reply had no JSON object")
    return json.loads(text[start:end + 1])
