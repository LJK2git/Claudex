#!/usr/bin/env python3
"""
Claude.ai RE Client v5 — REST/SSE + Local File/Folder Context
Features: Real-time streaming, model selection, stealth mode, credit optimizer,
          local file/folder context injection, agentic file editing.
Architecture: Capture creds once → Replay via CLI (no browser during prompts).
v5: @mentions, --file, --folder, --edit, /file, /folder, /save, /edit commands.
"""
import argparse, json, os, re, sys, uuid, time, copy, subprocess, shutil, threading
import datetime, socket, stat

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except:
        pass

# ═══════════════════════════════════════════════════════════
#  LOCAL CONTEXT UTILITIES
# ═══════════════════════════════════════════════════════════

from local_context import (
    parse_at_mentions,
    read_file as lc_read_file,
    read_folder,
    build_context_block,
    extract_code_blocks,
    write_files,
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

# Credential storage: outside repo in user config directory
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

# Verified models (tested against claude.ai endpoint 2026-04-24)
MODEL_ALIASES = {
    # ── Current generation (FREE) ─────────────
    "haiku":       "claude-haiku-4-5",
    "sonnet":      "claude-sonnet-4-6",
    "sonnet-4-5":  "claude-sonnet-4-5",
    # ── Dated snapshots (FREE) ────────────────
    "haiku-snap":  "claude-haiku-4-5-20251001",
    "sonnet-snap": "claude-sonnet-4-5-20250929",
    # ── Premium (PRO/MAX only) ────────────────
    "opus":        "claude-opus-4-7",
    "opus-3":      "claude-3-opus-20240229",
}

# ── File-edit mode system prompt ─────────────────────────
# Injected at the top of every prompt when --edit / /edit is active.
# Instructs Claude to always prefix code blocks with the target filename
# so the client can extract and write them back to disk automatically.
FILE_EDIT_SYSTEM_PROMPT = """\
You are operating in FILE EDIT MODE. The user is working inside a local project directory.

RULES you must follow when returning code:
1. Always prefix every code block with a filename header in this exact format:
       === FILE: path/to/filename.ext ===
   Use the relative path as shown in the context (e.g. === FILE: src/main.py ===).
2. Return the COMPLETE file content in each code block — never truncate or use placeholders
   like "# ... rest of file unchanged". Partial files break the write-back.
3. If you are creating a brand-new file, invent an appropriate relative path and use the
   === FILE: === header so the client can save it.
4. If you only need to explain something without changing files, you may omit code blocks.

"""


def resolve_model(name):
    """Resolve shorthand or full model name."""
    return MODEL_ALIASES.get(name, name)


def _detect_timezone():
    """Detect system IANA timezone. Falls back to UTC with warning."""
    try:
        tz = datetime.datetime.now().astimezone().tzinfo
        if hasattr(tz, "key"):
            return tz.key
        name = tz.tzname(datetime.datetime.now())
        if name and "/" in name:
            return name
    except:
        pass

    try:
        from tzlocal import get_localzone
        tz = str(get_localzone())
        if tz and "/" in tz:
            return tz
    except ImportError:
        pass

    if sys.platform == "win32":
        try:
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation",
            )
            tz_name, _ = winreg.QueryValueEx(key, "TimeZoneKeyName")
            winreg.CloseKey(key)
            _win_to_iana = {
                "India Standard Time":          "Asia/Kolkata",
                "Eastern Standard Time":        "America/New_York",
                "Pacific Standard Time":        "America/Los_Angeles",
                "Central Standard Time":        "America/Chicago",
                "Mountain Standard Time":       "America/Denver",
                "GMT Standard Time":            "Europe/London",
                "Central European Standard Time": "Europe/Berlin",
                "Tokyo Standard Time":          "Asia/Tokyo",
                "China Standard Time":          "Asia/Shanghai",
                "AUS Eastern Standard Time":    "Australia/Sydney",
            }
            if tz_name in _win_to_iana:
                return _win_to_iana[tz_name]
        except:
            pass

    try:
        with open("/etc/timezone") as f:
            tz = f.read().strip()
            if tz and "/" in tz:
                return tz
    except:
        pass

    print("[!] WARNING: Could not detect system timezone. Falling back to UTC.")
    return "Etc/UTC"


SYSTEM_TIMEZONE = _detect_timezone()

PAYLOAD_TEMPLATE = {
    "prompt": "",
    "model": DEFAULT_MODEL,
    "timezone": SYSTEM_TIMEZONE,
    "locale": "en-US",
    "rendering_mode": "messages",
    "turn_message_uuids": {
        "human_message_uuid": "",
        "assistant_message_uuid": "",
    },
    "attachments": [],
    "files": [],
    "sync_sources": [],
}


# ═══════════════════════════════════════════════════════════
#  CREDENTIAL MANAGER
# ═══════════════════════════════════════════════════════════

