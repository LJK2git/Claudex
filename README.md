# CLAUDEX

```
  ██████╗██╗      █████╗ ██╗   ██╗██████╗ ███████╗██╗  ██╗
 ██╔════╝██║     ██╔══██╗██║   ██║██╔══██╗██╔════╝╚██╗██╔╝
 ██║     ██║     ███████║██║   ██║██║  ██║█████╗   ╚███╔╝ 
 ██║     ██║     ██╔══██║██║   ██║██║  ██║██╔══╝   ██╔██╗ 
 ╚██████╗███████╗██║  ██║╚██████╔╝██████╔╝███████╗██╔╝ ██╗
  ╚═════╝╚══════╝╚═╝  ╚═╝ ╚═════╝ ╚═════╝ ╚══════╝╚═╝  ╚═╝
```

**Agentic file editing · Local context injection · claude.ai — no API key required**

A reverse-engineered CLI client for Claude.ai that brings your local project files directly into the conversation. Navigate to any folder on your PC, load files or entire directories as context, and let Claude read, reason about, and edit your code — writing changes back to disk automatically.

> ⚠️ **Disclaimer:** This project is strictly for educational and security research purposes. It demonstrates reverse engineering techniques applied to a public-facing AI service. No API key required — uses browser session replay. Use responsibly.

---

## 🔐 Important Clarification

This tool operates entirely within the user's authenticated browser session.  
It does **NOT** bypass:

- ❌ Billing or payment systems  
- ❌ Rate limits or usage caps  
- ❌ Account restrictions or content policies  

All requests are processed by Claude.ai's official backend and are fully tied to the user's account. Works with free-tier accounts, but standard limits and usage restrictions still apply.

---

## 📋 Overview

CLAUDEX captures Claude.ai browser session credentials (cookies, org ID) and replays them via direct HTTP calls to the internal REST API. It streams responses in real-time using Server-Sent Events (SSE) — exactly like the browser does, but from your terminal.

On top of that, it adds a full **local file context layer**: load files and folders into Claude's context window, use `@path` mentions inline in prompts, and in edit mode Claude tags its code responses with the target filename so the client can write them straight back to disk.

```
┌──────────────┐     ┌───────────────┐     ┌──────────────┐
│  Your Files  │────▶│    CLAUDEX    │────▶│  claude.ai   │
│  (any dir)   │     │  TLS Spoof    │     │  REST + SSE  │
│              │◀────│  File Writer  │◀────│              │
└──────────────┘     └───────────────┘     └──────────────┘
```

### How It Works

1. **Credential Capture** — Launches real Chrome via CDP, user logs in, tool extracts `sessionKey`, `org_id`, and all cookies automatically
2. **TLS Fingerprinting** — Uses `curl_cffi` with Chrome impersonation to bypass Cloudflare's TLS fingerprint checks
3. **Session Replay** — Sends prompts to `/api/organizations/{org_id}/chat_conversations/{conv_id}/completion` with captured cookies
4. **SSE Streaming** — Parses `content_block_delta` events in real-time for word-by-word terminal output
5. **File Context** — Reads local files/folders and injects their contents into prompts as structured context blocks
6. **Edit Mode** — Instructs Claude to prefix code blocks with `=== FILE: path ===` headers; client extracts and writes them back to disk

---

## ✨ Key Features

| Feature | Description |
|---|---|
| **CLAUDEX Banner** | Big ASCII logo on startup with orange terminal colors |
| **Live Streaming** | Word-by-word response streaming via SSE `content_callback` |
| **Local File Context** | Read single files or entire folder trees into Claude's context |
| **@mention Syntax** | Type `@src/main.py` in any prompt to inject that file inline |
| **Agentic Edit Mode** | Claude reads and edits your files; changes written back to disk |
| **Write Confirmation** | Per-file `y/N/rename` prompt before anything touches disk |
| **Model Selection** | Switch between Haiku, Sonnet, Opus mid-conversation with `/model` |
| **Session Memory** | Multi-turn conversations within a single session |
| **Staged Context** | Queue files with `/file` or `/folder` for the next prompt |
| **Session Cleanup** | Removes test conversations from Claude.ai history on exit |
| **Dynamic Timezone** | Auto-detects system timezone (IANA) — no hardcoded fingerprints |
| **Secure CDP** | DevTools bound to `127.0.0.1` with random ephemeral port |
| **Safe Credential Storage** | Session stored outside repo with restricted permissions |
| **Rate Limit Handler** | Auto-fallback to Haiku when rate-limited, with retry logic |
| **Batch Mode** | Process multiple prompts from a file |
| **TLS Bypass** | `curl_cffi` Chrome impersonation defeats Cloudflare |

