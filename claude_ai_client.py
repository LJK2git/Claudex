#!/usr/bin/env python3
"""
CLAUDEX — Agentic CLI for Claude.ai
Reverse-engineered REST/SSE client with a full tool-calling loop.

Claude autonomously:
  - Lists and navigates the filesystem
  - Reads files
  - Writes / creates files
  - Searches across files
  - Moves / deletes files
  - Runs shell commands (with user confirmation)
  - Iterates until the task is complete

No API key required — uses browser session replay.
"""
import argparse, io, json, os, re, sys, uuid, time, copy, subprocess, shutil, threading
import datetime, socket, stat, zipfile
import urllib.parse

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except:
        pass

# ── Local tool layer ─────────────────────────────────────
from local_context import (
    list_dir, format_dir_listing,
    read_file, write_file, edit_file,
    glob_files, format_glob_results,
    search_files, format_search_results,
    delete_file, move_file,
    read_folder, build_context_block, create_project_zip,
    parse_at_mentions, extract_code_blocks, write_files,
    format_file_summary, load_claude_md, describe_image, is_image_path,
    IGNORE_DIRS, IGNORE_FILES, MAX_ARCHIVE_FILE_BYTES, MAX_ARCHIVE_TOTAL_BYTES,
)
from cli_ui import (
    ClaudeCodePrompt, print_welcome, cycle_permission_mode, MODE_LABELS,
    save_clipboard_image, HAS_PT,
)
from claudex_config import (
    DEFAULT_SETTINGS, SETTING_DESCRIPTIONS, EFFORT_LEVELS,
    accounts_path, settings_path, chrome_profile_dir,
    load_settings, save_settings, set_setting,
    load_accounts, save_accounts, resolve_account_name,
    parse_cookie_header, parse_cookie_records, session_key_from_cookies,
    ensure_private_dir,
)

# ═══════════════════════════════════════════════════════════
#  DEPENDENCY CHECK
# ═══════════════════════════════════════════════════════════

try:
    from curl_cffi import requests as cffi_requests
    from curl_cffi import CurlMime
    HAS_CFFI = True
except ImportError:
    HAS_CFFI = False
    CurlMime = None

try:
    import requests as std_requests
except ImportError:
    std_requests = None

# HTTP clients are only required when actually talking to claude.ai, so
# --settings / --accounts / --import-cookies work without them installed.

# ═══════════════════════════════════════════════════════════
#  CONSTANTS & MODELS
# ═══════════════════════════════════════════════════════════

DIR     = os.path.dirname(os.path.abspath(__file__))
PROFILE = chrome_profile_dir()

# Settings live in ~/.config/claudex/settings.json (Windows: %APPDATA%\claudex).
# Cookies/accounts live in ~/.local/share/claudex/accounts.json
# (Windows: %LOCALAPPDATA%\claudex) so credentials never sit in the repo.
CRED_FILE     = accounts_path()
SETTINGS_FILE = settings_path()

URL_BASE      = "https://claude.ai"
UA            = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                 "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36")
DEFAULT_MODEL = "claude-sonnet-4-6"

MODEL_ALIASES = {
    "haiku":       "claude-haiku-4-5",
    "sonnet":      "claude-sonnet-4-6",
    "sonnet-4-5":  "claude-sonnet-4-5",
    "haiku-snap":  "claude-haiku-4-5-20251001",
    "sonnet-snap": "claude-sonnet-4-5-20250929",
    "opus":        "claude-opus-4-7",
    "opus-3":      "claude-3-opus-20240229",
}

MAX_AGENT_TURNS = 20   # safety cap on autonomous iterations

# ═══════════════════════════════════════════════════════════
#  SYSTEM PROMPT — tool schema injected here
# ═══════════════════════════════════════════════════════════

SYSTEM_PROMPT = """\
You are Claude Code running inside CLAUDEX, a local coding agent. You work on the user's \
machine. Do not dump entire projects into your replies — use tools to inspect only what you need.

Working directory: {work_dir}
Permission mode: {perm_mode}

## Tools
Call tools with this exact XML (you may call several in one reply). Never wrap tool XML in markdown fences.

<tool:list_dir>
<path>.</path>
</tool:list_dir>

<tool:read_file>
<path>relative/or/absolute/path</path>
</tool:read_file>

<tool:write_file>
<path>path</path>
<content>
full file contents
</content>
</tool:write_file>

<tool:edit_file>
<path>path</path>
<old_string>
exact text to replace
</old_string>
<new_string>
replacement
</new_string>
</tool:edit_file>

<tool:glob>
<pattern>**/*.py</pattern>
<path>.</path>
</tool:glob>

<tool:search_files>
<pattern>regex</pattern>
<path>.</path>
</tool:search_files>

<tool:move_file>
<src>old</src>
<dst>new</dst>
</tool:move_file>

<tool:delete_file>
<path>path</path>
</tool:delete_file>

<tool:shell>
<command>command to run in the working directory</command>
</tool:shell>

<tool:task_complete>
<summary>short summary of what you did</summary>
</tool:task_complete>

## Rules
- Prefer read_file / glob / search_files before editing. Do not guess file contents.
- Prefer edit_file for existing files; write_file for new files or full rewrites.
- After finishing the user's request, call task_complete.
- If permission mode is "plan": do not write, delete, move, or run shell. Outline a plan and ask to switch modes.
- In "manual" mode mutating tools need user confirmation; in "auto" mode they run automatically.
- Images attached by the user are visible to you; refer to them as [Image #N].
- Be concise. Match the user's language.
"""

PROJECT_SYSTEM_PROMPT = """\
You are a coding assistant helping with a project.
The project files are included below.

Read the prompt and update the project files.
When returning changed files, use this format:

<file path="relative/path/to/file.ext">
complete updated file contents
</file>

Guidelines:
- Include the full updated file, not a diff or snippet.
- Use paths relative to the project root.
- Include only files you created or changed.
- Return changed files as <file> blocks. If the prompt doesn't need file changes, just answer briefly.
"""

PROJECT_ZIP_SYSTEM_PROMPT = """\
You are a coding assistant helping with a project.
The project is attached as `{zip_name}` at `{zip_path}`. Work on it in the code execution sandbox:
1. Unzip it into `/home/claude/project` (replace that folder if it already exists).
2. Inspect and edit the files there with the available shell and file tools. Make the requested changes on disk.
3. As soon as the edits are done - BEFORE any extra checks, cleanup, or explanation - create the result zip at `{result_path}` with the files at the archive root (for example `cd /home/claude/project && zip -qr {result_path} .`; use Python's zipfile if `zip` is unavailable). Re-create the zip after any later edit.
4. Reply with a brief summary of what changed. Do not paste whole files in your reply.
"""

# ═══════════════════════════════════════════════════════════
#  UI / COLOR LAYER
# ═══════════════════════════════════════════════════════════

CLAUDEX_BANNER = r"""
  ██████╗██╗      █████╗ ██╗   ██╗██████╗ ███████╗██╗  ██╗
 ██╔════╝██║     ██╔══██╗██║   ██║██╔══██╗██╔════╝╚██╗██╔╝
 ██║     ██║     ███████║██║   ██║██║  ██║█████╗   ╚███╔╝ 
 ██║     ██║     ██╔══██║██║   ██║██║  ██║██╔══╝   ██╔██╗ 
 ╚██████╗███████╗██║  ██║╚██████╔╝██████╔╝███████╗██╔╝ ██╗
  ╚═════╝╚══════╝╚═╝  ╚═╝ ╚═════╝ ╚═════╝ ╚══════╝╚═╝  ╚═╝
"""

def _supports_color():
    if not sys.stdout.isatty():
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    if sys.platform == "win32":
        return (
            "WT_SESSION"    in os.environ
            or "TERM_PROGRAM" in os.environ
            or "ANSICON"      in os.environ
            or os.environ.get("TERM", "").startswith("xterm")
        )
    return True

_COLOR = _supports_color()

def _c(code, text): return f"\033[{code}m{text}\033[0m" if _COLOR else text
def orange(t):  return _c("38;5;208", t)
def grey(t):    return _c("38;5;245", t)
def dim(t):     return _c("2",        t)
def green(t):   return _c("38;5;114", t)
def red(t):     return _c("38;5;203", t)
def bold(t):    return _c("1",        t)
def cyan(t):    return _c("38;5;117", t)
def yellow(t):  return _c("38;5;221", t)
def white(t):   return _c("97",       t)

def _print_banner():
    print(orange(CLAUDEX_BANNER.rstrip()))
    print(grey("  agentic file editing · local context · claude.ai"))
    print()

def _status_bar(model, work_dir, mode="manual", reasoning=False, account=None,
                effort="high", project_mode=True):
    cwd_short = os.path.basename(work_dir) or work_dir
    mode_label = green("auto") if mode == "auto" else yellow("manual")
    project_label = green("project") if project_mode else grey("agentic")
    reason_label = (
        green(f"thinking {effort}") if reasoning else grey("thinking off")
    )
    parts = [bold(orange("claudex")), grey("·")]
    if account:
        parts += [cyan(account), grey("·")]
    parts += [
        cyan(cwd_short), grey("·"), grey(model), grey("·"),
        project_label, grey("·"),
        mode_label, grey("·"), reason_label,
    ]
    print("  " + " ".join(parts))
    print(grey("  " + "─" * 60))

def _print_settings(settings):
    print()
    print(f"  {bold(orange('Settings'))}  {grey(settings_path())}")
    print(grey("  " + "─" * 68))
    for key, default in DEFAULT_SETTINGS.items():
        value = settings.get(key, default)
        shown = json.dumps(value) if not isinstance(value, str) else value
        desc = SETTING_DESCRIPTIONS.get(key, "")
        print(f"  {cyan(f'{key:<20}')} {white(f'{shown:<10}')} {grey(desc)}")
    for key in sorted(k for k in settings if k not in DEFAULT_SETTINGS):
        print(f"  {cyan(f'{key:<20}')} {white(str(settings[key]))}")
    print(grey("  change with:  claude_ai_client.py --set KEY=VALUE   or edit the JSON file"))
    print()

def _action(symbol, text, color_fn=None):
    msg = color_fn(text) if color_fn else text
    print(f"  {orange(symbol)} {msg}")

def _info(text):   print(grey(f"  {text}"))
def _ok(text):     print(green(f"  ✓ {text}"))
def _err(text):    print(red(f"  ✗ {text}"))
def _warn(text):   print(yellow(f"  ⚠ {text}"))

def _tool_line(tool, detail=""):
    """Print a tool execution line."""
    print(f"  {orange('◆')} {bold(cyan(tool))}{grey(' → ')}{dim(detail)}")

def _response_start():
    print(grey("  ╭─ claudex " + "─" * 49))

def _response_end(chars):
    print(grey("  ╰" + "─" * 59))
    print(grey(f"  {chars} chars"))

class Spinner:
    FRAMES = ["⠋","⠙","⠹","⠸","⠼","⠴","⠦","⠧","⠇","⠏"]
    def __init__(self, label="thinking"):
        self.label   = label
        self._stop   = threading.Event()
        self._thread = None
    def _spin(self):
        i = 0
        while not self._stop.is_set():
            sys.stdout.write(f"\r  {orange(self.FRAMES[i % len(self.FRAMES)])} {grey(self.label)}  ")
            sys.stdout.flush()
            time.sleep(0.08)
            i += 1
        sys.stdout.write("\r" + " " * 50 + "\r")
        sys.stdout.flush()
    def start(self):
        if _COLOR and sys.stdout.isatty():
            self._thread = threading.Thread(target=self._spin, daemon=True)
            self._thread.start()
    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join()

def _print_help():
    W = 58
    def row(l, r=""): return f"  {grey('│')} {cyan(l)}{' ' * max(W-len(l)-len(r)-3,1)}{grey(r)} {grey('│')}"
    def sec(t):       return f"  {grey('├─')} {bold(orange(t))} {grey('─'*(W-len(t)-5)+'┤')}"
    def div():        return grey("  ├" + "─"*W + "┤")
    lines = [
        grey("  ┌" + "─"*W + "┐"),
        f"  {grey('│')}{bold(orange(' '*21+'CLAUDEX COMMANDS'+'  '*11))}{grey('│')}",
        div(),
        sec("Session"),
        row("/help",           "this menu"),
        row("/clear  /new",    "fresh conversation"),
        row("/sessions [n|more|current]", "list history / continue a chat"),
        row("/refresh",        "reset the 20-minute timeout timer"),
        row("/compact",        "summarize and shrink context"),
        row("/model <name>",   "switch model"),
        row("/models",         "list models"),
        row("/thinking [on|off|effort]", "show / change thinking mode"),
        row("/reasoning <on|off>", "alias for /thinking on|off"),
        row("/effort <low|medium|high|max>", "set thinking effort"),
        row("/auto [on|off]",   "manual/auto approvals (default manual)"),
        row("/project [on|off]", "whole-project mode (project/agentic)"),
        row("/account [name]", "show / switch saved account"),
        row("/accounts", "list saved cookie accounts"),
        row("/settings [key val]", "show or change settings"),
        row("/permissions",    "default | acceptEdits | plan | bypass"),
        row("/plan",           "plan mode (no writes)"),
        row("/init",           "write CLAUDE.md"),
        row("/memory",         "show CLAUDE.md"),
        row("/cd <path>",      "change working directory"),
        row("/clear-session",  "wipe credentials"),
        row("exit / q",        "quit"),
        div(),
        sec("Files & images"),
        row("@path",           "mention a file, folder, or image"),
        row("/image <path>",   "attach an image"),
        row("Alt+V / Ctrl+V",  "paste screenshot from clipboard"),
        row("/file <path>",    "stage file for next prompt"),
        row("/folder <path>",  "stage folder for next prompt"),
        row("/ls [path]",      "list directory"),
        row("/context",        "show staged files / images"),
        row("!command",        "run a shell command (shell mode)"),
        div(),
        sec("Output"),
        row("/save [dir]",     "write code blocks from last response"),
        row("Shift+Tab",       "cycle permission mode"),
        grey("  └" + "─"*W + "┘"),
    ]
    print()
    for l in lines: print(l)
    print()

def _print_models(current):
    print()
    print(f"  {bold(orange('Available models'))}")
    print(grey("  " + "─"*56))
    for alias, full in MODEL_ALIASES.items():
        active = orange(" ◀ active") if full == current else ""
        tier   = dim("[PRO]") if "opus" in alias else grey("[free]")
        print(f"  {cyan(f'{alias:<14}')}{grey(full):<48}{tier}{active}")
    print()


