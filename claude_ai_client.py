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
import argparse, json, os, re, sys, uuid, time, copy, subprocess, shutil, threading
import datetime, socket, stat

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except:
        pass

# ── Local tool layer ─────────────────────────────────────
from local_context import (
    list_dir, format_dir_listing,
    read_file, write_file,
    search_files, format_search_results,
    delete_file, move_file,
    read_folder, build_context_block,
    parse_at_mentions, extract_code_blocks, write_files,
    format_file_summary,
)

# ═══════════════════════════════════════════════════════════
#  DEPENDENCY CHECK
# ═══════════════════════════════════════════════════════════

try:
    from curl_cffi import requests as cffi_requests
    HAS_CFFI = True
except ImportError:
    HAS_CFFI = False

try:
    import requests as std_requests
except ImportError:
    std_requests = None

if not HAS_CFFI and not std_requests:
    print("[!] pip install curl_cffi")
    sys.exit(1)

# ═══════════════════════════════════════════════════════════
#  CONSTANTS & MODELS
# ═══════════════════════════════════════════════════════════

DIR     = os.path.dirname(os.path.abspath(__file__))
PROFILE = os.path.join(DIR, "claude_profile")

if sys.platform == "win32":
    _CONFIG_DIR = os.path.join(
        os.environ.get("APPDATA", os.path.expanduser("~")), "claude_re"
    )
else:
    _CONFIG_DIR = os.path.expanduser("~/.config/claude_re")
os.makedirs(_CONFIG_DIR, exist_ok=True)
CRED_FILE = os.path.join(_CONFIG_DIR, "claude_session.json")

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
You are CLAUDEX, an expert coding assistant. You are helping a developer work on a local project.

The project files have been loaded and are shown below. When the user asks you to create, \
edit, or modify files:

1. Always respond with the COMPLETE file content in a fenced code block.
2. Always put the target filename on the line immediately before the code block, like this:

`src/main.py`
```python
# complete file content here
```

3. If creating multiple files, use a separate block for each with its filename above it.
4. Never use placeholders like "# rest unchanged" — always write the full file.
5. For shell commands (install, run tests, etc.) wrap them in a shell block:

```shell
pip install flask
```

The client will automatically write your code blocks to the correct files and run \
shell commands (with user confirmation). You do not need to tell the user to copy-paste anything.

Working directory: {work_dir}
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
    for line in CLAUDEX_BANNER.split("\n"):
        print(orange(f"  {line}"))
    print(grey("  " + "─" * 60))
    print(grey("  agentic filesystem access · claude.ai · no API key"))
    print()