---

## 🛠️ Installation

### Prerequisites

- Python 3.9+
- Google Chrome (for one-time credential extraction)
- A Claude.ai account (free tier works)

### Setup

```bash
# Clone the repository
git clone https://github.com/your-username/claudex.git
cd claudex

# Install dependencies
pip install -r requirements.txt
```

> **Note:** This tool uses your real installed Chrome for credential extraction — not Playwright's managed browser.

### Dependencies

| Package | Purpose |
|---|---|
| `curl_cffi` | HTTP client with Chrome TLS fingerprint impersonation |
| `playwright` | CDP connection to real Chrome for credential extraction |

---

## 🚀 Usage

### Launch Modes

The original command remains available:

```powershell
claudex
```

Explicit modes are also available on Windows:

```powershell
claudex-cli       # terminal coding assistant
claudex-gateway   # local Anthropic-compatible gateway
```

When the official `claude` executable is installed, `claudex` and
`claudex-cli` start the local gateway, set `ANTHROPIC_BASE_URL`, and launch
Claude Code as the frontend. Without it, they preserve the native Claudex CLI
fallback. Project instructions can be placed in `CLAUDEX.md`.

### Settings

Settings live at `~/.config/claudex/settings.json` (`%APPDATA%\claudex\settings.json` on Windows).
Cookie/account data lives at `~/.local/share/claudex/accounts.json`
(`%LOCALAPPDATA%\claudex\accounts.json` on Windows) — never inside the repo.

| Setting | Default | Description |
|---|---|---|
| `auto_fetch_browser` | `false` | launch Chrome + CDP to grab cookies when no session is saved |
| `default_account` | `null` | account used when `--account` is not passed |
| `default_model` | `"sonnet"` | model used when `--model` is not passed |
| `stealth` | `true` | delete the test conversation from history on exit |
| `auto_mode` | `false` | **manual** by default: ask before writes/commands; `true` = auto |
| `reasoning` | `true` | enable extended thinking (`thinking_mode: auto`) |
| `reasoning_effort` | `"high"` | thinking effort: `low`, `medium`, `high`, `max` |

```bash
python claude_ai_client.py --settings                       # show settings + paths
python claude_ai_client.py --set auto_fetch_browser=false   # change a setting
```

Inside the CLI: `/settings [key value]`, `/accounts`, `/account NAME`, `/import-cookies FILE`.
Toggle session modes with `/auto on|off`, `/thinking on|off`, `/effort low|medium|high|max`.
The status bar shows `manual`/`auto` and `thinking off` or `thinking <effort>`.
Paths in `/cd`, `/ls`, `/file`, `/folder`, `/image`, `/save` and `@mentions` accept `~/...` (e.g. `~/code/blindlift`).

### Step 1 — Add Cookies / Credentials (one-time)

**Option A — Import a cookie file (recommended)**

Accepts `Name "sessionKey=...; lastActiveOrg=...; ..."` records, one per line
or comma-separated:

```bash
python claude_ai_client.py --import-cookies cookies.txt
python claude_ai_client.py --accounts          # list names, org, default
python claude_ai_client.py --account Work      # use Work (and remember it)
python claude_ai_client.py --delete-account Work
```

**Option B — Auto-Fetch from Chrome (opt-in)**

`auto_fetch_browser` is **off by default** — claudex will not launch Chrome on its own.
Enable it in settings or run it once explicitly:

```bash
python claude_ai_client.py --auto-fetch
# or: python claude_ai_client.py --set auto_fetch_browser=true
```

Launches your real Chrome, you log in, then credentials are extracted via CDP.

**Option C — Manual Input**

For users who want to paste credentials directly from DevTools:

```bash
python claude_ai_client.py --manual
```