# ═══════════════════════════════════════════════════════════
#  TIMEZONE
# ═══════════════════════════════════════════════════════════

def _detect_timezone():
    try:
        tz = datetime.datetime.now().astimezone().tzinfo
        if hasattr(tz, "key"): return tz.key
        name = tz.tzname(datetime.datetime.now())
        if name and "/" in name: return name
    except: pass
    try:
        from tzlocal import get_localzone
        tz = str(get_localzone())
        if tz and "/" in tz: return tz
    except ImportError: pass
    if sys.platform == "win32":
        try:
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation")
            tz_name, _ = winreg.QueryValueEx(key, "TimeZoneKeyName")
            winreg.CloseKey(key)
            _map = {
                "India Standard Time":"Asia/Kolkata","Eastern Standard Time":"America/New_York",
                "Pacific Standard Time":"America/Los_Angeles","Central Standard Time":"America/Chicago",
                "Mountain Standard Time":"America/Denver","GMT Standard Time":"Europe/London",
                "Central European Standard Time":"Europe/Berlin","Tokyo Standard Time":"Asia/Tokyo",
                "China Standard Time":"Asia/Shanghai","AUS Eastern Standard Time":"Australia/Sydney",
                "South Africa Standard Time":"Africa/Johannesburg",
            }
            if tz_name in _map: return _map[tz_name]
        except: pass
    try:
        with open("/etc/timezone") as f:
            tz = f.read().strip()
            if tz and "/" in tz: return tz
    except: pass
    return "Etc/UTC"

SYSTEM_TIMEZONE = _detect_timezone()

PAYLOAD_TEMPLATE = {
    "prompt": "", "model": DEFAULT_MODEL, "timezone": SYSTEM_TIMEZONE,
    "locale": "en-US", "rendering_mode": "messages",
    "turn_message_uuids": {"human_message_uuid": "", "assistant_message_uuid": ""},
    "attachments": [], "files": [], "sync_sources": [],
}


# ═══════════════════════════════════════════════════════════
#  CREDENTIAL MANAGER
# ═══════════════════════════════════════════════════════════

class CredentialManager:
    def __init__(self):
        self.org_id = self.conv_id = self.session_key = None
        self.cookies = {}
        self.account = None
        self.load_error = None
        self.last_import = {}

    def _apply_record(self, name, record):
        self.account = name
        self.org_id = record.get("org_id") or None
        self.conv_id = record.get("conv_id") or None
        self.session_key = record.get("session_key") or ""
        self.cookies = dict(record.get("cookies") or {})
        if not self.org_id:
            self.org_id = self.cookies.get("lastActiveOrg")
        if not self.session_key:
            self.session_key = session_key_from_cookies(self.cookies)
        if self.session_key:
            self.cookies.setdefault("sessionKey", self.session_key)
        if self.org_id:
            self.cookies.setdefault("lastActiveOrg", self.org_id)
        return bool(self.session_key)

    def load(self, account=None):
        self.load_error = None
        accounts = load_accounts()
        if account:
            try:
                resolved = resolve_account_name(account, accounts)
            except KeyError as exc:
                self.load_error = str(exc)
                return False
            if not resolved:
                saved = ", ".join(accounts) or "(none)"
                self.load_error = f"Account '{account}' not found. Saved accounts: {saved}"
                return False
            return self._apply_record(resolved, accounts[resolved])
        if not accounts:
            return False
        settings = load_settings()
        wanted = settings.get("default_account")
        if wanted:
            try:
                resolved = resolve_account_name(wanted, accounts)
            except KeyError as exc:
                self.load_error = str(exc)
                return False
            if resolved:
                return self._apply_record(resolved, accounts[resolved])
            self.load_error = (
                f"default_account '{wanted}' not found. "
                f"Saved accounts: {', '.join(accounts)}"
            )
            return False
        if len(accounts) == 1:
            only = next(iter(accounts))
            return self._apply_record(only, accounts[only])
        self.load_error = (
            "Multiple accounts saved; choose one with --account NAME or /account NAME. "
            f"Saved accounts: {', '.join(accounts)}"
        )
        return False

    def save(self, account=None):
        name = account or self.account or "default"
        if self.session_key:
            self.cookies.setdefault("sessionKey", self.session_key)
        if self.org_id:
            self.cookies.setdefault("lastActiveOrg", self.org_id)
        accounts = load_accounts()
        accounts[name] = {
            "name": name,
            "org_id": self.org_id,
            "conv_id": self.conv_id,
            "session_key": self.session_key,
            "cookies": dict(self.cookies),
            "updated_at": datetime.datetime.now(datetime.timezone.utc).isoformat(
                timespec="seconds"
            ),
        }
        save_accounts(accounts)
        self.account = name
        settings = load_settings(create=True)
        try:
            current = resolve_account_name(settings.get("default_account"), accounts)
        except KeyError:
            current = None
        if not current:
            set_setting("default_account", name)
        _ok(f"Credentials saved → {accounts_path()}  [{name}]")

    def clear(self):
        self.org_id = self.conv_id = self.session_key = None
        self.cookies = {}
        self.account = None
        path = accounts_path()
        if os.path.exists(path):
            os.remove(path)
            _ok(f"Credentials deleted: {path}")
        else:
            _info(f"No saved credentials found ({path})")
        try:
            settings = load_settings()
            if settings.get("default_account"):
                settings["default_account"] = None
                save_settings(settings)
        except OSError:
            pass

    def list_accounts(self):
        accounts = load_accounts()
        if not accounts:
            _info(f"No saved accounts ({accounts_path()})")
            _info("Import cookies:  python claude_ai_client.py --import-cookies cookies.txt")
            return 0
        default = None
        wanted = load_settings().get("default_account")
        if wanted:
            try:
                default = resolve_account_name(wanted, accounts)
            except KeyError:
                default = None
        if default is None and len(accounts) == 1:
            default = next(iter(accounts))
        if default is None and self.account in accounts:
            default = self.account
        print()
        print(f"  {bold(orange('Saved accounts'))}  {grey(accounts_path())}")
        print(grey("  " + "─" * 76))
        for name, rec in accounts.items():
            active = name == default
            marker = orange("●") if active else grey("○")
            org = rec.get("org_id") or "?"
            key = rec.get("session_key") or ""
            key_short = (key[:20] + "…") if len(key) > 20 else key
            suffix = green("  default") if active else ""
            print(
                f"  {marker} {cyan(f'{name:<22}')} "
                f"{grey('org')} {org:<38} {grey('key')} {key_short}{suffix}"
            )
        print()
        return len(accounts)

    def use_account(self, name, persist=True):
        accounts = load_accounts()
        try:
            resolved = resolve_account_name(name, accounts)
        except KeyError as exc:
            self.load_error = str(exc)
            _err(self.load_error)
            return False
        if not resolved:
            saved = ", ".join(accounts) or "(none)"
            self.load_error = f"Account '{name}' not found. Saved accounts: {saved}"
            _err(self.load_error)
            return False
        if persist:
            set_setting("default_account", resolved)
        self.load_error = None
        return self._apply_record(resolved, accounts[resolved])

    def delete_account(self, name):
        accounts = load_accounts()
        try:
            resolved = resolve_account_name(name, accounts)
        except KeyError as exc:
            _err(str(exc))
            return False
        if not resolved:
            saved = ", ".join(accounts) or "(none)"
            _err(f"Account '{name}' not found. Saved accounts: {saved}")
            return False
        was_active = resolved == self.account
        del accounts[resolved]
        save_accounts(accounts)
        settings = load_settings()
        if settings.get("default_account") == resolved:
            set_setting("default_account", None)
        if was_active:
            self.org_id = self.conv_id = self.session_key = None
            self.cookies = {}
            self.account = None
            if accounts:
                remaining_default = settings.get("default_account")
                if len(accounts) == 1:
                    new_name = next(iter(accounts))
                elif remaining_default in accounts:
                    new_name = remaining_default
                else:
                    new_name = None
                if new_name:
                    self._apply_record(new_name, accounts[new_name])
                    set_setting("default_account", new_name)
        _ok(f"Removed account: {resolved}")
        return True

    def import_cookies(self, path, preferred_account=None):
        if path == "-":
            text = sys.stdin.read()
        else:
            expanded = os.path.expanduser(path)
            if not os.path.isfile(expanded):
                _err(f"Cookie file not found: {expanded}")
                return False
            try:
                with open(expanded, encoding="utf-8-sig", errors="replace") as fh:
                    text = fh.read()
            except OSError as exc:
                _err(f"Could not read cookie file: {exc}")
                return False

        records = parse_cookie_records(text)
        if not records:
            cookies = parse_cookie_header(text)
            if session_key_from_cookies(cookies):
                records = [(preferred_account or "default", text.strip())]

        if not records:
            _err('No cookie records found. Expected: Name "sessionKey=...; lastActiveOrg=..."')
            return False

        accounts = load_accounts()
        existing_names = set(accounts)
        touched = []
        skipped = []
        now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")

        for name, raw_cookie in records:
            cookies = parse_cookie_header(raw_cookie)
            session_key = session_key_from_cookies(cookies)
            if not session_key:
                if name not in skipped:
                    skipped.append(name)
                continue
            org_id = cookies.get("lastActiveOrg") or None
            old = accounts.get(name) or {}
            accounts[name] = {
                "name": name,
                "org_id": org_id or old.get("org_id"),
                "conv_id": old.get("conv_id"),
                "session_key": session_key,
                "cookies": cookies,
                "updated_at": now,
            }
            if name not in touched:
                touched.append(name)

        if not touched:
            _err("No usable sessionKey found in any cookie record")
            return False

        save_accounts(accounts)
        added = [name for name in touched if name not in existing_names]
        updated = [name for name in touched if name in existing_names]

        settings = load_settings(create=True)
        preferred = None
        if preferred_account:
            try:
                preferred = resolve_account_name(preferred_account, accounts)
            except KeyError as exc:
                _warn(str(exc))
            if preferred:
                set_setting("default_account", preferred)
            else:
                _warn(f"Account '{preferred_account}' was not in the imported file")
        if not preferred:
            current = settings.get("default_account")
            try:
                current_ok = bool(current and resolve_account_name(current, accounts))
            except KeyError:
                current_ok = False
            if not current_ok:
                set_setting("default_account", touched[0])

        self.last_import = {
            "touched": touched, "added": added, "updated": updated, "skipped": skipped,
        }
        _ok(f"Imported {len(touched)} account(s) → {accounts_path()}")
        _info(f"added {len(added)}, updated {len(updated)}, skipped {len(skipped)}")
        if skipped:
            _warn(f"Skipped (no sessionKey): {', '.join(skipped)}")
        default = load_settings().get("default_account")
        _info(f"default account: {default or '(none)'}")
        return True

    def manual_input(self, account=None):
        print()
        print(grey("  ┌─ Manual Credential Input " + "─"*32 + "┐"))
        print(grey("  │") + "  1. Open https://claude.ai — send a message")
        print(grey("  │") + "  2. DevTools (F12) → Network → find 'completion'")
        print(grey("  │") + "  3. URL: /organizations/{org_id}/chat_conversations/{conv_id}/")
        print(grey("  │") + "  4. Copy the Cookie header value")
        print(grey("  └" + "─"*58 + "┘"))
        default_name = account or self.account or "default"
        entered = input(f"  {orange('❯')} account name [{default_name}]: ").strip()
        name = entered or default_name
        self.org_id = input(
            f"  {orange('❯')} org_id (Enter = lastActiveOrg cookie): "
        ).strip() or None
        conv = input(f"  {orange('❯')} conv_id (or 'new'): ").strip()
        if not conv or conv.lower() == "new":
            self.conv_id = str(uuid.uuid4())
            _ok(f"Generated conv_id: {self.conv_id}")
        else:
            self.conv_id = conv
        raw = input(f"  {orange('❯')} Cookie header: ").strip()
        self.account = name
        self._parse_cookies(raw)
        if not self.org_id:
            self.org_id = self.cookies.get("lastActiveOrg")
        if not self.session_key:
            _err("No sessionKey cookie found; account not saved")
            return False
        self.save()
        return True

    def _parse_cookies(self, raw):
        self.cookies = parse_cookie_header(raw)
        self.session_key = session_key_from_cookies(self.cookies)
        if not self.session_key:
            _warn("No sessionKey found in cookies")
        return bool(self.session_key)

    def ensure_org_id(self):
        if self.org_id:
            return True
        org = (self.cookies or {}).get("lastActiveOrg")
        if org:
            self.org_id = org
            return True
        fetched = _fetch_org_id(self)
        if not fetched:
            return False
        self.org_id = fetched
        self.cookies.setdefault("lastActiveOrg", fetched)
        return True

    def auto_fetch(self, account=None):
        chrome = _find_chrome()
        if not chrome:
            _err("Chrome not found. Use --manual or --import-cookies instead.")
            return False
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            _err("pip install playwright (or use --import-cookies / --manual)")
            return False
        _warn("This uses your authenticated browser session. Credentials are sensitive.")
        input(f"\n  {orange('❯')} Press ENTER to launch Chrome...")
        proc, cdp_port = _launch_real_chrome(chrome, "https://claude.ai")
        if not proc: return False
        print()
        _info("Chrome is open:")
        _info("  1. Log in to Claude.ai if needed")
        _info("  2. Open any chat and send a message")
        input(f"  {orange('❯')} Press ENTER when done (keep Chrome open)...")
        url_input = input(f"  {orange('❯')} Paste chat URL (or Enter to skip): ").strip()
        if url_input:
            m = re.search(r"/chat/([a-f0-9\-]+)", url_input)
            if m:
                self.conv_id = m.group(1)
                _ok(f"conv_id: {self.conv_id}")
        _info("Connecting via CDP...")
        pw = sync_playwright().start()
        try:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
            ctx = browser.contexts[0]
            self.cookies = {}
            for c in ctx.cookies("https://claude.ai"):
                self.cookies[c["name"]] = c["value"]
            for page in ctx.pages:
                if "claude.ai" not in page.url: continue
                try:
                    orgs = page.evaluate("""async () => {
                        try { const r = await fetch('/api/organizations'); return await r.json(); }
                        catch(e) { return null; }
                    }""")
                    if orgs and isinstance(orgs, list) and len(orgs) > 0:
                        self.org_id = orgs[0].get("uuid") or orgs[0].get("id")
                        _ok(f"org_id: {self.org_id}")
                        break
                except: pass
            if not self.conv_id:
                for page in ctx.pages:
                    m = re.search(r"/chat/([a-f0-9\-]+)", page.url)
                    if m: self.conv_id = m.group(1); break
            browser.close()
        except Exception as e:
            _err(f"CDP failed: {e}")
            pw.stop(); proc.terminate()
            return False
        pw.stop()
        if not self.conv_id: self.conv_id = str(uuid.uuid4())
        _info("Closing Chrome...")
        proc.terminate()
        self.session_key = session_key_from_cookies(self.cookies)
        if not self.org_id:
            self.org_id = self.cookies.get("lastActiveOrg")
        if self.session_key:
            _ok(f"Session key: {self.session_key[:25]}...")
            default_name = account or self.account or "default"
            entered = input(f"  {orange('❯')} account name [{default_name}]: ").strip()
            self.account = entered or default_name
            self.save()
            return True
        _err("No sessionKey cookie found")
        return False

    def cookie_header(self): return "; ".join(f"{k}={v}" for k, v in self.cookies.items())
    def is_valid(self):       return bool(self.org_id and self.session_key)