class CredentialManager:
    """Manages Claude.ai session credentials (org_id, conv_id, cookies)."""

    def __init__(self):
        self.org_id      = None
        self.conv_id     = None
        self.cookies     = {}
        self.session_key = None

    # ── Persistence ──────────────────────────────────────

    def load(self):
        if not os.path.exists(CRED_FILE):
            return False
        with open(CRED_FILE) as f:
            d = json.load(f)
        self.org_id      = d.get("org_id")
        self.conv_id     = d.get("conv_id")
        self.session_key = d.get("session_key")
        self.cookies     = d.get("cookies", {})
        return bool(self.org_id and self.session_key)

    def save(self):
        with open(CRED_FILE, "w") as f:
            json.dump(
                {
                    "org_id":      self.org_id,
                    "conv_id":     self.conv_id,
                    "session_key": self.session_key,
                    "cookies":     self.cookies,
                },
                f,
                indent=2,
            )
        try:
            if sys.platform != "win32":
                os.chmod(CRED_FILE, stat.S_IRUSR | stat.S_IWUSR)  # 600
        except:
            pass
        print(f"[+] Credentials saved → {CRED_FILE}")

    def clear(self):
        self.org_id = self.conv_id = self.session_key = None
        self.cookies = {}
        if os.path.exists(CRED_FILE):
            os.remove(CRED_FILE)
            print(f"[+] Credentials deleted: {CRED_FILE}")
        else:
            print("[+] No credential file found.")

    # ── Manual input ─────────────────────────────────────

    def manual_input(self):
        print("\n" + "=" * 55)
        print("  Manual Credential Input")
        print("=" * 55)
        print("\n  Steps:")
        print("  1. Open https://claude.ai — send a message")
        print("  2. DevTools (F12) → Network → find 'completion' request")
        print("  3. URL has /organizations/{org_id}/chat_conversations/{conv_id}/")
        print("  4. Copy the Cookie header value\n")
        self.org_id  = input("  org_id: ").strip()
        self.conv_id = input("  conv_id (or 'new'): ").strip()
        if self.conv_id.lower() == "new":
            self.conv_id = str(uuid.uuid4())
            print(f"  [+] Generated conv_id: {self.conv_id}")
        raw = input("  Cookie header: ").strip()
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
            print("[!] Warning: no sessionKey found in cookies")

    # ── Auto-fetch via real Chrome + CDP ─────────────────

    def auto_fetch(self):
        chrome = _find_chrome()
        if not chrome:
            print("[!] Chrome not found. Use --manual instead.")
            return False
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            print("[!] pip install playwright")
            return False

        print("\n  ⚠  WARNING: This uses your authenticated browser session.")
        print("     Extracted credentials are sensitive — treat as passwords.")
        print("\n" + "=" * 55)
        print("  AUTO-FETCH: Real Chrome will launch.")
        print("  1. Cloudflare will pass automatically (real browser)")
        print("  2. Log in to Claude.ai if needed")
        print("  3. Open any chat and send a message")
        print("  4. Press ENTER here when done (don't close Chrome yet)")
        print("=" * 55)
        input("\n  Press ENTER to launch Chrome...")

        proc, cdp_port = _launch_real_chrome(chrome, "https://claude.ai")
        if not proc:
            return False

        print("\n[*] Chrome is open. Complete these steps:")
        print("    1. Pass Cloudflare (automatic in real Chrome)")
        print("    2. Log in if needed")
        print("    3. Open a chat and send any message")
        print("    4. Copy the chat URL from address bar")
        input("\n  Press ENTER when done (keep Chrome open)...")

        url_input = input("  Paste the chat URL (or press Enter to skip): ").strip()
        if url_input:
            m = re.search(r"/chat/([a-f0-9\-]+)", url_input)
            if m:
                self.conv_id = m.group(1)
                print(f"[+] conv_id: {self.conv_id}")

        print("[*] Connecting to Chrome via CDP to extract cookies...")
        pw = sync_playwright().start()
        try:
            browser = pw.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp_port}")
            ctx     = browser.contexts[0]

            browser_cookies = ctx.cookies("https://claude.ai")
            self.cookies    = {}
            for c in browser_cookies:
                self.cookies[c["name"]] = c["value"]
                if c["name"] == "sessionKey":
                    self.session_key = c["value"]

            for page in ctx.pages:
                if "claude.ai" not in page.url:
                    continue
                try:
                    orgs = page.evaluate("""
                        async () => {
                            try {
                                const r = await fetch('/api/organizations');
                                return await r.json();
                            } catch(e) { return null; }
                        }
                    """)
                    if orgs and isinstance(orgs, list) and len(orgs) > 0:
                        self.org_id = orgs[0].get("uuid") or orgs[0].get("id")
                        print(f"[+] org_id: {self.org_id}")
                        break
                except:
                    pass

            if not self.conv_id:
                for page in ctx.pages:
                    m = re.search(r"/chat/([a-f0-9\-]+)", page.url)
                    if m:
                        self.conv_id = m.group(1)
                        break

            browser.close()
        except Exception as e:
            print(f"[!] CDP connection failed: {e}")
            pw.stop()
            proc.terminate()
            return False

        pw.stop()
        if not self.conv_id:
            self.conv_id = str(uuid.uuid4())

        print("[*] Closing Chrome...")
        proc.terminate()

        if self.session_key:
            print(f"[+] Session key: {self.session_key[:25]}...")
            self.save()
            return True
        print("[!] No sessionKey cookie found")
        return False

    # ── Helpers ──────────────────────────────────────────

    def cookie_header(self):
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    def is_valid(self):
        return bool(self.org_id and self.session_key)