Steps:
1. Open [https://claude.ai](https://claude.ai) and send any message
2. Open DevTools (F12) → Network tab → find a `completion` request
3. The URL contains `/organizations/{org_id}/chat_conversations/{conv_id}/`
4. Copy the full `Cookie:` header value
5. Paste when prompted

---

### Step 2 — Navigate to Your Project

```bash
cd C:\my-project        # Windows
cd ~/my-project         # Mac / Linux
```

Running CLAUDEX from inside your project folder is important — it uses that directory as the base for all file reads and writes.

---

### Step 3 — Run

```bash
# Basic interactive chat
python claude_ai_client.py

# Start with edit mode on (Claude can read and write your files)
python claude_ai_client.py --edit

# Load entire project as context automatically
python claude_ai_client.py --edit --folder .

# Attach specific files
python claude_ai_client.py --file src/main.py --file utils/helpers.py

# Single prompt with file context
python claude_ai_client.py --prompt "explain this codebase" --folder .

# Choose a model
python claude_ai_client.py --model opus

# Disable session cleanup (keep conversations in browser history)
python claude_ai_client.py --no-stealth
```

---

### Interactive Session Example

```
  ██████╗██╗      █████╗ ██╗   ██╗██████╗ ███████╗██╗  ██╗
 ██╔════╝██║     ██╔══██╗██║   ██║██╔══██╗██╔════╝╚██╗██╔╝
 ...
  ─────────────────────────────────────────────────────────
  agentic file editing · local context · claude.ai

  claudex · my-project · model: sonnet · edit
  ────────────────────────────────────────────────────────

  my-project ❯ /folder .
  ◆ staged 12 file(s) from .
    src/main.py        (4.2 KB)
    src/utils.py       (1.8 KB)
    README.md          (0.9 KB)
    ...

  my-project [12 staged] ❯ fix the bug in @src/main.py where parse_args crashes on empty input

  ◆ attaching 12 staged file(s)
  ╭─ claudex ───────────────────────────────────────────────
  The issue is on line 42 — `args.input` is accessed before
  checking if it's None. Here's the fix:

  === FILE: src/main.py ===
  ```python
  def parse_args():
      ...fixed code...
  ```
  ╰─────────────────────────────────────────────────────────
  1,243 chars

  ◆ 1 code block(s) detected
  ❯ write to disk? [y/N] y
    [1] overwrite: C:\my-project\src\main.py  (52 lines, python)  [detected via: header]
        Write? [y/N/rename] y
        ✓ Written: C:\my-project\src\main.py
  ✓ 1 file(s) written

  my-project ❯ exit
  ◆ cleaning up session conversation...
  ✓ session cleaned (invisible in browser)
```

---

## ⌨️ Commands

Type `/help` at any time to see all commands.

### Session

| Command | Description |
|---|---|
| `/model <name>` | Switch model (e.g. `/model haiku`, `/model opus`) |
| `/models` | List all available models with current selection |
| `/thinking [on\|off\|low\|medium\|high\|max]` | Show/change thinking mode and effort |
| `/effort <low\|medium\|high\|max>` | Set thinking effort for this session |
| `/auto [on\|off]` | Manual (confirm writes/commands) or auto mode |
| `/stealth on\|off` | Toggle session cleanup on exit |
| `/new` | Start a fresh conversation (clears context) |
| `/cleanup` | Delete current session conversation immediately |
| `/clear-session` | Wipe stored credentials from disk and memory |
| `exit / quit / q` | Quit (auto-cleans if stealth is on) |

### Files

| Command | Description |
|---|---|
| `@path` | Inline a file or folder directly in your prompt |
| `/file <path>` | Stage a file to be sent with your next prompt |
| `/folder <path>` | Stage a folder to be sent with your next prompt |
| `/context` | Show what's currently staged |
| `/context clear` | Clear all staged files |

### Edit Mode

| Command | Description |
|---|---|
| `/edit on\|off` | Toggle agentic file editing |
| `/save [dir]` | Extract code blocks from last response and write to disk |

---

## 🤖 Model Shortcuts

| Shortcut | Full Model Name | Tier |
|---|---|---|
| `haiku` | claude-haiku-4-5 | FREE |
| `sonnet` | claude-sonnet-4-6 | FREE (default) |
| `sonnet-4-5` | claude-sonnet-4-5 | FREE |
| `haiku-snap` | claude-haiku-4-5-20251001 | FREE |
| `sonnet-snap` | claude-sonnet-4-5-20250929 | FREE |
| `opus` | claude-opus-4-7 | PRO |
| `opus-3` | claude-3-opus-20240229 | PRO |

> PRO models require a Claude Pro/Max subscription on your account.

---

## 📁 File & Folder Context

CLAUDEX can read any text-based file on your PC and inject its contents into Claude's context window.

### @mention syntax

Type `@path` anywhere in your prompt — CLAUDEX resolves it automatically:

```
my-project ❯ explain @src/parser.py and how it relates to @src/main.py
my-project ❯ review the whole @./src folder for security issues
my-project ❯ what does @config/settings.yaml do?
```

### Staging with /file and /folder

Stage files in advance so they're included with your next prompt:

```
my-project ❯ /file src/main.py
◆ staged  src/main.py  (4.2 KB)

my-project ❯ /folder tests/
◆ staged 8 file(s) from tests/

my-project [9 staged] ❯ why are these tests failing?
```

### Supported file types

CLAUDEX reads any plain-text file: `.py`, `.js`, `.ts`, `.go`, `.rs`, `.java`, `.cs`, `.html`, `.css`, `.json`, `.yaml`, `.toml`, `.md`, `.sql`, `.sh`, `.ps1`, and more.

Automatically skipped: `node_modules/`, `__pycache__/`, `.git/`, `venv/`, `dist/`, `build/`, files over 200 KB, and binary files.

---

## ✏️ Edit Mode

Enable edit mode to let Claude write changes back to your files.

```bash
python claude_ai_client.py --edit
```

Or toggle during a session:

```
my-project ❯ /edit on
```

### How it works

When edit mode is on, a system instruction is prepended to every prompt telling Claude to:
- Always prefix code blocks with `=== FILE: path/to/file.ext ===`
- Return **complete** file contents — never partial snippets
- Use the relative path shown in the context

After every response that contains code blocks, CLAUDEX asks:

```
◆ 2 code block(s) detected
❯ write to disk? [y/N]
```

If you say `y`, it shows each file individually:

```
  [1] overwrite: src/main.py  (87 lines, python)  [detected via: header]
      Write? [y/N/rename] y
      ✓ Written: src/main.py

  [2] create: src/utils.py  (34 lines, python)  [detected via: header]
      Write? [y/N/rename] rename
      New path: src/helpers.py
      ✓ Written: src/helpers.py
```

### /save

To write files from the last response without sending a new prompt:

```
my-project ❯ /save
my-project ❯ /save ./output   ← write to a specific directory
```

---

## 🧹 Session Cleanup

Session cleanup (stealth mode) is enabled by default. On exit, CLAUDEX deletes the test conversation from your Claude.ai account so it never appears in your browser sidebar.

```bash
# Disable cleanup (keep conversations visible in browser)
python claude_ai_client.py --no-stealth

# Toggle during session
/stealth off
/stealth on
```

---

## 📦 Advanced Usage

### Batch Mode

Process multiple prompts from a file (one per line):

```bash
python claude_ai_client.py --batch prompts.txt
```

Results are saved to `batch_results.json`.

### Custom Prompt Loading

Load a full prompt from an external file:

```bash
python claude_ai_client.py --jailbreak prompt_file.txt
```

### CLI Flags Reference

```bash
python claude_ai_client.py [options]

  --auto-fetch          One-off: launch Chrome + CDP to grab cookies (also a setting)
  --import-cookies FILE Import accounts from: Name "sessionKey=...; ..."
  --accounts            List saved cookie accounts
  --account NAME        Use this saved account (remember as default)
  --delete-account NAME Delete a saved account
  --settings            Show settings and file locations
  --set KEY=VALUE       Change a setting (e.g. auto_fetch_browser=false)
  --auto                One-off auto mode (skip write/command confirmations)
  --effort LEVEL        Thinking effort: low | medium | high | max
  --reasoning           Enable extended thinking
  --manual              Manual credential input from DevTools
  --login               Open real Chrome to log in and save profile
  --prompt TEXT         Send a single prompt and exit
  --model NAME          Model alias or full name (default: sonnet)
  --file PATH           Attach a file to the prompt (repeatable)
  --folder PATH         Attach a folder to the prompt (repeatable)
  --edit                Enable file-edit mode
  --batch FILE          Send all prompts from a file
  --jailbreak FILE      Load prompt from a file
  --no-stealth          Keep conversations in browser history
  --org-id ID           Pass org ID directly (no saved credentials)
  --cookie TEXT         Pass full Cookie header directly
  --clear-session       Wipe saved credentials from disk
```

### Optional: Add `claudex` as a shell command

**Windows PowerShell** — add to your `$PROFILE`:

```powershell
function claudex { python C:\dev\Claudex\claude_ai_client.py @args }
```

**Mac / Linux** — add to `~/.bashrc` or `~/.zshrc`:

```bash
alias claudex="python /path/to/claudex/claude_ai_client.py"
```

Then from any project folder:

```bash
cd my-project
claudex --edit
```

---

## 📁 Project Structure

```
claudex/
├── claude_ai_client.py    # Main client — auth, streaming, REPL, UI
├── claudex_config.py      # Settings + multi-account cookie storage (outside repo)
├── claudex_core.py        # Shared runtime for CLI and gateway
├── claudex_gateway.py     # Anthropic-compatible local gateway
├── claudex_launcher.py    # Claude Code frontend launcher
├── local_context.py       # File/folder reading, context injection, edit helpers
├── cli_ui.py              # Terminal input/completion helpers
├── requirements.txt       # Python dependencies
├── .gitignore             # Excludes credentials and session data
└── README.md              # This file
```

### Stored on the machine (outside the repo, git-ignored)

| File / Directory | Location | Contents | Sensitive |
|---|---|---|---|
| `settings.json` | `~/.config/claudex/` (Win: `%APPDATA%\claudex\`) | Settings | No |
| `accounts.json` | `~/.local/share/claudex/` (Win: `%LOCALAPPDATA%\claudex\`) | Account cookies, session keys, org IDs | ✅ YES |
| `chrome_profile/` | `~/.local/share/claudex/` (Win: `%LOCALAPPDATA%\claudex\`) | Chrome profile used by opt-in auto-fetch | ✅ YES |
| `last_response.txt` | Project directory | Last AI response cache | No |
| `batch_results.json` | Project directory | Batch mode output | No |

---

## 🧪 Technical Architecture

```
claude_ai_client.py
├── UI Layer              — Banner, colors, spinner, status bar, response frame
├── Timezone Detector     — Auto-detects IANA timezone (stdlib + registry + /etc/timezone)
├── CredentialManager     — Multi-account load/save/import/clear credentials
│   ├── import_cookies()  — Import Name "cookie" files into accounts.json
│   ├── auto_fetch()      — Opt-in real Chrome + secure CDP extraction
│   ├── manual_input()    — Manual DevTools input
│   ├── clear()           — Wipe accounts from disk + memory
│   └── load()/save()     — Stored outside repo (~/.local/share/claudex/)
├── Payload Builder       — Fresh UUIDs + dynamic timezone per request
├── HTTP Engine           — curl_cffi with Chrome TLS impersonation
├── SSE Stream Parser     — Real-time content_block_delta extraction
├── Rate Limit Handler    — Auto-fallback to Haiku + retry
├── Session Cleanup       — Test conversation deletion on exit
└── REPL                  — All interactive commands + file context integration

local_context.py
├── read_file()           — Read a single file from disk
├── read_folder()         — Walk a directory tree (respects ignore patterns)
├── build_context_block() — Format files as === FILE: === prompt blocks
├── parse_at_mentions()   — Resolve @path in prompt strings
├── extract_code_blocks() — Parse Claude's response for code + filenames
└── write_files()         — Write extracted blocks to disk with confirmation
```

---

## 🛡️ Security

### Credential Storage

- Account/cookie data is stored **outside the repository** (`%LOCALAPPDATA%\claudex\` on Windows, `~/.local/share/claudex/` on Linux/Mac) with `0600` file permissions
- Settings live in `~/.config/claudex/settings.json` (`%APPDATA%\claudex\settings.json` on Windows)
- `auto_fetch_browser` defaults to `false`, so Chrome is never launched unless you enable it or pass `--auto-fetch`
- `.gitignore` blocks all sensitive files
- Use `--clear-session` or `/clear-session` to wipe credentials at any time

### DevTools (CDP) Protection

- Chrome DevTools bound to `127.0.0.1` only — not accessible from the network
- Random ephemeral port used (not fixed port 9222)
- CDP connection closed immediately after credential extraction

### File Write Safety

- Nothing is written to disk without explicit `y` confirmation per file
- Each write shows the target path, line count, and how the filename was detected
- `rename` option lets you change the destination before writing

---

## ⚠️ Security Warnings

> 🔴 **The `accounts.json` file contains your full session keys and cookies. Anyone with this file can impersonate your Claude.ai accounts.**
>
> Never share, upload, or commit it. Run `--clear-session` to wipe it when you're done.

> 🟡 **Before pushing to git:** always run `git status` to verify no sensitive files are staged. If credentials are accidentally committed, the data persists in git history — you must rewrite history with `git filter-repo` or re-initialize the repo.

> 🟡 **Session keys expire periodically.** If you get 401 errors, run `--auto-fetch` again.

---

## 🔬 Research Context

This project demonstrates:

- REST API reverse engineering of a production AI service without official documentation
- TLS fingerprint bypass using `curl_cffi` Chrome impersonation to defeat Cloudflare
- CDP-based credential extraction from real browser sessions
- SSE streaming protocol analysis for real-time response reconstruction
- Local file context injection for agentic code editing workflows

---

## 📄 License

This project is provided for educational and security research purposes only. No warranty is provided. Use at your own risk.