# ═══════════════════════════════════════════════════════════
#  HTTP LAYER
# ═══════════════════════════════════════════════════════════

def _make_headers(creds):
    return {"User-Agent": UA, "Accept": "text/event-stream",
            "Content-Type": "application/json", "Referer": "https://claude.ai/",
            "Origin": "https://claude.ai", "Cookie": creds.cookie_header()}

def _fetch_org_id(creds):
    url = f"{URL_BASE}/api/organizations"
    headers = {"User-Agent": UA, "Accept": "application/json",
               "Referer": "https://claude.ai/", "Origin": "https://claude.ai",
               "Cookie": creds.cookie_header()}
    try:
        if HAS_CFFI:
            resp = cffi_requests.get(url, headers=headers, impersonate="chrome", timeout=15)
        elif std_requests:
            resp = std_requests.get(url, headers=headers, timeout=15)
        else:
            return None
        if resp.status_code != 200:
            return None
        data = resp.json()
        if isinstance(data, list) and data and isinstance(data[0], dict):
            return data[0].get("uuid") or data[0].get("id")
    except Exception:
        pass
    return None

def _delete_conversation(creds, conv_id):
    url = f"{URL_BASE}/api/organizations/{creds.org_id}/chat_conversations/{conv_id}"
    headers = {"User-Agent": UA, "Content-Type": "application/json", "Cookie": creds.cookie_header()}
    try:
        if HAS_CFFI: cffi_requests.delete(url, headers=headers, impersonate="chrome", timeout=10)
        elif std_requests: std_requests.delete(url, headers=headers, timeout=10)
    except: pass

def _create_conversation(creds, conv_id, model):
    url = f"{URL_BASE}/api/organizations/{creds.org_id}/chat_conversations"
    headers = {"User-Agent": UA, "Content-Type": "application/json",
               "Referer": "https://claude.ai/", "Origin": "https://claude.ai",
               "Cookie": creds.cookie_header()}
    try:
        if HAS_CFFI:
            resp = cffi_requests.post(url, json={"name":"","model":model,"uuid":conv_id},
                                      headers=headers, impersonate="chrome", timeout=15)
        else:
            resp = std_requests.post(url, json={"name":"","model":model,"uuid":conv_id},
                                     headers=headers, timeout=15)
        return resp.status_code in (200, 201)
    except: return False

def _build_payload(prompt, model, attachments=None, files=None,
                   enable_reasoning=False, effort="high"):
    p = copy.deepcopy(PAYLOAD_TEMPLATE)
    p["prompt"] = prompt
    p["model"]  = model
    p["turn_message_uuids"]["human_message_uuid"]    = str(uuid.uuid4())
    p["turn_message_uuids"]["assistant_message_uuid"] = str(uuid.uuid4())
    # claude.ai web completion fields: thinking_mode is "auto" or "off";
    # effort is one of low | medium | high | max.
    level = str(effort or "high").lower()
    if level not in EFFORT_LEVELS:
        level = "high"
    p["effort"] = level
    p["thinking_mode"] = "auto" if enable_reasoning else "off"
    if attachments:
        p["attachments"] = attachments
    if files:
        p["files"] = files
    return p


def _guess_upload_mime(path):
    if is_image_path(path):
        info = describe_image(path, base_dir="/")
        if info and info.get("ok") and info.get("mime"):
            return info["mime"]
    ext = os.path.splitext(path)[1].lower()
    return {
        ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
        ".pdf": "application/pdf", ".txt": "text/plain", ".md": "text/markdown",
        ".csv": "text/csv", ".json": "application/json", ".zip": "application/zip",
    }.get(ext, "application/octet-stream")


def _post_multipart_file(creds, url, path, timeout=60):
    """POST a file as multipart/form-data using the available HTTP client."""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        return None, str(exc)
    fname = os.path.basename(path)
    mime = _guess_upload_mime(path)
    headers = {
        "User-Agent": UA,
        "Referer": "https://claude.ai/",
        "Origin": "https://claude.ai",
        "Cookie": creds.cookie_header(),
    }
    try:
        if HAS_CFFI:
            multipart = CurlMime()
            multipart.addpart("file", filename=fname, content_type=mime, data=data)
            resp = cffi_requests.post(url, headers=headers, multipart=multipart,
                                      impersonate="chrome", timeout=timeout)
        elif std_requests:
            resp = std_requests.post(
                url, headers=headers,
                files={"file": (fname, data, mime)}, timeout=timeout,
            )
        else:
            return None, "No HTTP client available"
    except Exception as exc:
        return None, str(exc)
    if resp.status_code not in (200, 201):
        return None, f"Upload failed HTTP {resp.status_code}: {resp.text[:200]}"
    try:
        body = resp.json()
    except Exception:
        return None, f"Upload returned non-JSON: {resp.text[:200]}"
    if isinstance(body, dict) and body.get("error"):
        return None, str(body.get("error") or body)
    return body, None


def _upload_attachment(creds, path):
    """Upload an attachment via claude.ai's direct upload endpoint."""
    url = f"{URL_BASE}/api/{creds.org_id}/upload"
    return _post_multipart_file(creds, url, path, timeout=60)


def _upload_to_code_execution(creds, conv_id, path):
    """Upload a file into a conversation's code execution sandbox."""
    url = (f"{URL_BASE}/api/organizations/{creds.org_id}"
           f"/conversations/{conv_id}/wiggle/upload-file")
    return _post_multipart_file(creds, url, path, timeout=120)


def _download_from_code_execution(creds, conv_id, path, timeout=120):
    """Download a file from a conversation's code execution sandbox."""
    try:
        quoted = urllib.parse.quote(path, safe="")
        url = (f"{URL_BASE}/api/organizations/{creds.org_id}"
               f"/conversations/{conv_id}/wiggle/download-file?path={quoted}")
        headers = {
            "User-Agent": UA,
            "Referer": "https://claude.ai/",
            "Cookie": creds.cookie_header(),
        }
        if HAS_CFFI:
            resp = cffi_requests.get(url, headers=headers,
                                     impersonate="chrome", timeout=timeout)
        elif std_requests:
            resp = std_requests.get(url, headers=headers, timeout=timeout)
        else:
            return None, "No HTTP client available"
    except Exception as exc:
        return None, str(exc)
    if resp.status_code != 200:
        body = (resp.text or "")[:200] if hasattr(resp, "text") else ""
        return None, f"Download failed HTTP {resp.status_code}: {body}"
    return resp.content, None


def _fetch_conversation(creds, conv_id, timeout=30):
    """Fetch a conversation tree including tool calls and stop reasons."""
    try:
        url = (f"{URL_BASE}/api/organizations/{creds.org_id}"
               f"/chat_conversations/{conv_id}"
               "?tree=true&rendering_mode=messages&render_all_tools=true"
               "&consistency=strong")
        headers = {
            "User-Agent": UA,
            "Referer": "https://claude.ai/",
            "Accept": "application/json",
            "Cookie": creds.cookie_header(),
        }
        if HAS_CFFI:
            resp = cffi_requests.get(url, headers=headers,
                                     impersonate="chrome", timeout=timeout)
        elif std_requests:
            resp = std_requests.get(url, headers=headers, timeout=timeout)
        else:
            return None, "No HTTP client available"
        if resp.status_code != 200:
            body = (resp.text or "")[:200] if hasattr(resp, "text") else ""
            return None, f"Conversation fetch failed HTTP {resp.status_code}: {body}"
        return resp.json(), None
    except Exception as exc:
        return None, str(exc)


def _list_conversations(creds, limit=20, cursor=None, timeout=30):
    """List conversations for the active account.

    Returns (items, next_cursor, error); next_cursor is None on the last page.
    """
    try:
        params = {"limit": str(limit)}
        if cursor:
            params["cursor"] = cursor
        url = (f"{URL_BASE}/api/organizations/{creds.org_id}"
               f"/chat_conversations_v2?{urllib.parse.urlencode(params)}")
        headers = {
            "User-Agent": UA,
            "Referer": "https://claude.ai/",
            "Accept": "application/json",
            "Cookie": creds.cookie_header(),
        }
        if HAS_CFFI:
            resp = cffi_requests.get(url, headers=headers,
                                     impersonate="chrome", timeout=timeout)
        elif std_requests:
            resp = std_requests.get(url, headers=headers, timeout=timeout)
        else:
            return [], None, "No HTTP client available"
        if resp.status_code != 200:
            body = (resp.text or "")[:200] if hasattr(resp, "text") else ""
            return [], None, f"Conversation list failed HTTP {resp.status_code}: {body}"
        body = resp.json()
        if isinstance(body, dict):
            raw_items = body.get("data") or []
            next_cursor = body.get("next_cursor") or None
            if body.get("has_more") is False:
                next_cursor = None
        elif isinstance(body, list):
            raw_items, next_cursor = body, None
        else:
            return [], None, "Unexpected conversation list response"
        items = [item for item in raw_items
                 if isinstance(item, dict) and (item.get("uuid") or item.get("id"))]
        return items, next_cursor, None
    except Exception as exc:
        return [], None, str(exc)


def _extract_message_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
                elif isinstance(block.get("text"), str) and block.get("type") is None:
                    parts.append(block["text"])
            elif isinstance(block, str):
                parts.append(block)
        return "\n".join(p for p in parts if p)
    return ""


def _strip_prompt_wrapper(text: str) -> str:
    for marker in ("\n\nPrompt: ", "\nPrompt: "):
        idx = text.rfind(marker)
        if idx != -1:
            return text[idx + len(marker):]
    if text.startswith("Prompt: "):
        return text[len("Prompt: "):]
    return text


def _summarize_conversation(conversation):
    """Return (preview_text, user_turn_count) for a conversation payload."""
    if not isinstance(conversation, dict):
        return "", 0
    messages = conversation.get("chat_messages") or []
    turns = 0
    preview = ""
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        sender = str(msg.get("sender") or msg.get("role") or "").lower()
        if sender not in ("human", "user"):
            continue
        turns += 1
        if preview:
            continue
        raw = _extract_message_text(msg.get("content"))
        if not raw:
            raw = str(msg.get("text") or "")
        raw = _strip_prompt_wrapper(raw)
        compact = " ".join(raw.split())
        if compact:
            preview = compact
    if preview and len(preview) > 90:
        preview = preview[:87].rstrip() + "..."
    return preview, turns


def _extract_last_assistant_message(conversation) -> str:
    """Return the most recent visible assistant reply text."""
    if not isinstance(conversation, dict):
        return ""
    messages = conversation.get("chat_messages") or []
    for msg in reversed(messages):
        if not isinstance(msg, dict):
            continue
        sender = str(msg.get("sender") or msg.get("role") or "").lower()
        if sender not in ("assistant", "model"):
            continue
        text = _extract_message_text(msg.get("content"))
        if not text:
            text = str(msg.get("text") or "")
        text = text.strip()
        if text:
            return text
    return ""


def _format_conversation_time(value: str) -> str:
    if not value:
        return "unknown time"
    try:
        dt = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return str(value)[:16].replace("T", " ")


def _populate_session_meta(creds, items, cache):
    for item in items:
        uid = item.get("uuid") or item.get("id")
        if not uid or uid in cache:
            continue
        if str(item.get("name") or "").strip():
            cache[uid] = {"preview": "", "turns": None}
            continue
        conversation, err = _fetch_conversation(creds, uid)
        if err or not isinstance(conversation, dict):
            cache[uid] = {"preview": "", "turns": None, "last_message": None}
            continue
        preview, turns = _summarize_conversation(conversation)
        cache[uid] = {
            "preview": preview,
            "turns": turns,
            "last_message": _extract_last_assistant_message(conversation),
        }


def _print_session_list(items, start_index, active_id, meta_cache):
    if not items:
        _info("no conversations found")
        return
    print()
    print(f"  {bold(orange('Conversations'))}  "
          f"{grey('use /sessions <number> to continue · /sessions more for older')}")
    print(grey("  " + "─" * 76))
    for offset, item in enumerate(items):
        idx = start_index + offset
        uid = item.get("uuid") or item.get("id") or ""
        meta = meta_cache.get(uid) or {}
        name = str(item.get("name") or "").strip()
        preview = str(meta.get("preview") or "").strip()
        if name and preview and preview.lower() not in name.lower():
            title = f"{name} — {preview}"
        else:
            title = name or preview or "(empty conversation)"
        if len(title) > 72:
            title = title[:69].rstrip() + "..."
        marker = green("● ") if active_id and uid == active_id else "  "
        print(f"  {marker}{orange(f'{idx:>2}.')} {white(title)}")
        details = (f"      {grey(_format_conversation_time(item.get('updated_at') or item.get('created_at')))}"
                   f"  {cyan(str(item.get('model') or '?'))}")
        turns = meta.get("turns")
        if turns:
            details += f"  {grey(f'{turns} turn' + ('s' if turns != 1 else ''))}"
        if item.get("is_archived"):
            details += f"  {grey('archived')}"
        details += f"  {grey(uid)}"
        print(details)
    print()