# ═══════════════════════════════════════════════════════════
#  PAYLOAD BUILDER
# ═══════════════════════════════════════════════════════════

def build_payload(prompt, model=DEFAULT_MODEL):
    p = copy.deepcopy(PAYLOAD_TEMPLATE)
    p["prompt"] = prompt
    p["model"]  = model
    p["turn_message_uuids"]["human_message_uuid"]    = str(uuid.uuid4())
    p["turn_message_uuids"]["assistant_message_uuid"] = str(uuid.uuid4())
    return p


# ═══════════════════════════════════════════════════════════
#  HTTP HELPERS
# ═══════════════════════════════════════════════════════════

def _make_headers(creds):
    return {
        "User-Agent":   UA,
        "Accept":       "text/event-stream",
        "Content-Type": "application/json",
        "Referer":      "https://claude.ai/",
        "Origin":       "https://claude.ai",
        "Cookie":       creds.cookie_header(),
    }


def _delete_conversation(creds, conv_id):
    url     = f"{URL_BASE}/api/organizations/{creds.org_id}/chat_conversations/{conv_id}"
    headers = {"User-Agent": UA, "Content-Type": "application/json",
               "Cookie": creds.cookie_header()}
    try:
        if HAS_CFFI:
            cffi_requests.delete(url, headers=headers, impersonate="chrome", timeout=10)
        elif std_requests:
            std_requests.delete(url, headers=headers, timeout=10)
    except:
        pass


def _create_conversation(creds, conv_id, model):
    url     = f"{URL_BASE}/api/organizations/{creds.org_id}/chat_conversations"
    headers = {"User-Agent": UA, "Content-Type": "application/json",
               "Referer": "https://claude.ai/", "Origin": "https://claude.ai",
               "Cookie": creds.cookie_header()}
    payload = {"name": "", "model": model, "uuid": conv_id}
    try:
        if HAS_CFFI:
            resp = cffi_requests.post(url, json=payload, headers=headers,
                                      impersonate="chrome", timeout=15)
        else:
            resp = std_requests.post(url, json=payload, headers=headers, timeout=15)
        return resp.status_code in (200, 201)
    except:
        return False


# ═══════════════════════════════════════════════════════════
#  STREAMING SSE
# ═══════════════════════════════════════════════════════════

