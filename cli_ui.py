"""
cli_ui.py — Claude Code-style terminal input for CLAUDEX.

Boxed prompt, slash-command menu, @ path completion, image paste (Alt+V / Ctrl+V).
Falls back to plain input() if prompt_toolkit is not installed.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

SLASH_COMMANDS = [
    ("help",        "Show help"),
    ("clear",       "New conversation (empty context)"),
    ("compact",     "Summarize conversation to free context"),
    ("model",       "Switch model"),
    ("models",      "List models"),
    ("permissions", "Show / set permission mode"),
    ("plan",        "Switch to plan mode"),
    ("thinking",    "Show / change thinking mode"),
    ("effort",      "Set thinking effort"),
    ("auto",        "Toggle manual/auto approvals"),
    ("project",     "Toggle whole-project mode"),
    ("init",        "Create CLAUDE.md for this project"),
    ("memory",      "Show project CLAUDE.md"),
    ("context",     "Show staged files / image chips"),
    ("cost",        "Session stats"),
    ("cd",          "Change working directory"),
    ("ls",          "List directory"),
    ("file",        "Stage a file"),
    ("folder",      "Stage a folder"),
    ("image",       "Attach an image file"),
    ("save",        "Write code blocks from last reply"),
    ("config",      "Show session config"),
    ("doctor",      "Check credentials and HTTP client"),
    ("clear-session", "Wipe saved claude.ai credentials"),
    ("account",     "Show / switch saved account"),
    ("accounts",    "List saved cookie accounts"),
    ("import-cookies", "Import cookie file"),
    ("settings",    "Show / change settings"),
    ("exit",        "Quit"),
]

PERMISSION_MODES = ("default", "acceptEdits", "plan", "bypassPermissions")
MODE_LABELS = {
    "default":            "default",
    "acceptEdits":        "accept edits",
    "plan":               "plan",
    "bypassPermissions":  "bypass permissions",
}


def cycle_permission_mode(current: str) -> str:
    i = PERMISSION_MODES.index(current) if current in PERMISSION_MODES else 0
    return PERMISSION_MODES[(i + 1) % len(PERMISSION_MODES)]


def save_clipboard_image() -> str | None:
    """Save a clipboard bitmap to a temp PNG. Windows uses WinForms; others try PIL."""
    dest = os.path.join(tempfile.gettempdir(), "claudex_clipboard.png")
    if sys.platform == "win32":
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            "$img = [System.Windows.Forms.Clipboard]::GetImage(); "
            "if ($null -eq $img) { exit 2 }; "
            f"$img.Save('{dest.replace(chr(39), chr(39)+chr(39))}', "
            "[System.Drawing.Imaging.ImageFormat]::Png); "
            "exit 0"
        )
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, timeout=15,
            )
            if r.returncode == 0 and os.path.isfile(dest) and os.path.getsize(dest) > 0:
                return dest
        except Exception:
            return None
        return None
    try:
        from PIL import ImageGrab
        img = ImageGrab.grabclipboard()
        if img is None:
            return None
        img.save(dest, "PNG")
        return dest if os.path.isfile(dest) else None
    except Exception:
        return None


try:
    from prompt_toolkit import PromptSession
    from prompt_toolkit.auto_suggest import AutoSuggestFromHistory
    from prompt_toolkit.completion import Completer, Completion, PathCompleter, merge_completers
    from prompt_toolkit.document import Document
    from prompt_toolkit.formatted_text import HTML, StyleAndTextTuples
    from prompt_toolkit.history import FileHistory
    from prompt_toolkit.key_binding import KeyBindings
    from prompt_toolkit.styles import Style
    HAS_PT = True
except ImportError:
    HAS_PT = False
    PromptSession = None  # type: ignore
    Completer = object      # type: ignore
    Completion = None       # type: ignore
    PathCompleter = None    # type: ignore
    merge_completers = None # type: ignore
    Document = None         # type: ignore
    HTML = None             # type: ignore
    StyleAndTextTuples = None  # type: ignore
    FileHistory = None      # type: ignore
    KeyBindings = None      # type: ignore
    Style = None            # type: ignore


class SlashCompleter(Completer):
    def get_completions(self, document: Document, complete_event):
        text = document.text_before_cursor
        if not text.startswith("/"):
            return
        if " " in text:
            return
        prefix = text[1:].lower()
        for name, desc in SLASH_COMMANDS:
            if name.startswith(prefix):
                yield Completion(
                    name, start_position=-len(prefix),
                    display=f"/{name}", display_meta=desc,
                )


class AtPathCompleter(Completer):
    def __init__(self, get_cwd):
        self.get_cwd = get_cwd
        self._paths = PathCompleter(expanduser=True)

    def get_completions(self, document: Document, complete_event):
        text = document.text_before_cursor
        at = text.rfind("@")
        if at < 0:
            return
        fragment = text[at + 1:]
        if " " in fragment or "\n" in fragment:
            return
        cwd = self.get_cwd()
        dummy = Document(fragment, cursor_position=len(fragment))
        # PathCompleter uses os.getcwd(); temporarily chdir
        old = os.getcwd()
        try:
            os.chdir(cwd)
            for c in self._paths.get_completions(dummy, complete_event):
                yield c
        finally:
            os.chdir(old)


def _history_path() -> str:
    from claudex_config import config_dir
    root = config_dir()
    os.makedirs(root, exist_ok=True)
    return os.path.join(root, "input_history")


PT_STYLE = Style.from_dict({
    "frame.border":     "#888888",
    "prompt":           "#d97706 bold",
    "placeholder":      "#666666",
    "bottom-toolbar":   "bg:#1a1a1a #a3a3a3",
    "bottom-toolbar.em": "#f59e0b",
}) if HAS_PT else None


class ClaudeCodePrompt:
    """Interactive input matching Claude Code's boxed prompt + footer."""

    def __init__(self, get_state):
        """
        get_state() -> dict with keys:
          cwd, model, mode, staged, images, on_image(path), cycle_mode()
        """
        self.get_state = get_state
        self.pasted_images: list[str] = []
        self._session = None
        if HAS_PT:
            self._session = PromptSession(
                history=FileHistory(_history_path()),
                auto_suggest=AutoSuggestFromHistory(),
                completer=merge_completers([
                    SlashCompleter(),
                    AtPathCompleter(lambda: self.get_state()["cwd"]),
                ]),
                complete_while_typing=True,
                key_bindings=self._bindings(),
                style=PT_STYLE,
                multiline=True,
            )

    def _bindings(self):
        kb = KeyBindings()

        @kb.add("enter")
        def _(event):
            event.current_buffer.validate_and_handle()

        @kb.add("escape", "enter")  # Alt+Enter / Option+Enter
        @kb.add("c-j")
        def _(event):
            event.current_buffer.insert_text("\n")

        @kb.add("s-tab")
        def _(event):
            st = self.get_state()
            st["cycle_mode"]()

        @kb.add("c-v")
        def _(event):
            if not self._try_paste_image(event):
                event.current_buffer.paste_clipboard_data(
                    event.app.clipboard.get_data()
                )

        @kb.add("escape", "v")  # Alt+V
        def _(event):
            if not self._try_paste_image(event):
                event.app.current_buffer.insert_text("[no image on clipboard]")

        return kb

    def _try_paste_image(self, event) -> bool:
        path = save_clipboard_image()
        if not path:
            return False
        st = self.get_state()
        n = st["on_image"](path)
        event.current_buffer.insert_text(f"[Image #{n}]")
        return True

    def _bottom_toolbar(self):
        st = self.get_state()
        cwd = st["cwd"]
        home = os.path.expanduser("~")
        if cwd.startswith(home):
            shown = "~" + cwd[len(home):]
        else:
            shown = cwd
        model = st["model"]
        short = model.split("-")[1] if "-" in model else model
        mode = MODE_LABELS.get(st["mode"], st["mode"])
        chips = []
        if st.get("images"):
            chips.append(f"{len(st['images'])} image(s)")
        if st.get("staged"):
            chips.append(f"{st['staged']} staged")
        extra = ("  ·  " + "  ·  ".join(chips)) if chips else ""
        return HTML(
            f"<b>{shown}</b>   {short}   <em>{mode}</em>{extra}"
            f"     <i>tab complete  ·  alt+v image  ·  shift+tab mode  ·  ! shell</i>"
        )

    def read(self) -> str:
        if not HAS_PT or self._session is None:
            return self._plain_read()
        try:
            return self._session.prompt(
                HTML("<prompt>❯ </prompt>"),
                placeholder=HTML("<placeholder>  Type a task, @file, /command, or paste an image</placeholder>"),
                bottom_toolbar=self._bottom_toolbar,
                rprompt="",
            ).strip()
        except EOFError:
            return "exit"
        except KeyboardInterrupt:
            return ""

    def _plain_read(self) -> str:
        st = self.get_state()
        cwd_short = os.path.basename(st["cwd"]) or st["cwd"]
        badge = ""
        if st.get("images"):
            badge += f" [{len(st['images'])} img]"
        if st.get("staged"):
            badge += f" [{st['staged']} staged]"
        try:
            return input(f"  {cwd_short}{badge} ❯ ").strip()
        except (EOFError, KeyboardInterrupt):
            return "exit"


def print_welcome(model: str, work_dir: str):
    art = r"""
  ▐▛███▜▌   CLAUDEX
▝▜█████▛▘   claude.ai session · local tools
  ▘▘ ▝▝
"""
    orange = "\033[38;5;208m"
    grey = "\033[38;5;245m"
    reset = "\033[0m"
    if not sys.stdout.isatty():
        orange = grey = reset = ""
    for line in art.split("\n"):
        print(f"{orange}{line}{reset}")
    cwd = work_dir
    home = os.path.expanduser("~")
    if cwd.startswith(home):
        cwd = "~" + cwd[len(home):]
    short = model
    print(f"  {grey}{short}{reset}  ·  {cwd}")
    print()
    print(f"  {grey}Tips:{reset}  @path to mention a file or image   /help for commands")
    print(f"         {grey}Alt+V (or Ctrl+V) paste screenshot   !cmd for shell mode{reset}")
    print(f"         {grey}Shift+Tab cycles permission mode{reset}")
    print()