def _print_last_assistant_message(text):
    if not text:
        print(grey("  last Claude message: (none yet)"))
        return
    print()
    print(f"  {grey('── last Claude message ──')}")
    for line in str(text).splitlines():
        print(f"  {white(line)}")
    print()


def _upload_images(creds, paths):
    files, errors = [], []
    for i, path in enumerate(paths, 1):
        _tool_line("Image", f"#{i} {os.path.basename(path)}")
        body, err = _upload_attachment(creds, path)
        if err:
            errors.append(f"[Image #{i}] {err}")
            _err(err)
            continue
        fuuid = body.get("file_uuid") or body.get("uuid") or body.get("id") if isinstance(body, dict) else None
        if fuuid:
            files.append(fuuid)
            _ok(f"attached [Image #{i}] {os.path.basename(path)}")
        else:
            errors.append(f"[Image #{i}] unexpected response")
    return [], files, errors


def _upload_images_to_code_execution(creds, conv_id, paths):
    files, errors = [], []
    for i, path in enumerate(paths, 1):
        _tool_line("Image", f"#{i} {os.path.basename(path)}")
        body, err = _upload_to_code_execution(creds, conv_id, path)
        if err:
            errors.append(f"[Image #{i}] {err}")
            _err(err)
            continue
        fuuid = body.get("file_uuid") or body.get("uuid") or body.get("id") if isinstance(body, dict) else None
        if fuuid:
            files.append(fuuid)
            _ok(f"attached [Image #{i}] {os.path.basename(path)}")
        else:
            errors.append(f"[Image #{i}] unexpected response")
    return files, errors


class _ToolHider:
    """Hide <tool:...> XML from the live stream so the TUI stays readable."""
    def __init__(self):
        self.buf = ""
        self.in_tool = False

    def feed(self, txt: str) -> str:
        self.buf += txt
        out = []
        while True:
            if not self.in_tool:
                i = self.buf.find("<tool:")
                if i < 0:
                    keep = 6
                    if len(self.buf) > keep:
                        out.append(self.buf[:-keep])
                        self.buf = self.buf[-keep:]
                    break
                out.append(self.buf[:i])
                self.buf = self.buf[i:]
                self.in_tool = True
            else:
                m = re.search(r"</tool:\w+>", self.buf)
                if not m:
                    break
                self.buf = self.buf[m.end():]
                self.in_tool = False
        return "".join(out)

    def flush(self) -> str:
        if self.in_tool:
            self.buf = ""
            self.in_tool = False
            return ""
        leftover = self.buf
        self.buf = ""
        return leftover


def _stream(creds, prompt, model, session_state, silent=False, spinner=None,
            attachments=None, files=None, enable_reasoning=False, on_text=None,
            on_thinking=None, effort="high"):
    """
    Send a prompt and stream the response.
    Returns (full_text, error_string).
    """
    first_chunk = [True]
    hider = _ToolHider()

    def stop_spinner():
        if spinner and first_chunk[0]:
            spinner.stop()
            first_chunk[0] = False

    if not session_state.get("conv_id"):
        conv_id = str(uuid.uuid4())
        if not _create_conversation(creds, conv_id, model):
            return None, "Failed to create conversation"
        session_state["conv_id"]  = conv_id
        session_state["created"] = True
    conv_id  = session_state["conv_id"]
    payload  = _build_payload(prompt, model, attachments=attachments, files=files,
                             enable_reasoning=enable_reasoning, effort=effort)
    endpoint = (f"{URL_BASE}/api/organizations/{creds.org_id}"
                f"/chat_conversations/{conv_id}/completion")
    headers  = _make_headers(creds)
    try:
        request_timeout = float(load_settings().get("request_timeout", 1200))
    except (TypeError, ValueError):
        request_timeout = 1200.0

    parts    = []
    buffer   = ""
    raw_body = []
    sc       = [0]
    stream_error = [None]
    session_state["stop_reason"] = None
    session_state.pop("limit_reached", None)

    def handle_metadata(obj):
        t = obj.get("type")
        if t == "message_delta":
            sr = (obj.get("delta") or {}).get("stop_reason")
            if sr:
                session_state["stop_reason"] = sr
        elif t == "message_limit":
            ml = obj.get("message_limit") or {}
            if ml.get("type") not in (None, "within_limit"):
                session_state["limit_reached"] = ml

    def emit(txt):
        if silent or not txt:
            if txt and on_text:
                on_text(txt)
            return
        if on_text:
            on_text(txt)
        stop_spinner()
        sys.stdout.write(txt)
        sys.stdout.flush()

    def emit_thinking(txt):
        if txt and on_thinking:
            on_thinking(txt)

    def process_delta(delta):
        kind = delta.get("type")
        if kind == "text_delta":
            txt = delta.get("text", "")
            if txt:
                parts.append(txt)
                emit(hider.feed(txt))
        elif kind == "thinking_delta":
            emit_thinking(delta.get("thinking", ""))
        elif kind == "thinking_summary_delta":
            summary = delta.get("summary", {})
            if isinstance(summary, dict):
                txt = summary.get("summary", "")
            else:
                txt = summary or ""
            txt = str(txt).strip()
            if txt:
                emit_thinking(txt + "\n")

    def on_chunk(chunk: bytes):
        nonlocal buffer
        text    = chunk.decode("utf-8", errors="replace")
        raw_body.append(text)
        buffer += text
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            line = line.strip()
            if not line or not line.startswith("data: "): continue
            data = line[6:]
            if data.strip() == "[DONE]": return
            try: obj = json.loads(data)
            except json.JSONDecodeError: continue
            t = obj.get("type", "")
            if t == "content_block_delta":
                process_delta(obj.get("delta", {}))
            elif t in ("message_delta", "message_limit"):
                handle_metadata(obj)
            elif t == "error":
                err = obj.get("error", {})
                stream_error[0] = err.get("message") or str(err) or str(obj)
                if not silent:
                    print(f"\n{red('[!] ' + stream_error[0])}")

    resp = None
    try:
        if HAS_CFFI:
            resp = cffi_requests.post(endpoint, json=payload, headers=headers,
                                      impersonate="chrome", content_callback=on_chunk,
                                      timeout=request_timeout)
        else:
            resp = std_requests.post(endpoint, json=payload, headers=headers,
                                     timeout=request_timeout)
    except Exception as e:
        return None, f"Request error: {e}"

    if resp and not HAS_CFFI and resp.status_code == 200:
        for line in resp.text.split("\n"):
            line = line.strip()
            if not line or not line.startswith("data: "): continue
            data = line[6:]
            if data.strip() == "[DONE]": break
            try: obj = json.loads(data)
            except: continue
            if obj.get("type") == "content_block_delta":
                process_delta(obj.get("delta", {}))
            elif obj.get("type") in ("message_delta", "message_limit"):
                handle_metadata(obj)

    emit(hider.flush())

    if resp: sc[0] = resp.status_code

    if stream_error[0]:
        return None, stream_error[0]

    if not parts:
        full_raw = "".join(raw_body)
        if full_raw:
            try:
                err_obj = json.loads(full_raw.strip())
                if err_obj.get("type") == "error":
                    msg = err_obj["error"].get("message", str(err_obj))
                    return None, msg
            except: pass
            # Cloudflare / auth errors
            if "Just a moment" in full_raw or "cloudflare" in full_raw.lower():
                return None, "Cloudflare blocked — try again or re-import cookies for this account"
            if sc[0] == 401:
                return None, "Session expired — re-import cookies (--import-cookies FILE) or switch account (--account NAME)"
            if sc[0] == 429: return None, f"Rate limited (HTTP 429)"
            return None, f"HTTP {sc[0]}: {full_raw[:200]}"

    full = "".join(parts)
    if not silent: print()

    if full:
        with open(os.path.join(DIR, "last_response.txt"), "w", encoding="utf-8") as f:
            f.write(full)
    return full, None


# ═══════════════════════════════════════════════════════════
#  TOOL PARSER
# ═══════════════════════════════════════════════════════════

# Matches <tool:name> ... </tool:name>
_TOOL_RE = re.compile(
    r"<tool:(\w+)>(.*?)</tool:\1>",
    re.DOTALL
)

def _parse_tools(text: str) -> list:
    """
    Extract all tool calls from Claude's response text.
    Returns list of {"name": str, "params": dict}
    """
    calls = []
    for m in _TOOL_RE.finditer(text):
        name   = m.group(1)
        body   = m.group(2).strip()
        params = {}
        # Extract each <param>value</param> inside the tool body
        for tag_m in re.finditer(r"<(\w+)>(.*?)</\1>", body, re.DOTALL):
            params[tag_m.group(1)] = tag_m.group(2).strip()
        calls.append({"name": name, "params": params})
    return calls

def _strip_tools(text: str) -> str:
    """Remove tool XML from response text, leaving only prose."""
    clean = _TOOL_RE.sub("", text)
    # Collapse excess blank lines
    clean = re.sub(r"\n{3,}", "\n\n", clean)
    return clean.strip()


# ═══════════════════════════════════════════════════════════
#  TOOL EXECUTOR
# ═══════════════════════════════════════════════════════════

def _execute_tool(call: dict, work_dir: str, stealth: bool,
                  auto_mode: bool = False) -> str:
    """
    Execute a single tool call. Returns a result string to feed back to Claude.
    Destructive tools (shell, delete_file) ask user for confirmation first.
    """
    name   = call["name"]
    params = call["params"]

    # ── list_dir ──────────────────────────────────────────
    if name == "list_dir":
        path   = params.get("path", ".")
        _tool_line("list_dir", path)
        result = list_dir(path, base_dir=work_dir)
        text   = format_dir_listing(result)
        _info(f"{len(result.get('entries', []))} items")
        return f"<tool_result:list_dir>\n{text}\n</tool_result:list_dir>"

    # ── read_file ─────────────────────────────────────────
    elif name == "read_file":
        path   = params.get("path", "")
        _tool_line("read_file", path)
        result = read_file(path, base_dir=work_dir)
        if result["ok"]:
            _info(f"{result['relpath']}  ({result['size']//1024} KB, "
                  f"{result['content'].count(chr(10))+1} lines)")
            return (f"<tool_result:read_file>\n"
                    f"=== FILE: {result['relpath']} ===\n"
                    f"{result['content']}\n"
                    f"</tool_result:read_file>")
        else:
            _err(result["error"])
            return f"<tool_result:read_file>\nError: {result['error']}\n</tool_result:read_file>"

    # ── write_file ────────────────────────────────────────
    elif name == "write_file":
        path    = params.get("path", "")
        content = params.get("content", "")
        lines   = content.count("\n") + 1
        action  = "overwrite" if os.path.exists(os.path.join(work_dir, path)) else "create"
        _tool_line("write_file", f"{action}: {path}  ({lines} lines)")
        if not auto_mode:
            ans = input(
                f"  {orange('❯')} Confirm write ({action})? {grey('[y/N]')} "
            ).strip().lower()
            if ans not in ("y", "yes"):
                _info("Write skipped.")
                return "<tool_result:write_file>\nSkipped (user declined).\n</tool_result:write_file>"
        result  = write_file(path, content, base_dir=work_dir)
        if result["ok"]:
            verb = "Created" if result["created"] else "Updated"
            _ok(f"{verb}: {result['path']}")
            return f"<tool_result:write_file>\n{verb}: {path}\n</tool_result:write_file>"
        else:
            _err(result["error"])
            return f"<tool_result:write_file>\nError: {result['error']}\n</tool_result:write_file>"

    # ── search_files ──────────────────────────────────────
    elif name == "search_files":
        pattern = params.get("pattern", "")
        path    = params.get("path", ".")
        _tool_line("search_files", f"'{pattern}' in {path}")
        result  = search_files(pattern, path, base_dir=work_dir)
        text    = format_search_results(result)
        _info(f"{len(result.get('matches', []))} match(es)")
        return f"<tool_result:search_files>\n{text}\n</tool_result:search_files>"

    # ── delete_file ───────────────────────────────────────
    elif name == "delete_file":
        path = params.get("path", "")
        _tool_line("delete_file", path, yellow)
        _warn(f"Claude wants to DELETE: {path}")
        if not auto_mode:
            ans = input(f"  {orange('❯')} Confirm delete? {grey('[y/N]')} ").strip().lower()
            if ans not in ("y", "yes"):
                _info("Delete skipped.")
                return f"<tool_result:delete_file>\nSkipped (user declined).\n</tool_result:delete_file>"
        result = delete_file(path, base_dir=work_dir)
        if result["ok"]:
            _ok(f"Deleted: {result['path']}")
            return f"<tool_result:delete_file>\nDeleted: {path}\n</tool_result:delete_file>"
        else:
            _err(result["error"])
            return f"<tool_result:delete_file>\nError: {result['error']}\n</tool_result:delete_file>"

    # ── move_file ─────────────────────────────────────────
    elif name == "move_file":
        src = params.get("src", "")
        dst = params.get("dst", "")
        _tool_line("move_file", f"{src} → {dst}")
        if not auto_mode:
            ans = input(
                f"  {orange('❯')} Confirm move? {grey('[y/N]')} "
            ).strip().lower()
            if ans not in ("y", "yes"):
                _info("Move skipped.")
                return "<tool_result:move_file>\nSkipped (user declined).\n</tool_result:move_file>"
        result = move_file(src, dst, base_dir=work_dir)
        if result["ok"]:
            _ok(f"Moved: {src} → {dst}")
            return f"<tool_result:move_file>\nMoved: {src} → {dst}\n</tool_result:move_file>"
        else:
            _err(result["error"])
            return f"<tool_result:move_file>\nError: {result['error']}\n</tool_result:move_file>"

    # ── shell ─────────────────────────────────────────────
    elif name == "shell":
        command = params.get("command", "")
        _tool_line("shell", command)
        _warn(f"Claude wants to run: {white(command)}")
        if not auto_mode:
            ans = input(f"  {orange('❯')} Run command? {grey('[y/N]')} ").strip().lower()
            if ans not in ("y", "yes"):
                _info("Command skipped.")
                return f"<tool_result:shell>\nSkipped (user declined).\n</tool_result:shell>"
        try:
            proc = subprocess.run(
                command, shell=True, cwd=work_dir,
                capture_output=True, text=True, timeout=120
            )
            output = (proc.stdout + proc.stderr).strip()
            if proc.returncode == 0:
                _ok(f"exit 0")
            else:
                _warn(f"exit {proc.returncode}")
            # Print output to terminal
            if output:
                for line in output.split("\n"):
                    print(grey(f"     {line}"))
            return (f"<tool_result:shell>\n"
                    f"$ {command}\n"
                    f"exit code: {proc.returncode}\n"
                    f"{output}\n"
                    f"</tool_result:shell>")
        except subprocess.TimeoutExpired:
            _err("Command timed out after 120s")
            return f"<tool_result:shell>\nError: timed out\n</tool_result:shell>"
        except Exception as exc:
            _err(str(exc))
            return f"<tool_result:shell>\nError: {exc}\n</tool_result:shell>"

    # ── task_complete ─────────────────────────────────────
    elif name == "task_complete":
        summary = params.get("summary", "Task completed.")
        return f"__TASK_COMPLETE__:{summary}"

    else:
        _warn(f"Unknown tool: {name}")
        return f"<tool_result:{name}>\nError: unknown tool '{name}'\n</tool_result:{name}>"