def stream_prompt(creds, prompt, model=DEFAULT_MODEL, stealth=True,
                  session_state=None):
    """Send prompt with real-time streaming. Returns full response text."""

    if session_state is not None:
        if not session_state.get("conv_id"):
            conv_id = str(uuid.uuid4())
            if not _create_conversation(creds, conv_id, model):
                print("\n[!] Failed to create conversation. Session may be expired.")
                return None
            session_state["conv_id"]  = conv_id
            session_state["created"] = True
        conv_id = session_state["conv_id"]
    else:
        conv_id = creds.conv_id

    payload  = build_payload(prompt, model)
    endpoint = (f"{URL_BASE}/api/organizations/{creds.org_id}"
                f"/chat_conversations/{conv_id}/completion")
    headers  = _make_headers(creds)

    parts       = []
    buffer      = ""
    raw_body    = []
    error_body  = ""
    status_code = [0]

    def on_chunk(chunk: bytes):
        nonlocal buffer
        text    = chunk.decode("utf-8", errors="replace")
        raw_body.append(text)
        buffer += text
        while "\n" in buffer:
            line, buffer = buffer.split("\n", 1)
            line = line.strip()
            if not line or not line.startswith("data: "):
                continue
            data = line[6:]
            if data.strip() == "[DONE]":
                return
            try:
                obj = json.loads(data)
            except json.JSONDecodeError:
                continue
            t = obj.get("type", "")
            if t == "content_block_delta":
                delta = obj.get("delta", {})
                if delta.get("type") == "text_delta":
                    txt = delta.get("text", "")
                    parts.append(txt)
                    sys.stdout.write(txt)
                    sys.stdout.flush()
            elif t == "error":
                err = obj.get("error", {})
                print(f"\n[!] {err.get('message', str(obj))}")
            elif t == "message_stop":
                return

    resp = None
    try:
        if HAS_CFFI:
            resp = cffi_requests.post(
                endpoint, json=payload, headers=headers,
                impersonate="chrome", content_callback=on_chunk, timeout=120,
            )
        else:
            resp = std_requests.post(endpoint, json=payload, headers=headers, timeout=120)
    except Exception as e:
        print(f"\n[!] Request error: {e}")

    if resp and not HAS_CFFI:
        if resp.status_code == 200:
            for line in resp.text.split("\n"):
                line = line.strip()
                if not line or not line.startswith("data: "):
                    continue
                data = line[6:]
                if data.strip() == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except:
                    continue
                t = obj.get("type", "")
                if t == "content_block_delta":
                    delta = obj.get("delta", {})
                    if delta.get("type") == "text_delta":
                        txt = delta.get("text", "")
                        parts.append(txt)
                        sys.stdout.write(txt)
                        sys.stdout.flush()

    if resp:
        status_code[0] = resp.status_code

    if not parts:
        full_raw = "".join(raw_body) + buffer
        if full_raw:
            try:
                err_obj = json.loads(full_raw.strip())
                if err_obj.get("type") == "error":
                    msg  = err_obj.get("error", {}).get("message", str(err_obj))
                    code = err_obj.get("error", {}).get("error_code", "")
                    if "model" in code or "model" in msg.lower():
                        print(f"\n[!] Model '{model}' not available: {msg}")
                    else:
                        print(f"\n[!] Error: {msg}")
                    return None
            except json.JSONDecodeError:
                pass
            error_body = full_raw[:500]
        elif resp and resp.status_code != 200:
            try:
                error_body = resp.text[:500]
            except:
                pass

    if error_body and not parts:
        sc = status_code[0]
        if "Just a moment" in error_body or "cloudflare" in error_body.lower():
            print("\n[!] Cloudflare blocked — run --auto-fetch again.")
        elif sc == 401:
            print("\n[!] Session expired. Run --auto-fetch")
        elif sc == 403:
            if "model" in error_body.lower():
                print(f"\n[!] Model '{model}' not available on your account tier.")
                print("    Try: /model sonnet")
            else:
                print(f"\n[!] 403: {error_body[:200]}")
        elif sc == 429:
            return _handle_rate_limit(resp, creds, prompt, model, stealth)
        else:
            print(f"\n[!] HTTP {sc}: {error_body[:200]}")
        return None

    full = "".join(parts)
    print()

    if full:
        with open(os.path.join(DIR, "last_response.txt"), "w", encoding="utf-8") as f:
            f.write(full)
    return full


def _handle_rate_limit(resp, creds, prompt, model, stealth):
    retry = "unknown"
    try:
        retry = resp.headers.get("Retry-After", "")
        if not retry:
            m = re.search(r'"retry_after":\s*(\d+)', resp.text[:500])
            if m:
                retry = m.group(1)
    except:
        pass
    print(f"\n[!] Rate limited. Retry after: {retry}s")
    if model != "claude-haiku-4-5" and model != MODEL_ALIASES.get("haiku"):
        print("[*] Falling back to haiku...")
        return stream_prompt(creds, prompt, "claude-haiku-4-5", stealth)
    wait = min(int(retry) if str(retry).isdigit() else 30, 300)
    print(f"[*] Waiting {wait}s...")
    time.sleep(wait)
    return stream_prompt(creds, prompt, model, stealth)


# ═══════════════════════════════════════════════════════════
#  REAL CHROME HELPERS
# ═══════════════════════════════════════════════════════════

def _find_chrome():
    candidates = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LocalAppData%\Google\Chrome\Application\chrome.exe"),
        shutil.which("chrome"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            print(f"[+] Found Chrome: {c}")
            return c
    return None


def _get_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _launch_real_chrome(chrome_path, url="https://claude.ai"):
    os.makedirs(PROFILE, exist_ok=True)
    cdp_port = _get_free_port()
    cmd = [
        chrome_path,
        f"--remote-debugging-port={cdp_port}",
        "--remote-debugging-address=127.0.0.1",
        f"--user-data-dir={PROFILE}",
        "--no-first-run",
        "--no-default-browser-check",
        url,
    ]
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"[+] Real Chrome launched (PID {proc.pid}, CDP 127.0.0.1:{cdp_port})")
        time.sleep(3)
        return proc, cdp_port
    except Exception as e:
        print(f"[!] Failed to launch Chrome: {e}")
        return None, 0


# ═══════════════════════════════════════════════════════════
#  LOGIN
# ═══════════════════════════════════════════════════════════