def _status_bar(model, work_dir):
    cwd_short = os.path.basename(work_dir) or work_dir
    print("  " + " ".join([
        bold(orange("claudex")), grey("·"), cyan(cwd_short), grey("·"),
        grey(f"model: {model.split('-')[1] if '-' in model else model}"),
    ]))
    print(grey("  " + "─" * 60))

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
        row("/model <name>",   "switch model"),
        row("/models",         "list models"),
        row("/cd <path>",      "change working directory"),
        row("/new",            "fresh conversation"),
        row("/clear-session",  "wipe credentials"),
        row("exit / q",       "quit"),
        div(),
        sec("Context (manual)"),
        row("@path",           "inline file/folder in prompt"),
        row("/file <path>",    "stage file for next prompt"),
        row("/folder <path>",  "stage folder for next prompt"),
        row("/ls [path]",      "list directory"),
        row("/context",        "show staged files"),
        row("/context clear",  "clear staged files"),
        div(),
        sec("Output"),
        row("/save [dir]",     "write code blocks from last response"),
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

    def load(self):
        if not os.path.exists(CRED_FILE): return False
        with open(CRED_FILE) as f: d = json.load(f)
        self.org_id      = d.get("org_id")
        self.conv_id     = d.get("conv_id")
        self.session_key = d.get("session_key")
        self.cookies     = d.get("cookies", {})
        return bool(self.org_id and self.session_key)

    def save(self):
        with open(CRED_FILE, "w") as f:
            json.dump({"org_id": self.org_id, "conv_id": self.conv_id,
                       "session_key": self.session_key, "cookies": self.cookies}, f, indent=2)
        try:
            if sys.platform != "win32":
                os.chmod(CRED_FILE, stat.S_IRUSR | stat.S_IWUSR)
        except: pass
        _ok(f"Credentials saved → {CRED_FILE}")

    def clear(self):
        self.org_id = self.conv_id = self.session_key = None
        self.cookies = {}
        if os.path.exists(CRED_FILE):
            os.remove(CRED_FILE)
            _ok(f"Credentials deleted: {CRED_FILE}")
        else:
            _info("No credential file found.")

    def manual_input(self):
        print()
        print(grey("  ┌─ Manual Credential Input " + "─"*32 + "┐"))
        print(grey("  │") + "  1. Open https://claude.ai — send a message")
        print(grey("  │") + "  2. DevTools (F12) → Network → find 'completion'")
        print(grey("  │") + "  3. URL: /organizations/{org_id}/chat_conversations/{conv_id}/")
        print(grey("  │") + "  4. Copy the Cookie header value")
        print(grey("  └" + "─"*58 + "┘"))
        self.org_id  = input(f"  {orange('❯')} org_id: ").strip()
        self.conv_id = input(f"  {orange('❯')} conv_id (or 'new'): ").strip()
        if self.conv_id.lower() == "new":
            self.conv_id = str(uuid.uuid4())
            _ok(f"Generated conv_id: {self.conv_id}")
        raw = input(f"  {orange('❯')} Cookie header: ").strip()
        self._parse_cookies(raw)
        self.save()

    def _parse_cookies(self, raw):
        self.cookies = {}
        for part in raw.split(";"):
            part = part.strip()
            if "=" in part:
                k, v = part.split("=", 1)
                self.cookies[k.strip()] = v.strip()
        self.session_key = self.cookies.get("sessionKey", "")
        if not self.session_key:
            _warn("No sessionKey found in cookies")

    def auto_fetch(self):
        chrome = _find_chrome()
        if not chrome:
            _err("Chrome not found. Use --manual instead.")
            return False
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            _err("pip install playwright")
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
                if c["name"] == "sessionKey":
                    self.session_key = c["value"]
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
        if self.session_key:
            _ok(f"Session key: {self.session_key[:25]}...")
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

def _build_payload(prompt, model):
    p = copy.deepcopy(PAYLOAD_TEMPLATE)
    p["prompt"] = prompt
    p["model"]  = model
    p["turn_message_uuids"]["human_message_uuid"]    = str(uuid.uuid4())
    p["turn_message_uuids"]["assistant_message_uuid"] = str(uuid.uuid4())
    return p

def _stream(creds, prompt, model, session_state, silent=False):
    """
    Send a prompt and stream the response.
    Returns (full_text, error_string).
    silent=True suppresses all printing (used for tool-result turns).
    """
    # Ensure conversation exists
    if not session_state.get("conv_id"):
        conv_id = str(uuid.uuid4())
        if not _create_conversation(creds, conv_id, model):
            return None, "Failed to create conversation"
        session_state["conv_id"]  = conv_id
        session_state["created"] = True
    conv_id  = session_state["conv_id"]
    payload  = _build_payload(prompt, model)
    endpoint = (f"{URL_BASE}/api/organizations/{creds.org_id}"
                f"/chat_conversations/{conv_id}/completion")
    headers  = _make_headers(creds)

    parts    = []
    buffer   = ""
    raw_body = []
    sc       = [0]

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
                delta = obj.get("delta", {})
                if delta.get("type") == "text_delta":
                    txt = delta.get("text", "")
                    parts.append(txt)
                    if not silent:
                        sys.stdout.write(txt)
                        sys.stdout.flush()
            elif t == "error":
                err = obj.get("error", {})
                if not silent:
                    print(f"\n{red('[!] ' + err.get('message', str(obj)))}")

    resp = None
    try:
        if HAS_CFFI:
            resp = cffi_requests.post(endpoint, json=payload, headers=headers,
                                      impersonate="chrome", content_callback=on_chunk, timeout=180)
        else:
            resp = std_requests.post(endpoint, json=payload, headers=headers, timeout=180)
    except Exception as e:
        return None, f"Request error: {e}"

    # Non-streaming fallback
    if resp and not HAS_CFFI and resp.status_code == 200:
        for line in resp.text.split("\n"):
            line = line.strip()
            if not line or not line.startswith("data: "): continue
            data = line[6:]
            if data.strip() == "[DONE]": break
            try: obj = json.loads(data)
            except: continue
            if obj.get("type") == "content_block_delta":
                txt = obj.get("delta", {}).get("text", "")
                if txt:
                    parts.append(txt)
                    if not silent:
                        sys.stdout.write(txt)
                        sys.stdout.flush()

    if resp: sc[0] = resp.status_code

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
                return None, "Cloudflare blocked — run --auto-fetch again"
            if sc[0] == 401: return None, "Session expired — run --auto-fetch"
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