# ═══════════════════════════════════════════════════════════
#  AGENTIC LOOP
# ═══════════════════════════════════════════════════════════

def run_agent(creds, user_message, model, session_state, work_dir,
              auto_mode=False, enable_reasoning=False, image_paths=None,
              effort="high"):
    """
    Agentic loop — client-driven approach:
    1. Read relevant files from disk and inject their contents into the prompt
    2. Stream Claude's response
    3. Parse code blocks + filename hints from the response
    4. In manual mode ask before each write; auto mode writes automatically
    5. Show a clean summary of what changed
    """
    perm_mode = "auto" if auto_mode else "manual"
    sys_prompt = SYSTEM_PROMPT.format(work_dir=work_dir, perm_mode=perm_mode)

    # ── Auto-load project files into context ──────────────
    # Only load files if the message looks like it needs code/file work
    if _needs_file_context(user_message):
        _action("◆", f"reading project files in {cyan(os.path.basename(work_dir))}...")
        project_files = read_folder(".", base_dir=work_dir)
        ok_files = [f for f in project_files if f.get("ok") and not f.get("error")]
        if ok_files:
            context_block = build_context_block(ok_files)
            _info(f"loaded {len(ok_files)} file(s) as context")
        else:
            context_block = f"(The working directory {work_dir} appears to be empty.)"
            _info("no files found in working directory")
        full_prompt = f"{sys_prompt}\n\n{context_block}\n\nPrompt: {user_message}"
    else:
        # Chitchat / simple question — just answer directly, no file loading
        full_prompt = f"{sys_prompt}\n\nUser: {user_message}"

    # Upload images if any
    attachments, files_for_api = [], []
    if image_paths:
        attachments, files_for_api, img_errors = _upload_images(creds, image_paths)
        for e in img_errors:
            _err(e)

    spinner = Spinner("claudex is thinking")
    spinner.start()
    _response_start()

    response, err = _stream(creds, full_prompt, model, session_state, spinner=spinner,
                           enable_reasoning=enable_reasoning, effort=effort,
                           attachments=attachments, files=files_for_api)

    spinner.stop()

    if err:
        _err(err)
        return
    if not response:
        return

    _response_end(len(response))

    # ── Extract and write code blocks ──────────────────────
    written  = _auto_write_blocks(response, work_dir, confirm=not auto_mode)
    shelled  = _auto_run_shells(response, work_dir, auto_mode=auto_mode)

    if written:
        print()
        _ok(f"{len(written)} file(s) written to disk:")
        for path in written:
            rel = os.path.relpath(path, work_dir)
            _info(f"  {cyan(rel)}")

    if shelled:
        print()
        _ok(f"{len(shelled)} shell command(s) executed")


# ═══════════════════════════════════════════════════════════
#  PROJECT MODE — whole folder in, changed files written back
# ═══════════════════════════════════════════════════════════

_PROJECT_FILE_RE = re.compile(
    r'<file\s+path=["\']([^"\']+)["\']\s*>\r?\n?(.*?)</file>',
    re.DOTALL | re.IGNORECASE,
)


def _path_within(root: str, path: str) -> bool:
    """Return True when path resolves inside root (following symlinks)."""
    root_real = os.path.realpath(root)
    try:
        target_real = os.path.realpath(path)
        return os.path.commonpath([root_real, target_real]) == root_real
    except (ValueError, OSError):
        return False


def _safe_project_path(work_dir: str, relpath: str) -> str | None:
    """Resolve a path and refuse anything outside the project directory."""
    relpath = (relpath or "").strip().replace("\\", "/")
    if not relpath or os.path.isabs(relpath):
        return None
    root = os.path.realpath(work_dir)
    dest = os.path.realpath(os.path.join(root, relpath))
    return dest if _path_within(root, dest) else None


def _outside_project_files(staged_files: list, work_dir: str) -> list:
    """Keep only explicitly staged files that are outside the project folder."""
    extras = []
    for entry in staged_files or []:
        path = entry.get("path") or ""
        if not path or not _path_within(work_dir, path):
            extras.append(entry)
    return extras