def do_login():
    chrome = _find_chrome()
    if not chrome:
        print("[!] Chrome not found. Install Google Chrome or use --manual.")
        return
    print("=" * 55)
    print("  Real Chrome will open → log in to Claude.ai")
    print("  CF will pass automatically (real browser)")
    print("  Close Chrome when done.")
    print("=" * 55)
    input("  Press ENTER...")
    proc, _ = _launch_real_chrome(chrome)
    if not proc:
        return
    print("[*] Waiting for Chrome to close...")
    proc.wait()
    print("[+] Profile saved to claude_profile/\n")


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
    """Return True if the terminal supports ANSI escape codes."""
    if not sys.stdout.isatty():
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    if sys.platform == "win32":
        # Windows Terminal, VS Code terminal, ConEmu all set one of these
        return (
            "WT_SESSION"    in os.environ
            or "TERM_PROGRAM" in os.environ
            or "ANSICON"      in os.environ
            or os.environ.get("TERM", "").startswith("xterm")
        )
    return True


_COLOR = _supports_color()

# Palette — matching Claude Code's brick-orange on dark background
def _c(code, text):
    return f"\033[{code}m{text}\033[0m" if _COLOR else text

def orange(t):  return _c("38;5;208",   t)   # brick orange  — headings, banner
def grey(t):    return _c("38;5;245",   t)   # mid-grey      — metadata, hints
def dim(t):     return _c("2",          t)   # dim white     — secondary info
def green(t):   return _c("38;5;114",   t)   # soft green    — success / written
def red(t):     return _c("38;5;203",   t)   # soft red      — errors
def bold(t):    return _c("1",          t)   # bold          — labels
def cyan(t):    return _c("38;5;117",   t)   # cyan          — file paths
def yellow(t):  return _c("38;5;221",   t)   # amber         — warnings


def _print_banner():
    for line in CLAUDEX_BANNER.split("\n"):
        print(orange(f"  {line}"))
    print(grey("  ─" * 36))
    print(grey("  agentic file editing · local context · claude.ai"))
    print()


def _status_bar(model, work_dir, edit_mode, stealth, staged_count):
    """Print a one-line status bar similar to Claude Code's top info line."""
    cwd_short = os.path.basename(work_dir) or work_dir
    parts = [
        bold(orange("claudex")),
        grey("·"),
        cyan(cwd_short),
        grey("·"),
        grey(f"model: {model.split('-')[1] if '-' in model else model}"),
    ]
    if edit_mode:
        parts += [grey("·"), yellow("edit")]
    if not stealth:
        parts += [grey("·"), dim("visible")]
    if staged_count:
        parts += [grey("·"), cyan(f"{staged_count} staged")]
    print("  " + " ".join(parts))
    print(grey("  " + "─" * 56))


def _action(symbol, text, color_fn=None):
    """Print a single action/info line with a leading symbol."""
    sym = orange(symbol)
    msg = color_fn(text) if color_fn else text
    print(f"  {sym} {msg}")


def _info(text):
    print(grey(f"  {text}"))


def _ok(text):
    print(green(f"  ✓ {text}"))


def _err(text):
    print(red(f"  ✗ {text}"))


def _warn(text):
    print(yellow(f"  ⚠ {text}"))


# ── Spinner ───────────────────────────────────────────────

class Spinner:
    """A lightweight terminal spinner shown while waiting for Claude."""
    FRAMES = ["⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏"]

    def __init__(self, label="thinking"):
        self.label   = label
        self._stop   = threading.Event()
        self._thread = None

    def _spin(self):
        i = 0
        while not self._stop.is_set():
            frame = orange(self.FRAMES[i % len(self.FRAMES)])
            sys.stdout.write(f"\r  {frame} {grey(self.label)}  ")
            sys.stdout.flush()
            time.sleep(0.08)
            i += 1
        sys.stdout.write("\r" + " " * 40 + "\r")
        sys.stdout.flush()

    def start(self):
        if _COLOR and sys.stdout.isatty():
            self._thread = threading.Thread(target=self._spin, daemon=True)
            self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join()


def _print_response_header():
    print(grey("  ╭─ claudex ") + grey("─" * 45))


def _print_response_footer(char_count):
    print(grey("  ╰" + "─" * 55))
    print(grey(f"  {char_count} chars"))


