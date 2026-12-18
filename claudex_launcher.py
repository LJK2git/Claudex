"""Claudex launcher: gateway-backed Claude Code when installed, legacy CLI otherwise."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
import urllib.request

from claude_ai_client import CLAUDEX_BANNER, orange, grey
from claudex_config import load_settings


ROOT = os.path.dirname(os.path.abspath(__file__))


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _gateway_ready(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1) as response:
            return response.status == 200
    except Exception:
        return False


def _print_banner():
    print(orange(CLAUDEX_BANNER.rstrip()))
    print(grey("  agentic coding assistant · Claudex Gateway"))
    print()


def _run_legacy(args):
    print(grey("  Claude Code was not found; starting the native Claudex CLI."))
    return subprocess.call([sys.executable, os.path.join(ROOT, "claude_ai_client.py"), *args])


def _find_claude_code() -> str | None:
    """Find the real Claude Code binary, skipping e.g. unofficial chat CLIs."""
    names = ["claude"]
    if sys.platform == "win32":
        names = ["claude.exe", "claude.cmd", "claude.bat"]

    candidates = []
    for directory in os.environ.get("PATH", "").split(os.pathsep):
        if not directory:
            continue
        for name in names:
            candidate = os.path.join(directory, name)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                candidates.append(candidate)
    for candidate in (
        os.path.expanduser("~/.claude/local/claude"),
        "/usr/local/bin/claude",
        "/opt/homebrew/bin/claude",
        "/run/current-system/sw/bin/claude",
    ):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            candidates.append(candidate)

    seen = set()
    for candidate in candidates:
        real = os.path.realpath(candidate)
        if real in seen:
            continue
        seen.add(real)
        try:
            proc = subprocess.run(
                [candidate, "--version"],
                capture_output=True, text=True, timeout=5,
            )
        except Exception:
            continue
        output = (proc.stdout or "") + (proc.stderr or "")
        if "Claude Code" in output:
            return candidate
    return None


def main():
    claude = _find_claude_code()
    if not claude:
        return _run_legacy(sys.argv[1:])

    _print_banner()
    settings = load_settings()
    thinking = "on" if settings.get("reasoning", True) else "off"
    effort = settings.get("reasoning_effort", "high")
    port = _free_port()
    gateway = subprocess.Popen([
        sys.executable,
        os.path.join(ROOT, "claudex_gateway.py"),
        "--port",
        str(port),
        "--cwd",
        os.getcwd(),
    ])
    try:
        deadline = time.time() + 15
        while time.time() < deadline and not _gateway_ready(port):
            time.sleep(0.1)
        if not _gateway_ready(port):
            print("  Claudex Gateway failed to start; falling back to native CLI.")
            return _run_legacy(sys.argv[1:])
        print(f"  ✓ Claudex Gateway: http://127.0.0.1:{port}")
        print(f"  ✓ Frontend: Claude Code ({claude})")
        print(f"  ✓ Thinking: {thinking}  (effort: {effort})")
        print(f"  ✓ Reasoning summaries: shown in Claude Code as thinking")
        print()
        env = os.environ.copy()
        env["ANTHROPIC_BASE_URL"] = f"http://127.0.0.1:{port}"
        env.setdefault("ANTHROPIC_API_KEY", "claudex-local")
        return subprocess.call([claude, *sys.argv[1:]], cwd=os.getcwd(), env=env)
    finally:
        gateway.terminate()
        try:
            gateway.wait(timeout=5)
        except subprocess.TimeoutExpired:
            gateway.kill()


if __name__ == "__main__":
    raise SystemExit(main())