def _apply_project_zip(data: bytes, work_dir: str,
                       confirm: bool = False,
                       strip_wrapper: bool = True) -> list:
    """Apply changed/new files from a zip archive returned by the sandbox."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, OSError) as exc:
        _err(f"Edited project archive is not a valid zip: {exc}")
        return []

    with zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        names = [i.filename.replace("\\", "/") for i in infos]
        prefix = ""
        tops = {n.split("/", 1)[0] for n in names if n}
        if (strip_wrapper and len(tops) == 1 and names
                and all("/" in n for n in names)):
            only = next(iter(tops))
            if not os.path.exists(os.path.join(work_dir, only)):
                prefix = only + "/"

        written = []
        total_bytes = 0
        for info, raw_name in zip(infos, names):
            if stat.S_ISLNK(info.external_attr >> 16):
                continue
            rel = raw_name[len(prefix):] if prefix and raw_name.startswith(prefix) else raw_name
            while rel.startswith("./"):
                rel = rel[2:]
            parts = rel.split("/")
            if (not rel or rel.startswith("/")
                    or any(part in ("", ".", "..") for part in parts)):
                _warn(f"skipped archive entry with unsafe path: {raw_name}")
                continue
            if parts[0] == "__MACOSX" or any(p in IGNORE_DIRS for p in parts[:-1]):
                continue
            if parts[-1] in IGNORE_FILES:
                continue
            size = info.file_size
            if size > MAX_ARCHIVE_FILE_BYTES:
                _warn(f"skipped oversized archive entry: {rel}")
                continue
            if total_bytes + size > MAX_ARCHIVE_TOTAL_BYTES:
                _warn(f"skipped archive entry past size limit: {rel}")
                continue
            dest = _safe_project_path(work_dir, rel)
            if not dest:
                _warn(f"Refusing path outside project: {rel}")
                continue
            try:
                content = zf.read(info)
            except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
                _err(f"Failed to read archive entry {rel}: {exc}")
                continue
            total_bytes += len(content)
            old = None
            try:
                with open(dest, "rb") as fh:
                    old = fh.read()
            except OSError:
                old = None
            if old == content:
                continue
            action = "overwrite" if os.path.exists(dest) else "create"
            lines = content.count(b"\n") + 1
            _tool_line("write_file", f"{action} from sandbox: {rel}  ({lines} lines)")
            if confirm:
                ans = input(
                    f"  {orange('❯')} Write {cyan(rel)}? {grey('[y/N]')} "
                ).strip().lower()
                if ans not in ("y", "yes"):
                    _info("Write skipped.")
                    continue
            try:
                parent = os.path.dirname(dest)
                if parent:
                    os.makedirs(parent, exist_ok=True)
                with open(dest, "wb") as fh:
                    fh.write(content)
            except OSError as exc:
                _err(f"Failed to write {rel}: {exc}")
                continue
            _ok(f"{'Updated' if old is not None else 'Created'}: {dest}")
            written.append(dest)
        return written


_SANDBOX_PROJECT_ROOT = "/home/claude/project"
_SANDBOX_PROJECT_PATH_RE = re.compile(
    r"/home/claude/project/([^\s\"'`;&|<>()\[\]{},:]+)")
_RECOVERY_MAX_FILES = 150


def _sandbox_candidate_paths(conversation) -> list:
    """Find project-relative paths mentioned in sandbox tool calls."""
    paths, seen = [], set()

    def add(rel):
        rel = (rel or "").replace("\\", "/").strip()
        while rel.startswith("./"):
            rel = rel[2:]
        rel = rel.strip("/")
        if not rel:
            return
        parts = rel.split("/")
        if any(part in ("", ".", "..") for part in parts):
            return
        if parts[0] == "__MACOSX" or any(p in IGNORE_DIRS for p in parts[:-1]):
            return
        if parts[-1] in IGNORE_FILES or rel in seen:
            return
        seen.add(rel)
        paths.append(rel)

    def scan(text):
        if not isinstance(text, str) or "/home/claude/project" not in text:
            return
        for match in _SANDBOX_PROJECT_PATH_RE.finditer(text):
            add(match.group(1))

    def walk(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                if (key in ("path", "file_path", "filename", "file")
                        and isinstance(value, str)):
                    prefix = _SANDBOX_PROJECT_ROOT + "/"
                    if value.startswith(prefix):
                        add(value[len(prefix):])
                walk(value)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)
        elif isinstance(obj, str):
            scan(obj)

    if not isinstance(conversation, dict):
        return paths
    for msg in conversation.get("chat_messages") or []:
        content = msg.get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    walk(block.get("input"))
        elif isinstance(content, str):
            scan(content)
    return paths


def _recover_project_from_sandbox(creds, conv_id, work_dir,
                                  known_names=None, conversation=None,
                                  confirm=False):
    """Download changed files directly from /home/claude/project after zip failure.

    Returns (written_paths, had_changed_files).
    """
    candidates = _sandbox_candidate_paths(conversation)
    if known_names:
        for name in known_names:
            if name not in candidates:
                candidates.append(name)
            if len(candidates) >= _RECOVERY_MAX_FILES:
                break
    candidates = candidates[:_RECOVERY_MAX_FILES]
    if not candidates:
        return [], False
    bio = io.BytesIO()
    changed = 0
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in candidates:
            dest = _safe_project_path(work_dir, rel)
            if not dest:
                continue
            data, err = _download_from_code_execution(
                creds, conv_id, f"{_SANDBOX_PROJECT_ROOT}/{rel}")
            if err or data is None:
                continue
            if len(data) > MAX_ARCHIVE_FILE_BYTES:
                continue
            try:
                with open(dest, "rb") as fh:
                    if fh.read() == data:
                        continue
            except OSError:
                pass
            zf.writestr(rel, data)
            changed += 1
    if not changed:
        return [], False
    written = _apply_project_zip(
        bio.getvalue(), work_dir, confirm=confirm, strip_wrapper=False)
    return written, True


def _conversation_usage_limit(conversation) -> bool:
    if not isinstance(conversation, dict):
        return False
    for msg in reversed(conversation.get("chat_messages") or []):
        if msg.get("sender") == "assistant" or msg.get("role") == "assistant":
            return msg.get("stop_reason") == "usage_limit"
    return False


def _write_project_changes(response: str, work_dir: str,
                           confirm: bool = False) -> list:
    """Write <file path="..."> blocks from a project-mode response."""
    matches = list(_PROJECT_FILE_RE.finditer(response))
    if not matches:
        # Fall back to markdown code fences with a filename hint
        return _auto_write_blocks(response, work_dir, confirm=confirm,
                                  restrict_to=work_dir)

    written = []
    for m in matches:
        relpath = m.group(1).strip()
        content = m.group(2)
        dest = _safe_project_path(work_dir, relpath)
        if not dest:
            _err(f"Refusing path outside project: {relpath}")
            continue
        action = "overwrite" if os.path.exists(dest) else "create"
        lines = content.count("\n") + 1
        _tool_line("write_file", f"{action}: {relpath}  ({lines} lines)")
        if confirm:
            ans = input(
                f"  {orange('❯')} Write {cyan(relpath)}? {grey('[y/N]')} "
            ).strip().lower()
            if ans not in ("y", "yes"):
                _info("Write skipped.")
                continue
        result = write_file(dest, content, base_dir="/")
        if result["ok"]:
            _ok(f"{'Updated' if not result['created'] else 'Created'}: {dest}")
            written.append(dest)
        else:
            _err(f"Failed to write {relpath}: {result['error']}")
    return written


def _ensure_conversation(creds, model, session_state):
    existing = session_state.get("conv_id")
    if existing:
        return existing, None
    conv_id = str(uuid.uuid4())
    if not _create_conversation(creds, conv_id, model):
        return None, "Failed to create conversation"
    session_state["conv_id"] = conv_id
    session_state["created"] = True
    return conv_id, None


def run_project(creds, user_message, model, session_state, work_dir,
                auto_mode=False, enable_reasoning=False, effort="high",
                image_paths=None):
    """Single-round project edit: upload project zip (or text), write changed files."""
    _action("◆", f"loading project {cyan(os.path.basename(work_dir) or work_dir)}...")
    settings = load_settings()
    use_zip = bool(settings.get("project_zip", True))
    attachments, files_for_api = [], []
    full_prompt = None
    result_zip_path = None
    project_file_names = []

    if use_zip:
        zip_info = create_project_zip(work_dir)
        project_file_names = zip_info.get("names") or []
        skipped = zip_info.get("skipped") or []
        if skipped:
            _warn(f"skipped {len(skipped)} entry(s) from zip: "
                  f"{skipped[0]['relpath']} ({skipped[0]['reason']})")
        if zip_info.get("ok"):
            archive_path = zip_info["path"]
            existing_conv = bool(session_state.get("conv_id"))
            try:
                conv_id, err = _ensure_conversation(creds, model, session_state)
                if err:
                    _err(err)
                    return
                upload, err = _upload_to_code_execution(creds, conv_id, archive_path)
            finally:
                try:
                    os.unlink(archive_path)
                except OSError:
                    pass
            if err or not isinstance(upload, dict):
                _warn(f"project zip upload failed ({err or 'unexpected response'}); "
                      "falling back to inline text context")
            else:
                fuuid = (upload.get("file_uuid") or upload.get("uuid")
                         or upload.get("id"))
                if fuuid:
                    files_for_api.append(fuuid)
                zip_name = upload.get("file_name") or zip_info["name"]
                zip_path = (upload.get("path") or upload.get("sanitized_name")
                            or f"/mnt/user-data/uploads/{zip_name}")
                if image_paths:
                    img_files, img_errors = _upload_images_to_code_execution(
                        creds, conv_id, image_paths)
                    files_for_api.extend(img_files)
                    for e in img_errors:
                        _err(e)
                if existing_conv:
                    result_zip_path = (
                        f"/home/claude/claudex-result-{conv_id}-"
                        f"{uuid.uuid4().hex[:8]}.zip")
                else:
                    result_zip_path = f"/home/claude/claudex-result-{conv_id}.zip"
                full_prompt = (
                    f"{PROJECT_ZIP_SYSTEM_PROMPT.format(zip_name=zip_name, zip_path=zip_path, result_path=result_zip_path)}"
                    f"\n\nPrompt: {user_message}"
                )
                _ok(f"uploaded project zip: {zip_info['file_count']} file(s), "
                    f"{zip_info['total_bytes']:,} bytes")
        else:
            _warn(f"could not zip project ({zip_info.get('error')}); "
                  "using inline text context")

    if full_prompt is None:
        project_files = read_folder(".", base_dir=work_dir)
        outside = [
            f for f in project_files
            if f.get("path") and not _path_within(work_dir, f["path"])
        ]
        if outside:
            _warn(f"skipped {len(outside)} path(s) pointing outside project: "
                  f"{outside[0].get('relpath') or outside[0].get('path')}")
            project_files = [
                f for f in project_files
                if not f.get("path") or _path_within(work_dir, f["path"])
            ]
        ok_files = [f for f in project_files if f.get("ok") and not f.get("error")]
        errors = [
            f for f in project_files
            if f.get("error") and f.get("error") != "truncated"
        ]
        if ok_files:
            context_block = build_context_block(ok_files)
            _info(f"loaded {len(ok_files)} file(s) as context")
        else:
            context_block = "(The project directory is empty or contains no text files.)"
            _info("no text files found in project directory")
        if errors:
            _warn(f"{len(errors)} file(s) skipped: {errors[0]['relpath']}: {errors[0]['error']}")

        full_prompt = (
            f"{PROJECT_SYSTEM_PROMPT}\n\n{context_block}\n\n"
            f"Prompt: {user_message}"
        )
        if image_paths:
            attachments, img_files, img_errors = _upload_images(creds, image_paths)
            files_for_api.extend(img_files)
            for e in img_errors:
                _err(e)

    spinner = Spinner("claudex is editing the project")
    spinner.start()
    try:
        response, err = _stream(
            creds, full_prompt, model, session_state, silent=True,
            spinner=spinner, enable_reasoning=enable_reasoning, effort=effort,
            attachments=attachments, files=files_for_api,
        )
    finally:
        spinner.stop()

    if err:
        _err(err)
        return
    if not response:
        return

    usage_limited = (
        session_state.get("stop_reason") == "usage_limit"
        or bool(session_state.get("limit_reached"))
    )
    if usage_limited:
        _warn("Claude stopped early: usage limit reached")

    if result_zip_path:
        archive, dl_err = _download_from_code_execution(
            creds, session_state["conv_id"], result_zip_path)
        if not dl_err and archive:
            try:
                valid_zip = zipfile.is_zipfile(io.BytesIO(archive))
            except OSError:
                valid_zip = False
            if not valid_zip:
                dl_err = "downloaded file is not a valid zip"
        if not dl_err and archive:
            written = _apply_project_zip(
                archive, work_dir, confirm=not auto_mode)
            if not written:
                _info("no changed files in the edited project archive")
            prose = _PROJECT_FILE_RE.sub("", response).strip()
            if prose:
                print()
                print(grey("  " + prose.replace("\n", "\n  ")))
            return
        _warn(f"could not download edited project zip "
              f"({dl_err or 'empty archive'})")
        conversation, conv_err = _fetch_conversation(
            creds, session_state["conv_id"])
        if _conversation_usage_limit(conversation):
            usage_limited = True
        if usage_limited:
            _warn("Claude hit a usage limit before it finished - "
                  "recovering edited files directly from the sandbox")
        recovered, had_changes = _recover_project_from_sandbox(
            creds, session_state["conv_id"], work_dir,
            known_names=project_file_names, conversation=conversation,
            confirm=not auto_mode)
        if had_changes:
            if recovered:
                _ok(f"recovered {len(recovered)} changed file(s) "
                    "directly from the sandbox")
            prose = _PROJECT_FILE_RE.sub("", response).strip()
            if prose:
                print()
                print(grey("  " + prose.replace("\n", "\n  ")))
            return
        matched_tags = bool(_PROJECT_FILE_RE.search(response))
        if matched_tags:
            _write_project_changes(response, work_dir, confirm=not auto_mode)
            prose = _PROJECT_FILE_RE.sub("", response).strip()
        else:
            _warn("no file changes applied")
            prose = response.strip()
        if prose:
            print()
            print(grey("  " + prose.replace("\n", "\n  ")))
        return

    matched_tags = bool(_PROJECT_FILE_RE.search(response))
    written = _write_project_changes(response, work_dir, confirm=not auto_mode)
    if matched_tags:
        prose = _PROJECT_FILE_RE.sub("", response).strip()
    elif not written:
        prose = response.strip()
    else:
        prose = ""
    if prose:
        print()
        print(grey("  " + prose.replace("\n", "\n  ")))


# ── Intent classifier ─────────────────────────────────────
# Keywords that signal the user wants file/code work
_CODE_INTENT_RE = re.compile(
    r'\b(fix|edit|change|update|create|write|add|remove|delete|refactor|rename|move|'
    r'read|show|open|run|test|install|build|debug|implement|generate|scaffold|'
    r'modify|replace|rewrite|check|review|analyse|analyze|explain the code|'
    r'look at|go to|cd|file|folder|directory|project|function|class|method|'
    r'variable|import|module|package|script|program|code|bug|error|issue|'
    r'feature|task|cs50|pyfiglet|flask|django|react|node|python|javascript)\b',
    re.IGNORECASE
)

# Patterns that are clearly just greetings / chitchat
_CHITCHAT_RE = re.compile(
    r'^(hey|hi|hello|howdy|sup|what\'?s up|yo|good\s+(morning|afternoon|evening|day)|'
    r'how are you|how\'?s it going|thanks|thank you|ok|okay|cool|nice|great|got it|'
    r'sounds good|perfect|sure|yes|no|nope|yep|bye|goodbye|see you|later)\W*$',
    re.IGNORECASE
)

def _needs_file_context(message: str) -> bool:
    """Return True if the message likely involves file/code work."""
    msg = message.strip()
    # Explicit chitchat → no context needed
    if _CHITCHAT_RE.match(msg):
        return False
    # Very short message with no code keywords → no context
    if len(msg.split()) <= 4 and not _CODE_INTENT_RE.search(msg):
        return False
    # Contains a code/file keyword → load context
    if _CODE_INTENT_RE.search(msg):
        return True
    # Longer message with no clear signal → load context to be safe
    return len(msg.split()) > 8
# Matches lines like:  `filename.py`  or  **filename.py**  or  # filename.py
# or plain  filename.py  on a line by itself before a code fence
_FNAME_PATTERNS = [
    re.compile(r'^`([^`\n]+\.[a-zA-Z0-9]{1,10})`\s*$'),          # `file.py`
    re.compile(r'^\*\*([^*\n]+\.[a-zA-Z0-9]{1,10})\*\*\s*$'),    # **file.py**
    re.compile(r'^#+\s+([^\s\n]+\.[a-zA-Z0-9]{1,10})\s*$'),      # # file.py
    re.compile(r'^(?:file|save|create|write|update|edit)[\s:]+([^\s\n]+\.[a-zA-Z0-9]{1,10})', re.I),
    re.compile(r'^([^\s\n]+\.[a-zA-Z0-9]{1,10})\s*:?\s*$'),       # bare filename.ext
]

_FENCE_RE = re.compile(r'```(\w*)\n(.*?)```', re.DOTALL)


def _detect_filename(lines_before: list, lang: str, index: int) -> tuple:
    """
    Try to detect a target filename from the lines immediately before a code fence.
    Returns (filename, source) where source is 'hint' or 'auto'.
    """
    for line in reversed(lines_before[-4:]):   # check up to 4 lines back
        line = line.strip()
        if not line:
            continue
        for pat in _FNAME_PATTERNS:
            m = pat.match(line)
            if m:
                fname = m.group(1).strip().strip('`*')
                # Reject if it looks like a sentence fragment
                if ' ' not in fname and len(fname) < 120:
                    return fname, "hint"
        break   # only scan until we hit a non-empty line that didn't match

    # Auto-generate based on language
    ext_map = {
        "python":"py","javascript":"js","typescript":"ts","jsx":"jsx","tsx":"tsx",
        "java":"java","kotlin":"kt","go":"go","rust":"rs","c":"c","cpp":"cpp",
        "csharp":"cs","html":"html","css":"css","scss":"scss","json":"json",
        "yaml":"yml","toml":"toml","markdown":"md","sql":"sql",
        "bash":"sh","shell":"sh","powershell":"ps1","xml":"xml",
    }
    ext = ext_map.get(lang, "txt")
    return f"snippet_{index}.{ext}", "auto"


def _auto_write_blocks(response: str, work_dir: str, confirm: bool = False,
                       restrict_to: str | None = None) -> list:
    """
    Parse all non-shell code blocks from Claude's response,
    detect their target filenames, and write them to disk
    (asking per file when confirm=True). Returns list of written absolute paths.
    """
    written      = []
    response_lines = response.split("\n")
    index        = 0

    for m in _FENCE_RE.finditer(response):
        lang    = m.group(1).strip().lower()
        content = m.group(2)

        # Skip shell/bash blocks — handled by _auto_run_shells
        if lang in ("shell", "sh", "bash", "powershell", "cmd", "batch"):
            continue
        # Skip blocks that look like terminal output (starts with $ or >)
        first_line = content.strip().split("\n")[0]
        if first_line.startswith(("$", ">", "PS ", "C:\\")):
            continue

        index += 1
        start_line = response[:m.start()].count("\n")
        lines_before = response_lines[max(0, start_line - 5): start_line]

        filename, source = _detect_filename(lines_before, lang, index)

        stripped = content.strip()

        # Skip blocks that look like tables (markdown tables, alignment rows)
        if _looks_like_table(stripped):
            continue

        # Skip blocks that are mostly prose / explanations
        if _looks_like_prose(stripped):
            continue

        # If auto-generated name AND block looks like example output, skip it
        if source == "auto":
            if (stripped.startswith(("$", ">", "PS ", "C:\\", "python ", "Input:"))
                    or "\n" not in stripped          # single-line snippets
                    or len(stripped) < 50):          # too short to be real code
                continue

        # Resolve against work_dir
        dest = os.path.normpath(os.path.join(work_dir, filename))
        if restrict_to and not _path_within(restrict_to, dest):
            _err(f"Refusing path outside project: {filename}")
            continue

        action = "overwrite" if os.path.exists(dest) else "create"
        lines  = content.count("\n") + 1
        _tool_line("write_file", f"{action}: {filename}  ({lines} lines, {lang or '?'})  [via: {source}]")
        if confirm:
            ans = input(
                f"  {orange('❯')} Write {cyan(filename)}? {grey('[y/N]')} "
            ).strip().lower()
            if ans not in ("y", "yes"):
                _info("Write skipped.")
                continue

        result = write_file(dest, content, base_dir="/")  # dest is already absolute
        if result["ok"]:
            _ok(f"{'Updated' if not result['created'] else 'Created'}: {dest}")
            written.append(dest)
        else:
            _err(f"Failed to write {filename}: {result['error']}")

    return written


def _looks_like_table(text: str) -> bool:
    """Return True if the text looks like a markdown table."""
    lines = text.split("\n")
    if len(lines) < 2:
        return False
    table_line_count = 0
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        # Markdown table separator: |---|---| or |:---|:---:|---|
        if re.match(r'^\|?[\s\-:]+\|[\s\-:]+\|', stripped):
            table_line_count += 1
        # Rows with 2+ pipe columns
        elif stripped.count('|') >= 2:
            table_line_count += 1
    return table_line_count >= 2 and table_line_count / max(len(lines), 1) > 0.4


def _looks_like_prose(text: str) -> bool:
    """Return True if the text looks like prose/explanation rather than code."""
    lines = text.split("\n")
    if not lines:
        return False
    code_indicators = 0
    prose_indicators = 0
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        # Code indicators
        if re.match(r'^(import |from |def |class |if |else |for |while |return |# |// |/\*|\* |\-\-\-|\.\.\.|\|\||&&|=>|:\s*$)', stripped):
            code_indicators += 1
        elif re.search(r'[=+*/<>!]=|;\s*$|{\s*$|}\s*$|\(\s*$', stripped):
            code_indicators += 1
        # Prose indicators
        elif re.match(r'^[A-Z][a-z]+.*[.!?]$', stripped) and len(stripped.split()) > 5:
            prose_indicators += 1
        elif re.match(r'^(Note|Warning|Tip|Example|Here|This|That|These|Those|When|If|You|We|It|They)\b', stripped):
            prose_indicators += 1
    total = code_indicators + prose_indicators
    if total == 0:
        return False
    return prose_indicators > code_indicators * 1.5


_SHELL_FENCE_RE = re.compile(r'```(?:shell|sh|bash|powershell|cmd|batch)\n(.*?)```', re.DOTALL | re.IGNORECASE)


def _auto_run_shells(response: str, work_dir: str, auto_mode: bool = False) -> list:
    """
    Find shell code blocks in the response and run each one (asking first
    unless auto_mode is on). Returns list of commands that were executed.
    """
    executed = []
    for m in _SHELL_FENCE_RE.finditer(response):
        command = m.group(1).strip()
        if not command:
            continue
        print()
        _tool_line("shell", command)
        _warn(f"Claude suggests running: {white(command)}")
        if not auto_mode:
            ans = input(f"  {orange('❯')} Run? {grey('[y/N]')} ").strip().lower()
            if ans not in ("y", "yes"):
                _info("Skipped.")
                continue
        try:
            proc = subprocess.run(
                command, shell=True, cwd=work_dir,
                capture_output=True, text=True, timeout=120
            )
            output = (proc.stdout + proc.stderr).strip()
            if proc.returncode == 0:
                _ok(f"exit 0")
            else:
                _warn(f"exit {proc.returncode}")
            if output:
                for line in output.split("\n"):
                    print(grey(f"     {line}"))
            executed.append(command)
        except Exception as exc:
            _err(str(exc))
    return executed


# ═══════════════════════════════════════════════════════════
#  CHROME HELPERS
# ═══════════════════════════════════════════════════════════

def _find_chrome():
    candidates = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        shutil.which("chrome"), shutil.which("google-chrome"), shutil.which("chromium"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            _ok(f"Found Chrome: {c}")
            return c
    return None

def _get_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

def _launch_real_chrome(chrome_path, url="https://claude.ai"):
    ensure_private_dir(PROFILE)
    cdp_port = _get_free_port()
    cmd = [chrome_path, f"--remote-debugging-port={cdp_port}",
           "--remote-debugging-address=127.0.0.1", f"--user-data-dir={PROFILE}",
           "--no-first-run", "--no-default-browser-check", url]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _ok(f"Chrome launched (PID {proc.pid}, CDP port {cdp_port})")
        time.sleep(3)
        return proc, cdp_port
    except Exception as e:
        _err(f"Failed to launch Chrome: {e}")
        return None, 0

def do_login():
    chrome = _find_chrome()
    if not chrome:
        _err("Chrome not found.")
        return
    input(f"  {orange('❯')} Press ENTER to open Chrome...")
    proc, _ = _launch_real_chrome(chrome)
    if not proc: return
    _info("Waiting for Chrome to close...")
    proc.wait()
    _ok("Profile saved.")


# ═══════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════

def resolve_model(name): return MODEL_ALIASES.get(name, name)

def _load_requested_context(file_paths, folder_paths, work_dir):
    staged = []
    for path in file_paths or []:
        entry = read_file(os.path.expanduser(path), base_dir=work_dir)
        if entry.get("error"):
            _warn(f"Could not stage {path}: {entry['error']}")
        else:
            staged.append(entry)
    for path in folder_paths or []:
        entries = read_folder(os.path.expanduser(path), base_dir=work_dir)
        ok_entries = [entry for entry in entries if not entry.get("error")]
        staged.extend(ok_entries)
        errors = [entry for entry in entries if entry.get("error")]
        if errors:
            _warn(f"Could not fully stage {path}: {errors[0]['error']}")
    return staged

def main():
    _print_banner()

    ap = argparse.ArgumentParser(description="CLAUDEX — Agentic CLI for Claude.ai")
    ap.add_argument("--login",         action="store_true")
    ap.add_argument("--auto-fetch",    action="store_true",
                    help="one-off: launch Chrome + CDP to grab cookies")
    ap.add_argument("--manual",        action="store_true")
    ap.add_argument("--prompt",        type=str)
    ap.add_argument("--model",         type=str)
    ap.add_argument("--org-id",        type=str)
    ap.add_argument("--conv-id",       type=str)
    ap.add_argument("--cookie",        type=str)
    ap.add_argument("--import-cookies", type=str, metavar="FILE",
                    help="import accounts from a file of: Name \"sessionKey=...; ...\"")
    ap.add_argument("--accounts",      action="store_true",
                    help="list saved cookie accounts")
    ap.add_argument("--account",       type=str, metavar="NAME",
                    help="use this saved account (and remember it)")
    ap.add_argument("--delete-account", type=str, metavar="NAME",
                    help="delete a saved account")
    ap.add_argument("--settings",      action="store_true",
                    help="show settings and file locations")
    ap.add_argument("--set",           action="append", metavar="KEY=VALUE",
                    help="change a setting, e.g. --set auto_fetch_browser=false")
    ap.add_argument("--no-stealth",    action="store_true")
    ap.add_argument("--auto",          action="store_true",
                    help="one-off: auto mode (no write/command confirmations)")
    ap.add_argument("--effort",        type=str, choices=EFFORT_LEVELS,
                    help="thinking effort: low | medium | high | max")
    ap.add_argument("--reasoning",     action="store_true")
    ap.add_argument("--clear-session", action="store_true")
    ap.add_argument("--file",   type=str, action="append", metavar="PATH")
    ap.add_argument("--folder", type=str, action="append", metavar="PATH")
    args = ap.parse_args()

    settings = load_settings(create=True)

    if args.set:
        for item in args.set:
            if "=" not in item:
                _err(f"expected KEY=VALUE, got: {item}")
                return
            key, value = item.split("=", 1)
            try:
                new_value = set_setting(key.strip(), value)
            except (KeyError, ValueError) as exc:
                _err(str(exc))
                return
            shown = json.dumps(new_value) if not isinstance(new_value, str) else new_value
            _ok(f"{key.strip()} = {shown}")
        settings = load_settings()

    other_action = any([
        args.clear_session, args.login, args.accounts, args.delete_account,
        args.import_cookies, args.auto_fetch, args.manual, args.prompt,
        args.org_id, args.cookie,
    ])
    if args.set and not other_action and not args.settings:
        _print_settings(settings)
        return
    if args.settings:
        _print_settings(settings)
        if not other_action:
            return

    if args.clear_session:
        CredentialManager().clear(); return
    if args.login:
        do_login(); return

    creds = CredentialManager()

    if args.accounts:
        if args.account:
            creds.use_account(args.account)
        creds.list_accounts()
        return

    if args.delete_account:
        creds.delete_account(args.delete_account); return

    if args.import_cookies:
        if not creds.import_cookies(args.import_cookies,
                                    preferred_account=args.account):
            return
        creds.list_accounts()
        if not args.prompt:
            return

    if args.auto_fetch:
        if not creds.auto_fetch(account=args.account): return
    elif args.manual:
        if not creds.manual_input(account=args.account): return
    elif args.org_id and args.cookie:
        creds.account = args.account or settings.get("default_account") or "default"
        creds.org_id  = args.org_id
        creds.conv_id = args.conv_id or str(uuid.uuid4())
        creds._parse_cookies(args.cookie)
        if not creds.org_id:
            creds.org_id = creds.cookies.get("lastActiveOrg")
        creds.save()
    elif args.account:
        if not creds.use_account(args.account): return
    else:
        if not creds.load():
            if creds.load_error:
                _err(creds.load_error)
                return
            if settings.get("auto_fetch_browser"):
                _warn("No saved credentials; auto_fetch_browser is on — launching Chrome...")
                if not creds.auto_fetch(): return
            else:
                _err("No saved credentials.")
                _info("Import cookie file:  python claude_ai_client.py --import-cookies cookies.txt")
                _info("Enable auto fetch:   python claude_ai_client.py --set auto_fetch_browser=true")
                _info(f"Settings: {settings_path()}")
                return

    if not creds.org_id and not creds.ensure_org_id():
        _err("Could not determine org_id for this account "
             "(no lastActiveOrg cookie and /api/organizations failed)")
        return
    if not creds.is_valid():
        _err("Invalid credentials"); return
    if not HAS_CFFI and std_requests is None:
        _err("No HTTP client installed. Run: pip install curl_cffi")
        return

    model    = resolve_model(args.model or settings.get("default_model") or "sonnet")
    stealth  = bool(settings.get("stealth", False)) and not args.no_stealth
    auto_mode = bool(settings.get("auto_mode", False)) or args.auto
    project_mode = bool(settings.get("project_mode", True))
    enable_reasoning = bool(settings.get("reasoning", True)) or args.reasoning
    effort = str(args.effort or settings.get("reasoning_effort") or "high").lower()
    if effort not in EFFORT_LEVELS:
        effort = "high"
    work_dir = os.getcwd()
    session  = {"conv_id": None, "created": False}
    staged_files = _load_requested_context(args.file, args.folder, work_dir)

    def _cleanup():
        if stealth and session.get("conv_id") and session.get("created"):
            _action("◆", "cleaning up session...", grey)
            _delete_conversation(creds, session["conv_id"])
            _ok("session cleaned")
            session["conv_id"] = None; session["created"] = False

    def _show_status():
        _status_bar(model, work_dir, mode="auto" if auto_mode else "manual",
                    reasoning=enable_reasoning, account=creds.account,
                    effort=effort, project_mode=project_mode)

    session_list = []
    session_meta_cache = {}
    sessions_next_cursor = None
    timeout_seconds = int(load_settings().get("request_timeout", 1200) or 1200)
    timeout_deadline = time.monotonic() + timeout_seconds

    def _reset_timeout_timer(announce=True):
        nonlocal timeout_seconds, timeout_deadline
        try:
            value = int(load_settings().get("request_timeout", 1200) or 1200)
        except (TypeError, ValueError):
            value = 1200
        timeout_seconds = value
        timeout_deadline = time.monotonic() + timeout_seconds
        if announce:
            minutes, secs = divmod(timeout_seconds, 60)
            if minutes:
                label = f"{minutes}m {secs:02d}s"
            else:
                label = f"{secs}s"
            _ok(f"timer reset — request timeout: {label} ({timeout_seconds}s)")

    def _select_session(conv_id, item=None):
        _cleanup()
        session["conv_id"] = conv_id
        session["created"] = False
        meta = session_meta_cache.get(conv_id) or {}
        if meta.get("last_message") is None:
            conversation, ferr = _fetch_conversation(creds, conv_id)
            if not ferr and isinstance(conversation, dict):
                if meta.get("turns") is None:
                    preview, turns = _summarize_conversation(conversation)
                    meta["preview"] = preview
                    meta["turns"] = turns
                meta["last_message"] = _extract_last_assistant_message(conversation)
            else:
                meta["last_message"] = ""
                if ferr:
                    _warn(f"could not load last message: {ferr}")
            session_meta_cache[conv_id] = meta
        name = str((item or {}).get("name") or "").strip()
        title = (name or str(meta.get("preview") or "").strip()
                 or "(untitled)")
        if len(title) > 72:
            title = title[:69].rstrip() + "..."
        _ok(f"continuing conversation: {title}")
        _info(f"conv_id: {conv_id}  ·  send a message to continue · /new for fresh chat")
        _print_last_assistant_message(meta.get("last_message"))

    _show_status()
    _info(f"account {creds.account or '?'}  ({accounts_path()})")
    _info(f"settings {settings_path()}")
    _info(f"http    {'curl_cffi' if HAS_CFFI else 'requests'}")
    print(grey("  Type /help for commands, exit to quit"))
    print()

    # ── Single prompt mode ───────────────────────────────
    if args.prompt:
        prompt = args.prompt
        if staged_files:
            if project_mode:
                extras = _outside_project_files(staged_files, work_dir)
                if extras:
                    prompt = f"{build_context_block(extras)}\n\nPrompt: {prompt}"
            else:
                prompt = f"{build_context_block(staged_files)}\n\nPrompt: {prompt}"
        try:
            if project_mode:
                run_project(creds, prompt, model, session, work_dir,
                            auto_mode=auto_mode, enable_reasoning=enable_reasoning,
                            effort=effort)
            else:
                run_agent(creds, prompt, model, session, work_dir,
                          auto_mode=auto_mode, enable_reasoning=enable_reasoning,
                          effort=effort)
        finally:
            _cleanup()
        return

    # ── Interactive REPL ─────────────────────────────────
    staged_images = []
    last_response_path = os.path.join(DIR, "last_response.txt")

    try:
        while True:
            cwd_short    = os.path.basename(work_dir) or work_dir
            staged_badge = grey(f" [{len(staged_files)} staged]") if staged_files else ""
            prompt_str   = f"  {orange(cwd_short)}{staged_badge} {orange('❯')} "
            try:
                inp = input(prompt_str).strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not inp: continue
            if inp.lower() in ("exit", "quit", "q"): break

            # ── Slash commands ───────────────────────────
            if inp.startswith("/"):
                parts_cmd = inp.split(None, 1)
                cmd = parts_cmd[0].lower()
                arg = parts_cmd[1].strip() if len(parts_cmd) > 1 else ""

                if cmd == "/help":
                    _print_help()

                elif cmd == "/models":
                    _print_models(model)

                elif cmd == "/model":
                    if not arg:
                        _info(f"current: {model}")
                    else:
                        new = resolve_model(arg)
                        if new != model:
                            _cleanup()
                            session["conv_id"] = None; session["created"] = False
                            model = new
                            _ok(f"model → {model}")
                            _show_status()
                        else:
                             _info(f"already on {model}")

                elif cmd in ("/thinking", "/reasoning", "/effort"):
                    low = arg.lower()
                    if cmd == "/effort":
                        if not arg:
                            _info(f"thinking: {'on' if enable_reasoning else 'off'}  effort: {effort}")
                        elif low in EFFORT_LEVELS:
                            effort = low
                            _ok(f"effort → {effort}")
                            _show_status()
                        else:
                            _err(f"usage: /effort <{'|'.join(EFFORT_LEVELS)}>")
                    elif not arg:
                        _info(f"thinking: {'on' if enable_reasoning else 'off'}  effort: {effort}")
                    elif low in ("on", "true", "yes", "1"):
                        enable_reasoning = True
                        _ok("thinking → on")
                        _show_status()
                    elif low in ("off", "false", "no", "0"):
                        enable_reasoning = False
                        _ok("thinking → off")
                        _show_status()
                    elif low in EFFORT_LEVELS:
                        effort = low
                        enable_reasoning = True
                        _ok(f"thinking → on  (effort {effort})")
                        _show_status()
                    else:
                        _err("usage: /thinking [on|off|low|medium|high|max]")

                elif cmd == "/auto" or cmd == "/manual":
                    low = arg.lower()
                    if cmd == "/manual":
                        auto_mode = False
                        _ok("mode → manual (confirm writes/commands)")
                        _show_status()
                    elif not arg:
                        _info(f"mode: {'auto' if auto_mode else 'manual'}")
                    elif low in ("on", "true", "yes", "1", "auto"):
                        auto_mode = True
                        _ok("mode → auto (writes/commands run without asking)")
                        _show_status()
                    elif low in ("off", "false", "no", "0", "manual"):
                        auto_mode = False
                        _ok("mode → manual (confirm writes/commands)")
                        _show_status()
                    else:
                        _err("usage: /auto [on|off]")

                elif cmd == "/project":
                    low = arg.lower()
                    if not arg:
                        _info(f"mode: {'project' if project_mode else 'agentic'}")
                    elif low in ("on", "true", "yes", "1", "project"):
                        project_mode = True
                        _ok("mode → project (send whole folder, write returned files)")
                        _show_status()
                    elif low in ("off", "false", "no", "0", "agentic"):
                        project_mode = False
                        _ok("mode → agentic (legacy tool prompt)")
                        _show_status()
                    else:
                        _err("usage: /project [on|off]")

                elif cmd == "/sessions":
                    parts = arg.split(None, 1)
                    sub = parts[0].strip() if parts else ""
                    low = sub.lower()
                    if not sub:
                        items, cursor, lerr = _list_conversations(
                            creds, limit=20)
                        if lerr:
                            _err(lerr)
                        else:
                            session_list = list(items)
                            sessions_next_cursor = cursor
                            _populate_session_meta(
                                creds, session_list, session_meta_cache)
                            _print_session_list(
                                session_list, 1, session.get("conv_id"),
                                session_meta_cache)
                            if sessions_next_cursor:
                                _info("more history: /sessions more")
                    elif low == "more":
                        if not sessions_next_cursor:
                            _info("no more conversations")
                        else:
                            items, cursor, lerr = _list_conversations(
                                creds, limit=20,
                                cursor=sessions_next_cursor)
                            if lerr:
                                _err(lerr)
                            else:
                                known = {
                                    item.get("uuid") or item.get("id")
                                    for item in session_list
                                }
                                start = len(session_list) + 1
                                new_items = [
                                    item for item in items
                                    if (item.get("uuid") or item.get("id"))
                                    not in known
                                ]
                                session_list.extend(new_items)
                                sessions_next_cursor = cursor
                                _populate_session_meta(
                                    creds, new_items, session_meta_cache)
                                if not new_items:
                                    _info("no more conversations")
                                else:
                                    _print_session_list(
                                        new_items, start,
                                        session.get("conv_id"),
                                        session_meta_cache)
                                    if sessions_next_cursor:
                                        _info("more history: /sessions more")
                    elif low == "current":
                        active = session.get("conv_id")
                        if not active:
                            _info("no active conversation — next prompt "
                                  "starts a fresh chat")
                        else:
                            if active not in session_meta_cache:
                                conv, ferr = _fetch_conversation(creds, active)
                                if not ferr and isinstance(conv, dict):
                                    preview, turns = _summarize_conversation(conv)
                                    session_meta_cache[active] = {
                                        "preview": preview, "turns": turns,
                                        "last_message": _extract_last_assistant_message(conv)}
                            meta = session_meta_cache.get(active) or {}
                            title = (str(meta.get("preview") or "").strip()
                                     or "(untitled)")
                            if len(title) > 72:
                                title = title[:69].rstrip() + "..."
                            _info(f"active conversation: {title}")
                            _info(f"conv_id: {active}  ·  /new for fresh chat")
                    else:
                        if not session_list:
                            items, cursor, lerr = _list_conversations(
                                creds, limit=20)
                            if lerr:
                                _err(lerr)
                            else:
                                session_list = list(items)
                                sessions_next_cursor = cursor
                        target_item = None
                        target_id = None
                        handled = False
                        if sub.isdigit():
                            idx = int(sub)
                            if idx < 1:
                                _err("conversation number must be 1 or higher")
                                handled = True
                            elif (idx <= len(session_list)
                                  or (idx <= 1000 and len(sub) <= 4)):
                                while (idx > len(session_list)
                                       and sessions_next_cursor):
                                    items, cursor, lerr = _list_conversations(
                                        creds, limit=20,
                                        cursor=sessions_next_cursor)
                                    if lerr:
                                        _err(lerr)
                                        handled = True
                                        break
                                    if not items:
                                        sessions_next_cursor = None
                                        break
                                    known = {
                                        item.get("uuid") or item.get("id")
                                        for item in session_list
                                    }
                                    session_list.extend(
                                        item for item in items
                                        if (item.get("uuid") or item.get("id"))
                                        not in known)
                                    sessions_next_cursor = cursor
                                if idx <= len(session_list):
                                    target_item = session_list[idx - 1]
                                    target_id = (target_item.get("uuid")
                                                 or target_item.get("id"))
                                    handled = True
                                elif not handled:
                                    _err(f"no conversation #{idx} "
                                         f"(only {len(session_list)} loaded)")
                                    handled = True
                        if not handled:
                            q = sub.lower()
                            matches = []
                            for item in session_list:
                                uid = str(item.get("uuid") or item.get("id") or "")
                                if uid.lower() == q:
                                    matches = [item]
                                    break
                                if uid.lower().startswith(q):
                                    matches.append(item)
                            if len(matches) == 1:
                                target_item = matches[0]
                                target_id = (target_item.get("uuid")
                                             or target_item.get("id"))
                            elif len(matches) > 1:
                                choices = ", ".join(
                                    str(m.get("uuid") or m.get("id"))[:8]
                                    for m in matches[:5])
                                _err(f"ambiguous prefix — matches: {choices}")
                            elif len(q) == 36 and re.fullmatch(
                                    r"[0-9a-f-]{36}", q):
                                conv, ferr = _fetch_conversation(creds, q)
                                if ferr or not isinstance(conv, dict):
                                    _err(ferr or f"conversation not found: {sub}")
                                else:
                                    target_id = conv.get("uuid") or q
                                    target_item = conv
                                    preview, turns = _summarize_conversation(conv)
                                    session_meta_cache[target_id] = {
                                        "preview": preview, "turns": turns,
                                        "last_message": _extract_last_assistant_message(conv)}
                            else:
                                _err(f"no conversation matching: {sub}")
                        if target_id:
                            if target_id not in session_meta_cache:
                                _populate_session_meta(
                                    creds, [target_item], session_meta_cache)
                            _select_session(target_id, target_item)

                elif cmd == "/refresh":
                    _reset_timeout_timer()

                elif cmd == "/accounts":
                    creds.list_accounts()

                elif cmd == "/account":
                    cmd_parts = arg.split(None, 1) if arg else []
                    if not cmd_parts:
                        _info(f"account: {creds.account or '(none)'}")
                        creds.list_accounts()
                    elif cmd_parts[0].lower() == "delete":
                        if len(cmd_parts) < 2:
                            _info("usage: /account delete <name>")
                        else:
                            target = cmd_parts[1].strip()
                            try:
                                resolved = resolve_account_name(target, load_accounts())
                            except KeyError:
                                resolved = None
                            if resolved and resolved == creds.account:
                                _cleanup()
                            if creds.delete_account(target):
                                session["conv_id"] = None; session["created"] = False
                                session_list.clear()
                                session_meta_cache.clear()
                                sessions_next_cursor = None
                                if creds.account:
                                    creds.ensure_org_id()
                                    _show_status()
                                else:
                                    _warn("no active account — import cookies or use /account <name>")
                    else:
                        _cleanup()
                        if creds.use_account(arg):
                            if not creds.ensure_org_id():
                                _warn("Could not resolve org_id for this account")
                            session["conv_id"] = None; session["created"] = False
                            session_list.clear()
                            session_meta_cache.clear()
                            sessions_next_cursor = None
                            _ok(f"account → {creds.account}")
                            _show_status()
                        else:
                            _info(f"still using: {creds.account or '(none)'}")

                elif cmd == "/import-cookies":
                    if not arg:
                        _info("usage: /import-cookies <file>")
                    else:
                        _cleanup()
                        if creds.import_cookies(os.path.expanduser(arg)):
                            creds.list_accounts()
                            if creds.load():
                                creds.ensure_org_id()
                                session["conv_id"] = None; session["created"] = False
                                session_list.clear()
                                session_meta_cache.clear()
                                sessions_next_cursor = None
                                _show_status()
                            else:
                                _warn(creds.load_error or "imported, but no account selected")

                elif cmd == "/settings":
                    if not arg:
                        _print_settings(load_settings(create=True))
                    else:
                        bits = arg.split(None, 1)
                        key = bits[0]
                        if len(bits) == 1:
                            current = load_settings(create=True)
                            if key not in DEFAULT_SETTINGS:
                                _err(f"unknown setting: {key}. Valid: {', '.join(DEFAULT_SETTINGS)}")
                            else:
                                value = current.get(key)
                                shown = json.dumps(value) if not isinstance(value, str) else value
                                _info(f"{key} = {shown}")
                        else:
                            try:
                                value = set_setting(key, bits[1])
                            except (KeyError, ValueError) as exc:
                                _err(str(exc))
                            else:
                                shown = json.dumps(value) if not isinstance(value, str) else value
                                _ok(f"{key} = {shown}")
                                if key == "stealth": stealth = bool(value)
                                elif key == "auto_mode": auto_mode = bool(value)
                                elif key == "project_mode": project_mode = bool(value)
                                elif key == "reasoning": enable_reasoning = bool(value)
                                elif key == "reasoning_effort": effort = str(value).lower()
                                elif key in ("default_account", "default_model"):
                                    _info("applies next time claudex starts")
                                _show_status()

                elif cmd == "/cd":
                    if not arg:
                        _info(f"workdir: {work_dir}")
                    else:
                        target = os.path.normpath(os.path.expanduser(arg))
                        if not os.path.isabs(target):
                            target = os.path.normpath(os.path.join(work_dir, arg))
                        if not os.path.isdir(target):
                            _err(f"not a directory: {target}")
                        else:
                            work_dir = target
                            os.chdir(work_dir)
                            _ok(f"workdir → {cyan(work_dir)}")
                            _show_status()

                elif cmd == "/ls":
                    target = os.path.expanduser(arg) if arg else work_dir
                    if not os.path.isabs(target):
                        target = os.path.join(work_dir, target)
                    result = list_dir(target, base_dir=work_dir)
                    if not result["ok"]:
                        _err(result["error"])
                    else:
                        for e in result["entries"]:
                            if e["type"] == "dir":
                                print(f"     {cyan(e['name'] + '/')}")
                            else:
                                from local_context import _fmt_size
                                print(grey(f"     {e['name']}  ({_fmt_size(e['size'])})"))
                        _info(f"{len(result['entries'])} items")

                elif cmd == "/new":
                    _cleanup()
                    session["conv_id"] = None; session["created"] = False
                    _ok("fresh conversation")

                elif cmd == "/clear-session":
                    creds.clear()
                    _warn("credentials wiped — import cookies again or use /account after re-importing")
                    break

                elif cmd == "/file":
                    if not arg: _info("usage: /file <path>")
                    else:
                        entry = read_file(os.path.expanduser(arg), base_dir=work_dir)
                        if entry.get("error"): _err(entry["error"])
                        else:
                            staged_files.append(entry)
                            size_kb = f"{entry['size']/1024:.1f} KB"
                            _action("◆", f"staged  {cyan(entry['relpath'])}  {grey(size_kb)}")

                elif cmd == "/folder":
                    if not arg: _info("usage: /folder <path>")
                    else:
                        entries = read_folder(os.path.expanduser(arg), base_dir=work_dir)
                        ok = [e for e in entries if not e.get("error")]
                        errors = [e for e in entries if e.get("error")]
                        if ok:
                            staged_files.extend(ok)
                            _action("◆", f"staged {len(ok)} file(s) from {cyan(arg)}")
                        else:
                            _err(errors[0]["error"] if errors else f"no files found in {arg}")
                        if ok and errors:
                            _warn(f"some files could not be loaded: {errors[0]['error']}")

                elif cmd == "/context":
                    if arg.lower() == "clear":
                        staged_files.clear(); _ok("cleared")
                    else:
                        if not staged_files: _info("nothing staged")
                        else:
                            _action("◆", f"{len(staged_files)} staged file(s):")
                            print(format_file_summary(staged_files))

                elif cmd == "/image":
                    if not arg: _info("usage: /image <path>")
                    else:
                        path = os.path.expanduser(arg)
                        if not os.path.isabs(path):
                            path = os.path.join(work_dir, path)
                        if not os.path.isfile(path):
                            _err(f"not a file: {path}")
                        elif not is_image_path(path):
                            _err(f"not a supported image: {path}")
                        else:
                            staged_images.append(path)
                            _ok(f"staged image: {cyan(os.path.basename(path))}")

                elif cmd == "/save":
                    save_dir = os.path.expanduser(arg) if arg else work_dir
                    if not os.path.exists(last_response_path):
                        _err("no last response yet")
                    else:
                        with open(last_response_path, "r", encoding="utf-8") as f:
                            last = f.read()
                        blocks = extract_code_blocks(last)
                        if not blocks: _warn("no code blocks in last response")
                        else:
                            _action("◆", f"{len(blocks)} block(s) → {cyan(save_dir)}")
                            written = write_files(blocks, base_dir=save_dir, confirm=True)
                            if written: _ok(f"{len(written)} file(s) written")

                else:
                    _err(f"unknown command: {cmd}  — try /help")

                continue

            # ── Agent turn ───────────────────────────────
            print()

            # Resolve @mentions + staged files into extra context
            clean_inp, mention_ctx, mention_images = parse_at_mentions(inp, base_dir=work_dir)
            staged_ctx = ""
            if staged_files:
                if project_mode:
                    extras = _outside_project_files(staged_files, work_dir)
                    if extras:
                        staged_ctx = build_context_block(extras)
                        _action("◆", f"attaching {len(extras)} extra staged file(s)")
                else:
                    staged_ctx = build_context_block(staged_files)
                    _action("◆", f"attaching {len(staged_files)} staged file(s)")
                staged_files.clear()

            extra_ctx = "\n".join(filter(None, [staged_ctx, mention_ctx]))

            # Build the final user message
            user_msg = clean_inp
            if extra_ctx:
                user_msg = f"{extra_ctx}\n\nPrompt: {clean_inp}"

            # Gather image paths from @mentions and /image staging
            image_paths = list(mention_images)
            if staged_images:
                image_paths.extend(staged_images)
                _action("◆", f"staged {len(staged_images)} image(s)")
                staged_images.clear()

            _reset_timeout_timer(announce=False)
            if project_mode:
                # Continue the active/selected conversation until /new.
                run_project(creds, user_msg, model, session, work_dir,
                            auto_mode=auto_mode,
                            enable_reasoning=enable_reasoning,
                            effort=effort, image_paths=image_paths)
            else:
                run_agent(creds, user_msg, model, session, work_dir,
                          auto_mode=auto_mode, enable_reasoning=enable_reasoning,
                          effort=effort, image_paths=image_paths)
            print()

    finally:
        _cleanup()


if __name__ == "__main__":
    main()