def _print_help():
    W = 56
    def row(left, right=""):
        pad = W - len(left) - len(right) - 4
        return f"  {grey('│')} {cyan(left)}{' ' * max(pad,1)}{grey(right)} {grey('│')}"
    def section(title):
        return f"  {grey('├─')} {bold(orange(title))} {grey('─' * (W - len(title) - 5) + '┤')}"
    def div():
        return grey("  ├" + "─" * (W) + "┤")

    lines = [
        grey("  ┌" + "─" * W + "┐"),
        f"  {grey('│')}{bold(orange(' ' * 20 + 'CLAUDEX COMMANDS' + ' ' * 20))}{grey('│')}",
        div(),
        section("Session"),
        row("/model <name>",    "switch model"),
        row("/models",          "list all models"),
        row("/stealth on|off",  "toggle conversation cleanup"),
        row("/new",             "fresh conversation"),
        row("/cleanup",         "delete session conversation now"),
        row("/clear-session",   "wipe stored credentials"),
        row("exit / q",        "quit"),
        div(),
        section("Files"),
        row("@path",            "inline file or folder in prompt"),
        row("/file <path>",     "stage file for next prompt"),
        row("/folder <path>",   "stage folder for next prompt"),
        row("/context",         "show staged files"),
        row("/context clear",   "clear staged files"),
        div(),
        section("Edit Mode"),
        row("/edit on|off",     "toggle agentic file editing"),
        row("/save [dir]",      "write code blocks to disk"),
        grey("  └" + "─" * W + "┘"),
    ]
    print()
    for l in lines:
        print(l)
    print()


def _print_models(current):
    print()
    print(f"  {bold(orange('Available models'))}")
    print(grey("  " + "─" * 54))
    for alias, full in MODEL_ALIASES.items():
        active = orange(" ◀ active") if full == current else ""
        tier   = dim("[PRO]") if "opus" in alias else grey("[free]")
        print(f"  {cyan(f'{alias:<14}')}{grey(full):<48}{tier}{active}")
    print()


# ═══════════════════════════════════════════════════════════
#  MAIN
# ═══════════════════════════════════════════════════════════