def _execute_tool(call: dict, work_dir: str, stealth: bool) -> str:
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
        ans = input(f"  {orange('❯')} Confirm delete? {grey('[y/N]')} ").strip().lower()
        if ans != "y":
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
        ans = input(f"  {orange('❯')} Run command? {grey('[y/N]')} ").strip().lower()
        if ans != "y":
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
                for line in output.split("\n")[:50]:   # cap at 50 lines
                    print(grey(f"     {line}"))
            return (f"<tool_result:shell>\n"
                    f"$ {command}\n"
                    f"exit code: {proc.returncode}\n"
                    f"{output[:3000]}\n"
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

def run_agent(creds, user_message, model, session_state, work_dir):
    """
    Agentic loop — client-driven approach:
    1. Read relevant files from disk and inject their contents into the prompt
    2. Stream Claude's response
    3. Parse code blocks + filename hints from the response
    4. Write files automatically, run shell blocks with confirmation
    5. Show a clean summary of what changed
    """
    sys_prompt = SYSTEM_PROMPT.format(work_dir=work_dir)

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
        full_prompt = f"{sys_prompt}\n\n{context_block}\n\nUser request: {user_message}"
    else:
        # Chitchat / simple question — just answer directly, no file loading
        full_prompt = f"{sys_prompt}\n\nUser: {user_message}"

    spinner = Spinner("claudex is thinking")
    spinner.start()
    _response_start()

    response, err = _stream(creds, full_prompt, model, session_state)

    spinner.stop()

    if err:
        _err(err)
        return
    if not response:
        return

    _response_end(len(response))

    # ── Extract and write code blocks ──────────────────────
    written  = _auto_write_blocks(response, work_dir)
    shelled  = _auto_run_shells(response, work_dir)

    if written:
        print()
        _ok(f"{len(written)} file(s) written to disk:")
        for path in written:
            rel = os.path.relpath(path, work_dir)
            _info(f"  {cyan(rel)}")

    if shelled:
        print()
        _ok(f"{len(shelled)} shell command(s) executed")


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


def _auto_write_blocks(response: str, work_dir: str) -> list:
    """
    Parse all non-shell code blocks from Claude's response,
    detect their target filenames, and write them to disk automatically.
    Returns list of written absolute paths.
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

        # If auto-generated name AND block looks like example output, skip it
        if source == "auto":
            stripped = content.strip()
            # Skip blocks that look like terminal output or example runs
            if (stripped.startswith(("$", ">", "PS ", "C:\\", "python ", "Input:"))
                    or "\n" not in stripped          # single-line snippets
                    or len(stripped) < 20):          # too short to be real code
                continue

        # Resolve against work_dir
        dest = os.path.normpath(os.path.join(work_dir, filename))

        action = "overwrite" if os.path.exists(dest) else "create"
        lines  = content.count("\n") + 1
        _tool_line("write_file", f"{action}: {filename}  ({lines} lines, {lang or '?'})  [via: {source}]")

        result = write_file(dest, content, base_dir="/")  # dest is already absolute
        if result["ok"]:
            _ok(f"{'Updated' if not result['created'] else 'Created'}: {dest}")
            written.append(dest)
        else:
            _err(f"Failed to write {filename}: {result['error']}")

    return written


_SHELL_FENCE_RE = re.compile(r'```(?:shell|sh|bash|powershell|cmd|batch)\n(.*?)```', re.DOTALL | re.IGNORECASE)


def _auto_run_shells(response: str, work_dir: str) -> list:
    """
    Find shell code blocks in the response and offer to run each one.
    Returns list of commands that were executed.
    """
    executed = []
    for m in _SHELL_FENCE_RE.finditer(response):
        command = m.group(1).strip()
        if not command:
            continue
        print()
        _tool_line("shell", command)
        _warn(f"Claude suggests running: {white(command)}")
        ans = input(f"  {orange('❯')} Run? {grey('[y/N]')} ").strip().lower()
        if ans != "y":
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
                for line in output.split("\n")[:30]:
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
    os.makedirs(PROFILE, exist_ok=True)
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

def main():
    _print_banner()

    ap = argparse.ArgumentParser(description="CLAUDEX — Agentic CLI for Claude.ai")
    ap.add_argument("--login",         action="store_true")
    ap.add_argument("--auto-fetch",    action="store_true")
    ap.add_argument("--manual",        action="store_true")
    ap.add_argument("--prompt",        type=str)
    ap.add_argument("--model",         type=str, default="sonnet")
    ap.add_argument("--org-id",        type=str)
    ap.add_argument("--conv-id",       type=str)
    ap.add_argument("--cookie",        type=str)
    ap.add_argument("--no-stealth",    action="store_true")
    ap.add_argument("--clear-session", action="store_true")
    ap.add_argument("--file",   type=str, action="append", metavar="PATH")
    ap.add_argument("--folder", type=str, action="append", metavar="PATH")
    args = ap.parse_args()

    if args.clear_session:
        CredentialManager().clear(); return
    if args.login:
        do_login(); return

    creds = CredentialManager()
    if args.auto_fetch:
        if not creds.auto_fetch(): return
    elif args.manual:
        creds.manual_input()
    elif args.org_id and args.cookie:
        creds.org_id  = args.org_id
        creds.conv_id = args.conv_id or str(uuid.uuid4())
        creds._parse_cookies(args.cookie)
        creds.save()
    elif not creds.load():
        _err("No credentials. Use --manual or --auto-fetch")
        return

    if not creds.is_valid():
        _err("Invalid credentials"); return

    model    = resolve_model(args.model)
    stealth  = not args.no_stealth
    work_dir = os.getcwd()
    session  = {"conv_id": None, "created": False}

    def _cleanup():
        if stealth and session.get("conv_id") and session.get("created"):
            _action("◆", "cleaning up session...", grey)
            _delete_conversation(creds, session["conv_id"])
            _ok("session cleaned")
            session["conv_id"] = None; session["created"] = False

    _status_bar(model, work_dir)
    _info(f"creds   {CRED_FILE}")
    _info(f"http    {'curl_cffi' if HAS_CFFI else 'requests'}")
    print(grey("  Type /help for commands, exit to quit"))
    print()

    # ── Single prompt mode ───────────────────────────────
    if args.prompt:
        try:
            run_agent(creds, args.prompt, model, session, work_dir)
        finally:
            _cleanup()
        return

    # ── Interactive REPL ─────────────────────────────────
    staged_files = []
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
                            _status_bar(model, work_dir)
                        else:
                            _info(f"already on {model}")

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
                            _status_bar(model, work_dir)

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
                    _warn("credentials wiped — re-run --auto-fetch to continue")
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
                        staged_files.extend(entries)
                        _action("◆", f"staged {len(ok)} file(s) from {cyan(arg)}")

                elif cmd == "/context":
                    if arg.lower() == "clear":
                        staged_files.clear(); _ok("cleared")
                    else:
                        if not staged_files: _info("nothing staged")
                        else:
                            _action("◆", f"{len(staged_files)} staged file(s):")
                            print(format_file_summary(staged_files))

                elif cmd == "/save":
                    save_dir = arg if arg else work_dir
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
            clean_inp, mention_ctx = parse_at_mentions(inp, base_dir=work_dir)
            staged_ctx = ""
            if staged_files:
                staged_ctx = build_context_block(staged_files)
                _action("◆", f"attaching {len(staged_files)} staged file(s)")
                staged_files.clear()

            extra_ctx = "\n".join(filter(None, [staged_ctx, mention_ctx]))

            # Build the final user message
            user_msg = clean_inp
            if extra_ctx:
                user_msg = f"{extra_ctx}\n\nUser request: {clean_inp}"

            run_agent(creds, user_msg, model, session, work_dir)
            print()

    finally:
        _cleanup()


if __name__ == "__main__":
    main()
