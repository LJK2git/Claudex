"""Anthropic-compatible local gateway for Claude Code or other clients.

The gateway exposes the documented Messages API shape and delegates model
communication to the existing Claudex runtime. It intentionally binds to
localhost only.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from claudex_core import ClaudexRuntime
import claude_ai_client as client


def _gateway_model(requested) -> str:
    """Map Claude Code model IDs (often newer) to a claude.ai model."""
    requested = str(requested or "sonnet").strip()
    resolved = client.resolve_model(requested)
    if resolved in client.MODEL_ALIASES.values():
        return resolved
    low = requested.lower()
    if "haiku" in low:
        return client.MODEL_ALIASES["haiku"]
    if "opus" in low:
        return client.MODEL_ALIASES["opus"]
    if "sonnet" in low:
        return client.MODEL_ALIASES["sonnet"]
    return client.MODEL_ALIASES.get(resolved, resolved)


def _text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(
            block.get("text", "")
            for block in value
            if isinstance(block, dict) and block.get("type") == "text"
        )
    return ""


def _prompt_from_request(payload: dict) -> str:
    parts = []
    system = _text(payload.get("system", ""))
    if system:
        parts.append(f"System instructions:\n{system}")
    for message in payload.get("messages", []):
        content = _text(message.get("content", ""))
        if content:
            parts.append(f"{message.get('role', 'user').title()}:\n{content}")
    return "\n\n".join(parts)


class GatewayHandler(BaseHTTPRequestHandler):
    runtime: ClaudexRuntime | None = None

    def _json_body(self) -> dict:
        size = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(size) or b"{}")

    def _write_json(self, value, status=200):
        body = json.dumps(value).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/health":
            return self._write_json({"ok": True, "service": "claudex-gateway"})
        if path == "/v1/models":
            return self._write_json({
                "object": "list",
                "data": [
                    {"id": model, "object": "model", "owned_by": "claudex"}
                    for model in ("sonnet", "haiku", "opus")
                ],
            })
        self.send_error(404)

    def do_POST(self):
        path = urlsplit(self.path).path.rstrip("/") or "/"
        if path == "/v1/messages/count_tokens":
            try:
                payload = self._json_body()
                prompt = _prompt_from_request(payload)
                return self._write_json({"input_tokens": max(1, len(prompt) // 4)})
            except Exception:
                return self._write_json({"input_tokens": 0})
        if path != "/v1/messages":
            return self.send_error(404)
        try:
            payload = self._json_body()
            if not payload.get("messages"):
                return self._write_json({"error": {
                    "type": "invalid_request_error",
                    "message": "messages is required",
                }}, 400)
            if self.runtime is None:
                return self._write_json({"error": {
                    "type": "server_error",
                    "message": "runtime unavailable",
                }}, 503)
            requested_model = payload.get("model", "sonnet")
            model = _gateway_model(requested_model)
            self.runtime.model = model
            prompt = _prompt_from_request(payload)
            if payload.get("stream"):
                return self._stream_response(prompt, model)
            return self._complete_response(prompt, model)
        except Exception as exc:
            return self._write_json({"error": {
                "type": "server_error", "message": str(exc),
            }}, 500)

    def _events(self, prompt):
        events = queue.Queue()
        threading.Thread(
            target=self.runtime.send,
            args=(prompt, events),
            daemon=True,
        ).start()
        while True:
            event = events.get()
            yield event
            if event.get("type") == "done":
                return

    def _complete_response(self, prompt, model):
        text_parts = []
        thinking_parts = []
        error = None
        for event in self._events(prompt):
            if event.get("type") == "text":
                text_parts.append(event.get("text", ""))
            elif event.get("type") == "thinking":
                thinking_parts.append(event.get("thinking", ""))
            elif event.get("type") == "error":
                error = event.get("message")
        if error:
            return self._write_json({"error": {
                "type": "api_error", "message": error,
            }}, 502)
        content = []
        thinking = "".join(thinking_parts).strip()
        if thinking:
            content.append({
                "type": "thinking",
                "thinking": thinking,
                "signature": "claudex",
            })
        content.append({"type": "text", "text": "".join(text_parts)})
        return self._write_json({
            "id": "msg_" + uuid.uuid4().hex,
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": content,
            "stop_reason": "end_turn",
            "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 0},
        })

    def _stream_response(self, prompt, model):
        message_id = "msg_" + uuid.uuid4().hex
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        def send(event, data):
            self.wfile.write(
                f"event: {event}\ndata: {json.dumps(data)}\n\n".encode("utf-8")
            )
            self.wfile.flush()

        send("message_start", {"type": "message_start", "message": {
            "id": message_id,
            "type": "message",
            "role": "assistant",
            "model": model,
            "content": [],
            "stop_reason": None,
        }})

        current = {"kind": None, "index": 0, "next": 0}

        def close_current():
            if current["kind"] is None:
                return
            index = current["index"]
            if current["kind"] == "thinking":
                send("content_block_delta", {
                    "type": "content_block_delta",
                    "index": index,
                    "delta": {"type": "signature_delta", "signature": "claudex"},
                })
            send("content_block_stop", {
                "type": "content_block_stop", "index": index,
            })
            current["kind"] = None

        def ensure_block(kind):
            if current["kind"] == kind:
                return current["index"]
            close_current()
            index = current["next"]
            current["next"] += 1
            current["index"] = index
            current["kind"] = kind
            if kind == "thinking":
                block = {"type": "thinking", "thinking": "", "signature": ""}
            else:
                block = {"type": "text", "text": ""}
            send("content_block_start", {
                "type": "content_block_start",
                "index": index,
                "content_block": block,
            })
            return index

        try:
            for event in self._events(prompt):
                etype = event.get("type")
                if etype == "thinking":
                    text = event.get("thinking") or ""
                    if text:
                        index = ensure_block("thinking")
                        send("content_block_delta", {
                            "type": "content_block_delta",
                            "index": index,
                            "delta": {
                                "type": "thinking_delta",
                                "thinking": text,
                            },
                        })
                elif etype == "text":
                    text = event.get("text") or ""
                    if text:
                        index = ensure_block("text")
                        send("content_block_delta", {
                            "type": "content_block_delta",
                            "index": index,
                            "delta": {"type": "text_delta", "text": text},
                        })
                elif etype == "error":
                    send("error", {"type": "error", "error": {
                        "type": "api_error",
                        "message": event.get("message", "Unknown error"),
                    }})
        finally:
            close_current()
        send("message_delta", {"type": "message_delta", "delta": {
            "stop_reason": "end_turn", "stop_sequence": None,
        }, "usage": {"output_tokens": 0}})
        send("message_stop", {"type": "message_stop"})

    def log_message(self, *_args):
        return


def create_server(host="127.0.0.1", port=0, work_dir=None, account=None):
    runtime = ClaudexRuntime(work_dir=work_dir, account=account)
    if not runtime.authenticate():
        raise RuntimeError("Claude authentication failed. Re-import cookies for the account.")
    GatewayHandler.runtime = runtime
    return ThreadingHTTPServer((host, port), GatewayHandler)


def main():
    parser = argparse.ArgumentParser(description="Claudex Anthropic-compatible gateway")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8787)
    parser.add_argument("--cwd", default=os.getcwd())
    parser.add_argument("--account", default=os.environ.get("CLAUDEX_ACCOUNT"),
                        help="saved Claudex account to use")
    args = parser.parse_args()
    server = create_server(args.host, args.port, args.cwd, account=args.account)
    print(f"Claudex Gateway listening on http://{args.host}:{server.server_port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()