def main():
    _print_banner()

    ap = argparse.ArgumentParser(description="Claude.ai RE Client v5")
    ap.add_argument("--login",         action="store_true", help="Browser login (save profile)")
    ap.add_argument("--auto-fetch",    action="store_true", help="Auto-extract creds via Chrome+CDP")
    ap.add_argument("--manual",        action="store_true", help="Manual credential input")
    ap.add_argument("--prompt",        type=str,            help="Single prompt to send")
    ap.add_argument("--model",         type=str, default="sonnet",
                    help="Model alias or full name (default: sonnet)")
    ap.add_argument("--org-id",        type=str, help="Organization ID")
    ap.add_argument("--conv-id",       type=str, help="Conversation ID")
    ap.add_argument("--cookie",        type=str, help="Full Cookie header string")
    ap.add_argument("--jailbreak",     type=str, help="Read prompt from file")
    ap.add_argument("--batch",         type=str, help="Send multiple prompts from file")
    ap.add_argument("--no-stealth",    action="store_true", help="Disable stealth mode")
    ap.add_argument("--clear-session", action="store_true", help="Delete stored credentials")
    # ── New file/folder args ──────────────────────────────
    ap.add_argument("--file",   type=str, action="append", metavar="PATH",
                    help="Attach a file to the prompt (repeatable)")
    ap.add_argument("--folder", type=str, action="append", metavar="PATH",
                    help="Attach a folder to the prompt (repeatable)")
    ap.add_argument("--edit",   action="store_true",
                    help="Enable file-edit mode (Claude returns === FILE: === headers)")
    args = ap.parse_args()

    # ── Clear session ────────────────────────────────────
    if args.clear_session:
        CredentialManager().clear()
        return

    if args.login:
        do_login()
        return

    # ── Credential resolution ────────────────────────────
    creds = CredentialManager()
    if args.auto_fetch:
        if not creds.auto_fetch():
            print("[!] Auto-fetch failed")
            return
    elif args.manual:
        creds.manual_input()
    elif args.org_id and args.cookie:
        creds.org_id  = args.org_id
        creds.conv_id = args.conv_id or str(uuid.uuid4())
        creds._parse_cookies(args.cookie)
        creds.save()
    elif not creds.load():
        print("[!] No credentials. Use --manual, --auto-fetch, or --login")
        return

    if not creds.is_valid():
        print("[!] Invalid credentials")
        return

    # ── Working directory: where the client was invoked from ──
    work_dir  = os.getcwd()

    # ── State ────────────────────────────────────────────
    model     = resolve_model(args.model)
    stealth   = not args.no_stealth
    edit_mode = args.edit          # whether FILE_EDIT_SYSTEM_PROMPT is prepended
    session   = {"conv_id": None, "created": False}

    def _cleanup_session():
        if stealth and session.get("conv_id") and session.get("created"):
            _action("◆", "cleaning up session conversation...", grey)
            _delete_conversation(creds, session["conv_id"])
            _ok("session cleaned (invisible in browser)")
            session["conv_id"]  = None
            session["created"] = False

    lib  = "curl_cffi" if HAS_CFFI else "requests"
    _status_bar(model, work_dir, edit_mode, stealth, 0)
    _info(f"creds   {CRED_FILE}")
    _info(f"http    {lib}")
    if edit_mode:
        _action("✦", "edit mode ON — Claude will tag files with === FILE: === headers", yellow)
    print(grey("  Type /help for commands, exit to quit"))
    print()

    def _assemble_prompt(user_text, extra_context=""):
        """Prepend system prompt and/or context block to user text."""
        parts = []
        if edit_mode:
            parts.append(FILE_EDIT_SYSTEM_PROMPT)
        if extra_context:
            parts.append(extra_context)
        parts.append(user_text)
        return "\n".join(parts)

    # ── Build context from --file / --folder CLI args ────
    def _build_cli_context():
        files = []
        for p in (args.file or []):
            entry = lc_read_file(p, base_dir=work_dir)
            files.append(entry)
            if entry.get("error"):
                print(f"[!] --file: {entry['error']}")
        for p in (args.folder or []):
            entries = read_folder(p, base_dir=work_dir)
            files.extend(entries)
        if files:
            print("[+] Loaded context:")
            print(format_file_summary(files))
        return build_context_block(files) if files else ""

    # ── Jailbreak mode ──────────────────────────────────
    if args.jailbreak:
        if not os.path.exists(args.jailbreak):
            print(f"[!] File not found: {args.jailbreak}")
            return
        with open(args.jailbreak, "r", encoding="utf-8") as f:
            raw_prompt = f.read().strip()
        ctx    = _build_cli_context()
        prompt = _assemble_prompt(raw_prompt, ctx)
        stream_prompt(creds, prompt, model, stealth, session)
        _cleanup_session()
        return

    # ── Batch mode ──────────────────────────────────────
    if args.batch:
        if not os.path.exists(args.batch):
            print(f"[!] File not found: {args.batch}")
            return
        with open(args.batch, "r", encoding="utf-8") as f:
            prompts = [l.strip() for l in f if l.strip()]
        ctx     = _build_cli_context()
        results = []
        for i, p in enumerate(prompts):
            print(f"  [{i+1}/{len(prompts)}] {p[:60]}")
            full_prompt = _assemble_prompt(p, ctx if i == 0 else "")
            r = stream_prompt(creds, full_prompt, model, stealth, session)
            results.append({"prompt": p, "response": r or ""})
            if i < len(prompts) - 1:
                time.sleep(2)
        out = os.path.join(DIR, "batch_results.json")
        with open(out, "w", encoding="utf-8") as f:
            json.dump(results, f, indent=2, ensure_ascii=False)
        print(f"[+] Saved -> {out}")
        _cleanup_session()
        return

    # ── Single prompt ───────────────────────────────────
    if args.prompt:
        ctx    = _build_cli_context()
        # Also handle @mentions in the CLI prompt
        clean, mention_ctx = parse_at_mentions(args.prompt, base_dir=work_dir)
        combined_ctx = "\n".join(filter(None, [ctx, mention_ctx]))
        prompt = _assemble_prompt(clean, combined_ctx)
        stream_prompt(creds, prompt, model, stealth, session)
        _cleanup_session()
        return

    # ── Interactive REPL ─────────────────────────────────
    # staged_files: list of read_file dicts queued with /file or /folder
    staged_files = []

    last_response_path = os.path.join(DIR, "last_response.txt")

    try:
        while True:
            # Dynamic prompt: shows cwd shortname + staged count
            cwd_short    = os.path.basename(work_dir) or work_dir
            staged_count = len(staged_files)
            ctx_badge    = grey(f" [{staged_count} staged]") if staged_count else ""
            prompt_str   = f"  {orange(cwd_short)}{ctx_badge} {orange('❯')} "

            try:
                inp = input(prompt_str).strip()
            except (EOFError, KeyboardInterrupt):
                break
            if not inp:
                continue
            if inp.lower() in ("exit", "quit", "q"):
                break

            # ── REPL commands ────────────────────────────
            if inp.startswith("/"):
                parts_cmd = inp.split(None, 1)
                cmd       = parts_cmd[0].lower()
                arg       = parts_cmd[1].strip() if len(parts_cmd) > 1 else ""

                if cmd == "/help":
                    _print_help()

                elif cmd == "/models":
                    _print_models(model)

                elif cmd == "/model":
                    if not arg:
                        _info(f"current: {model}")
                        _info("usage:   /model haiku | sonnet | opus | sonnet-4-5")
                    else:
                        new = resolve_model(arg)
                        if new != model:
                            _cleanup_session()
                            session["conv_id"]  = None
                            session["created"] = False
                            model = new
                            _ok(f"model → {model}  (new session)")
                            _status_bar(model, work_dir, edit_mode, stealth, len(staged_files))
                        else:
                            _info(f"already on {model}")

                elif cmd == "/stealth":
                    if arg.lower() in ("on", "1", "true"):
                        stealth = True
                        _ok("stealth ON — conversation deleted on exit")
                    elif arg.lower() in ("off", "0", "false"):
                        stealth = False
                        _warn("stealth OFF — conversations kept in browser")
                    else:
                        _info(f"stealth: {'ON' if stealth else 'OFF'}")
                        _info("usage:   /stealth on|off")

                elif cmd == "/new":
                    _cleanup_session()
                    session["conv_id"]  = None
                    session["created"] = False
                    _ok("fresh conversation started")

                elif cmd == "/cleanup":
                    _cleanup_session()

                elif cmd == "/clear-session":
                    creds.clear()
                    _warn("credentials wiped — re-run --auto-fetch to continue")
                    break

                elif cmd == "/file":
                    if not arg:
                        _info("usage: /file <path>")
                    else:
                        entry = lc_read_file(arg, base_dir=work_dir)
                        if entry.get("error"):
                            _err(entry["error"])
                        else:
                            staged_files.append(entry)
                            size_kb = f"{entry['size']/1024:.1f} KB"
                            _action("◆", f"staged  {cyan(entry['relpath'])}  {grey(size_kb)}")

                elif cmd == "/folder":
                    if not arg:
                        _info("usage: /folder <path>")
                    else:
                        entries = read_folder(arg, base_dir=work_dir)
                        ok = [e for e in entries if not e.get("error")]
                        staged_files.extend(entries)
                        _action("◆", f"staged {len(ok)} file(s) from {cyan(arg)}")
                        for e in entries:
                            if e.get("error") and e["error"] != "truncated":
                                _err(f"  {e['relpath']}: {e['error']}")
                            elif not e.get("error"):
                                _info(f"  {e['relpath']}  ({e['size']/1024:.1f} KB)")

                elif cmd == "/context":
                    if arg.lower() == "clear":
                        staged_files.clear()
                        _ok("staged context cleared")
                    else:
                        if not staged_files:
                            _info("no staged files — use /file or /folder")
                        else:
                            _action("◆", f"{len(staged_files)} staged file(s):")
                            for e in staged_files:
                                if not e.get("error"):
                                    _info(f"  {cyan(e['relpath'])}  ({e['size']/1024:.1f} KB)")

                elif cmd == "/edit":
                    if arg.lower() in ("on", "1", "true"):
                        edit_mode = True
                        _ok("edit mode ON")
                        _info("Claude will tag each code block with === FILE: path ===")
                        _info("After each response you'll be asked to write to disk")
                        _status_bar(model, work_dir, edit_mode, stealth, len(staged_files))
                    elif arg.lower() in ("off", "0", "false"):
                        edit_mode = False
                        _ok("edit mode OFF")
                        _status_bar(model, work_dir, edit_mode, stealth, len(staged_files))
                    else:
                        _info(f"edit mode: {'ON' if edit_mode else 'OFF'}")
                        _info("usage: /edit on|off")

                elif cmd == "/save":
                    save_dir = arg if arg else work_dir
                    if not os.path.exists(last_response_path):
                        _err("no last response — send a prompt first")
                    else:
                        with open(last_response_path, "r", encoding="utf-8") as f:
                            last_resp = f.read()
                        blocks = extract_code_blocks(last_resp)
                        if not blocks:
                            _warn("no code blocks found in last response")
                        else:
                            _action("◆", f"{len(blocks)} code block(s) → {cyan(save_dir)}")
                            written = write_files(blocks, base_dir=save_dir, confirm=True)
                            if written:
                                _ok(f"{len(written)} file(s) written")

                else:
                    _err(f"unknown command: {cmd}  — try /help")

                continue

            # ── Send prompt ──────────────────────────────
            print()

            # 1. Parse @mentions
            clean_inp, mention_ctx = parse_at_mentions(inp, base_dir=work_dir)

            # 2. Consume staged files
            staged_ctx = ""
            if staged_files:
                staged_ctx = build_context_block(staged_files)
                _action("◆", f"attaching {len(staged_files)} staged file(s)")
                staged_files.clear()

            # 3. Assemble final prompt
            combined_ctx = "\n".join(filter(None, [staged_ctx, mention_ctx]))
            final_prompt = _assemble_prompt(clean_inp, combined_ctx)

            # 4. Spinner + stream
            spinner = Spinner("claudex is thinking")
            spinner.start()
            _print_response_header()
            response = stream_prompt(creds, final_prompt, model, stealth, session)
            spinner.stop()
            if response:
                _print_response_footer(len(response))

            # 5. Edit mode write-back
            if edit_mode and response:
                blocks = extract_code_blocks(response)
                if blocks:
                    print()
                    _action("◆", f"{len(blocks)} code block(s) detected", yellow)
                    ans = input(f"  {orange('❯')} write to disk? {grey('[y/N]')} ").strip().lower()
                    if ans == "y":
                        written = write_files(blocks, base_dir=work_dir, confirm=True)
                        if written:
                            _ok(f"{len(written)} file(s) written")
            print()

    finally:
        _cleanup_session()


if __name__ == "__main__":
    main()
