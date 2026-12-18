"""Shared Claudex runtime used by the CLI and local workspace UI."""

from __future__ import annotations

import os
import queue
import threading
import uuid

import claude_ai_client as client
from claudex_config import EFFORT_LEVELS, load_settings


class ClaudexRuntime:
    """Own one workspace, session, model, and streaming agent connection."""

    def __init__(self, work_dir: str | None = None, model: str = "sonnet",
                 account: str | None = None):
        self.work_dir = os.path.abspath(work_dir or os.getcwd())
        self.model = client.resolve_model(model)
        self.credentials = client.CredentialManager()
        self.account = account
        self.session = {"conv_id": None, "created": False}
        self._lock = threading.Lock()

    def authenticate(self, auto_fetch: bool = False) -> bool:
        if self.credentials.load(account=self.account):
            if not self.credentials.ensure_org_id():
                raise RuntimeError(
                    "Account is missing org_id and it could not be resolved. "
                    "Re-import cookies containing lastActiveOrg."
                )
            return self.credentials.is_valid()
        if self.credentials.load_error:
            raise RuntimeError(self.credentials.load_error)
        settings = load_settings()
        if auto_fetch or settings.get("auto_fetch_browser"):
            if self.credentials.auto_fetch(account=self.account):
                if not self.credentials.ensure_org_id():
                    raise RuntimeError("Could not resolve org_id for this account.")
                return self.credentials.is_valid()
            return False
        raise RuntimeError(
            "No saved Claude session. Import cookies with "
            "`python claude_ai_client.py --import-cookies FILE`, then select an "
            "account with --account NAME (or set auto_fetch_browser=true)."
        )

    def set_workspace(self, path: str) -> str:
        target = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(target):
            raise ValueError(f"Not a directory: {target}")
        self.work_dir = target
        return target

    def new_session(self) -> None:
        self.session = {"conv_id": None, "created": False}

    def project_tree(self, path: str = ".") -> dict:
        result = client.list_dir(path, base_dir=self.work_dir)
        return result

    def read_project_file(self, path: str) -> dict:
        return client.read_file(path, base_dir=self.work_dir)

    def git_diff(self) -> str:
        try:
            result = client.subprocess.run(
                ["git", "diff", "--", "."],
                cwd=self.work_dir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=30,
            )
            return result.stdout or result.stderr
        except Exception as exc:
            return f"git diff unavailable: {exc}"

    def send(self, message: str, event_queue: queue.Queue, images: list[str] | None = None) -> None:
        """Stream one real Claude response into an event queue for any UI."""
        with self._lock:
            clean, mention_context, mention_images = client.parse_at_mentions(
                message, base_dir=self.work_dir
            )
            prompt = clean
            context = mention_context
            if client._needs_file_context(clean):
                files = client.read_folder(".", base_dir=self.work_dir)
                context = "\n".join(filter(None, [context, client.build_context_block(files)]))
            instructions = client.load_claude_md(self.work_dir)
            if instructions:
                context = "\n".join(filter(None, [instructions, context]))
            if context:
                prompt = f"{context}\n\nUser request: {clean}"

            attachments, api_files = [], []
            image_paths = list(images or []) + mention_images
            if image_paths:
                attachments, api_files, errors = client._upload_images(
                    self.credentials, image_paths
                )
                for error in errors:
                    event_queue.put({"type": "error", "message": error})

            event_queue.put({"type": "status", "message": "Claudex is thinking"})

            settings = load_settings()
            enable_reasoning = bool(settings.get("reasoning", True))
            effort = str(settings.get("reasoning_effort") or "high").lower()
            if effort not in EFFORT_LEVELS:
                effort = "high"

            def on_text(text: str) -> None:
                event_queue.put({"type": "text", "text": text})

            def on_thinking(text: str) -> None:
                event_queue.put({"type": "thinking", "thinking": text})

            response, error = client._stream(
                self.credentials,
                prompt,
                self.model,
                self.session,
                silent=True,
                attachments=attachments,
                files=api_files,
                enable_reasoning=enable_reasoning,
                effort=effort,
                on_text=on_text,
                on_thinking=on_thinking,
            )
            if error:
                event_queue.put({"type": "error", "message": error})
            elif response:
                written = client._auto_write_blocks(response, self.work_dir)
                if written:
                    event_queue.put({
                        "type": "files",
                        "files": [os.path.relpath(path, self.work_dir) for path in written],
                    })
            event_queue.put({"type": "done"})
