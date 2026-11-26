"""One interface to Claude with two backends.

- "claude-code": runs `claude -p` (Claude Code). Uses your Claude Pro/Max subscription
  when you're logged in. Default.
- "api": the Anthropic API via the `anthropic` SDK. Needs ANTHROPIC_API_KEY; billed per token.

complete(..., schema=None) returns text (streamed to the terminal if stream=True).
complete(..., schema={...}) returns a dict that matches the JSON schema.
"""

from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import anthropic

MODEL = "claude-opus-5-5"
BACKENDS = ("claude-code", "api")


# --------------------------------------------------------------------------- claude -p

def find_claude_cli() -> str:
    """Locate the Claude Code CLI: $CLAUDE_BIN, PATH, or the VS Code extension's binary."""
    if (env := os.getenv("CLAUDE_BIN")) and Path(env).is_file():
        return env
    if found := shutil.which("claude"):
        return found
    candidates = []
    for ext_dir in ("~/.vscode/extensions", "~/.vscode-server/extensions", "~/.cursor/extensions"):
        candidates += glob.glob(os.path.expanduser(f"{ext_dir}/anthropic.claude-code-*/resources/native-binary/claude"))
    if candidates:
        return max(candidates, key=os.path.getmtime)  # newest extension version
    raise RuntimeError(
        "Claude Code CLI not found. Install it (https://code.claude.com) or set CLAUDE_BIN, "
        "or use --backend api with an ANTHROPIC_API_KEY."
    )


def _claude_code(system: str, prompt: str, effort: str, schema: dict | None, stream: bool):
    cmd = [
        find_claude_cli(), "-p",
        "--model", MODEL,
        "--effort", effort,
        "--system-prompt", system,
        "--tools", "",                 # pure text generation: no file/shell/web tools
        "--strict-mcp-config",         # ...and no MCP servers
        "--disable-slash-commands",
        "--setting-sources", "",       # ignore user/project settings and hooks
        "--no-session-persistence",
    ]
    if schema:
        cmd += ["--output-format", "json", "--json-schema", json.dumps(schema)]
    else:
        cmd += ["--output-format", "stream-json", "--verbose", "--include-partial-messages"]

    # Without this, a set ANTHROPIC_API_KEY would be billed instead of your subscription.
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}

    # Run from a neutral directory so no CLAUDE.md or project context leaks in.
    with tempfile.TemporaryDirectory() as cwd:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env, text=True, encoding="utf-8",
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        proc.stdin.write(prompt)
        proc.stdin.close()

        streamed: list[str] = []
        result: dict | None = None
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event.get("type") == "stream_event":
                delta = event.get("event", {}).get("delta", {})
                if delta.get("type") == "text_delta":
                    if stream:
                        print(delta["text"], end="", flush=True)
                    streamed.append(delta["text"])
            elif event.get("type") == "result":
                result = event
        stderr = proc.stderr.read()
        proc.wait()
    if stream:
        print()

    if result is None or result.get("is_error") or proc.returncode != 0:
        detail = (result or {}).get("result") or stderr.strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"claude -p failed: {detail}")
    if result.get("stop_reason") == "max_tokens":
        print("[warning] output hit the length limit and may be cut off")
    if schema:
        out = result.get("structured_output")
        if out is None:
            raise RuntimeError("claude -p returned no structured output")
        return out
    return result.get("result") or "".join(streamed)


# --------------------------------------------------------------------------- API

def _api(system: str, prompt: str, effort: str, schema: dict | None, stream: bool):
    client = anthropic.Anthropic()
    kwargs = dict(
        model=MODEL,
        system=system,
        thinking={"type": "adaptive"},
        output_config={"effort": effort},
        # Server-side fallbacks: if the model declines for a policy reason, the API
        # retries on Anthropic's default fallback model within the same call.
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        messages=[{"role": "user", "content": prompt}],
    )
    if schema:
        kwargs["output_config"] = {**kwargs["output_config"],
                                   "format": {"type": "json_schema", "schema": schema}}

    # Stream so long generations don't hit HTTP timeouts.
    with client.beta.messages.stream(max_tokens=64000, **kwargs) as s:
        for text in s.text_stream:
            if stream and not schema:
                print(text, end="", flush=True)
        message = s.get_final_message()
    if stream and not schema:
        print()

    if message.stop_reason == "refusal":
        raise RuntimeError("The request was declined (stop_reason=refusal).")
    if message.stop_reason == "max_tokens":
        print("[warning] output hit max_tokens and may be cut off")
    text = "".join(b.text for b in message.content if b.type == "text")
    return json.loads(text) if schema else text


def complete(system: str, prompt: str, *, effort: str = "high", backend: str = "claude-code",
             schema: dict | None = None, stream: bool = False):
    if backend == "claude-code":
        return _claude_code(system, prompt, effort, schema, stream)
    if backend == "api":
        return _api(system, prompt, effort, schema, stream)
    raise ValueError(f"unknown backend {backend!r}")
