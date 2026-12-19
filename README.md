# CLAUDEX

```
  ██████╗██╗      █████╗ ██╗   ██╗██████╗ ███████╗██╗  ██╗
 ██╔════╝██║     ██╔══██╗██║   ██║██╔══██╗██╔════╝╚██╗██╔╝
 ██║     ██║     ███████║██║   ██║██║  ██║█████╗   ╚███╔╝ 
 ██║     ██║     ██╔══██║██║   ██║██║  ██║██╔══╝   ██╔██╗ 
 ╚██████╗███████╗██║  ██║╚██████╔╝██████╔╝███████╗██╔╝ ██╗
  ╚═════╝╚══════╝╚═╝  ╚═╝ ╚═════╝ ╚═════╝ ╚══════╝╚═╝  ╚═╝
```

> ⚠️ **Note:** Claudex works, but its token usage is way too high compared with using Claude in a normal browser. Either use OpenCode or use your browser instead. I also recommend the **Switchboard** extension on [my GitHub page](https://github.com/LJK2git) — it lets you quickly switch between multiple Claude accounts without signing in and out each time.

**Project-folder context · Scoped file write-back · claude.ai — no API key required**

A reverse-engineered CLI client for Claude.ai that sends your local project to Claude in the conversation. Run it from a project folder, and Claudex uploads the project as a zip archive, lets Claude edit it in the code execution sandbox, downloads the edited archive, and writes only the changed files back into that folder — with per-file confirmation by default.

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

On top of that, it adds a **local file context layer**: load files and folders into Claude's context window, use `@path` mentions inline in prompts, and in project mode Claude edits the project in its code execution sandbox and returns an edited zip archive that Claudex applies back into the project.

```
┌──────────────┐     ┌───────────────┐     ┌──────────────┐
│  Your Files  │────▶│    CLAUDEX    │────▶│  claude.ai   │
│  (any dir)   │     │  TLS Spoof    │     │  REST + SSE  │
│              │◀────│  File Writer  │◀────│              │
└──────────────┘     └───────────────┘     └──────────────┘
```

### How It Works

1. **Credential Capture** — Import a cookie file, paste credentials from DevTools, or opt in to launching Chrome via CDP to extract `sessionKey`, `org_id`, and cookies
2. **TLS Fingerprinting** — Uses `curl_cffi` with Chrome impersonation to bypass Cloudflare's TLS fingerprint checks
3. **Session Replay** — Sends prompts to `/api/organizations/{org_id}/chat_conversations/{conv_id}/completion` with captured cookies
4. **SSE Streaming** — Parses `content_block_delta` events in real-time for word-by-word terminal output
5. **File Context** — Reads local files/folders and injects their contents into prompts as structured context blocks
6. **Project Mode** — Uploads the project folder as a zip, has Claude edit it in code execution and zip the result, then downloads and applies changed files inside the project directory
7. **Chat History** — Lists claude.ai conversations with `/sessions` and resumes any selected chat

---

## ✨ Key Features

| Feature | Description |
|---|---|
| **Streaming** | Incremental response streaming via SSE |
| **Local File Context** | Read single files or entire folder trees into Claude's context |
| **@mention Syntax** | Type `@src/main.py` in an interactive prompt to inject that file inline |
| **Project Mode** | Uploads a whole project folder as a zip archive, downloads Claude's edited archive, writes changed files into the project |
| **Chat History** | List claude.ai conversations with `/sessions` and continue an existing chat across turns |
| **Token-Lean Prompt** | Project mode skips tool schemas, shell access and machine-wide context |
| **Scoped Writes** | Project writes only accept relative paths inside the project directory |
| **Write Confirmation** | Per-file `y/N` prompt before anything touches disk (unless auto mode) |
| **Model Selection** | Switch between Haiku, Sonnet, Opus with `/model` |
| **Multi-Account Cookies** | Import, list, switch, and delete named claude.ai accounts |
| **Thinking Controls** | Extended thinking and effort levels (`low` … `max`) |
| **Staged Context** | Queue files with `/file`, `/folder`, or `/image` for the next prompt |
| **Session Cleanup** | Removes Claude.ai conversations created by Claudex when stealth is on |
| **Dynamic Timezone** | Auto-detects system timezone (IANA) — no hardcoded fingerprints |
| **Secure CDP** | DevTools bound to `127.0.0.1` with a random ephemeral port |
| **Safe Credential Storage** | Accounts stored outside repo with restricted permissions |
| **Legacy Agentic Mode** | Optional `/project off` mode with markdown code-block writeback and confirmed shell blocks |
| **TLS Impersonation** | `curl_cffi` Chrome impersonation for claude.ai requests |

---

## 🛠️ Installation

### Prerequisites

- Python 3.10+ (the main client uses modern type-hint syntax)
- Google Chrome (for optional browser-based credential capture)
- A Claude.ai account (free tier works)

### Setup

```bash
# Clone the repository
git clone https://github.com/LJK2git/Claudex.git
cd Claudex

# Install dependencies
pip install -r requirements.txt
```

> **Note:** This tool uses your real installed Chrome when browser capture is enabled — not Playwright's managed browser.

### Dependencies

| Package | Purpose |
|---|---|
| `curl_cffi` | HTTP client with Chrome TLS fingerprint impersonation |
| `playwright` | CDP connection to real Chrome for opt-in credential extraction |
| `prompt_toolkit` | Optional richer input/completion; falls back to plain `input()` |

---

## 🚀 Usage

### Launch Modes

The native CLI is the normal way to use Claudex:

```bash
cd ~/code/my-project
python /path/to/Claudex/claude_ai_client.py
# or, from the repo checkout on Linux/macOS, use the venv wrapper:
#   alias claudex='/path/to/Claudex/claudex.sh'
#   claudex
```

It starts in **project mode** (`project_mode: true`): every prompt uploads the
current project folder to Claude as a zip archive, Claude edits it in the code
execution sandbox and zips the result, and Claudex writes the changed files
back into that folder. Project prompts continue the active conversation across
turns until `/new`; use `/sessions` to list chat history and resume an older
conversation. If zip upload is unavailable, it falls back to sending the
project as inline text.

Optional Windows batch helpers are included: `claudex.bat` / `claudex-cli.bat`
run `claudex_launcher.py`, and `claudex-gateway.bat` runs the local gateway.
(They assume Python is installed at `C:\Program Files\Python313\python.exe`.)

If a real Claude Code executable is installed, `claudex_launcher.py` starts the
local gateway and runs Claude Code as an optional frontend; without it, the
launcher falls back to the native CLI. The launcher checks `claude --version`
so it skips unrelated chat CLIs named `claude`. Claude Code sessions use the
`reasoning` and `reasoning_effort` settings, and claude.ai thinking summaries
are streamed as thinking blocks. (claude.ai exposes one-sentence thinking
summaries, not its full hidden chain of thought.)

### Settings

Settings live at `~/.config/claudex/settings.json` (`%APPDATA%\claudex\settings.json` on Windows).
Cookie/account data lives at `~/.local/share/claudex/accounts.json`
(`%LOCALAPPDATA%\claudex\accounts.json` on Windows) — never inside the repo.

| Setting | Default | Description |
|---|---|---|
| `auto_fetch_browser` | `false` | launch Chrome + CDP to grab cookies when no session is saved |
| `default_account` | `null` | account used when `--account` is not passed |
| `default_model` | `"sonnet"` | model used when `--model` is not passed |
| `stealth` | `false` | opt in to deleting conversations created by Claudex (on `/new`, model/account changes, and exit) |
| `auto_mode` | `false` | **manual** by default: ask before writes; `true` = auto |
| `project_mode` | `true` | send whole project folder and write only the changed files Claude returns |
| `project_zip` | `true` | upload the project as a zip archive for code execution instead of inline text |
| `reasoning` | `true` | enable extended thinking (`thinking_mode: auto`) in CLI + Claude Code |
| `reasoning_effort` | `"high"` | thinking effort: `low`, `medium`, `high`, `max` (CLI + Claude Code) |
| `request_timeout` | `1200` | timeout in seconds for a claude.ai response (30–3600; default 20 minutes) |

```bash
python claude_ai_client.py --settings                       # show settings + paths
python claude_ai_client.py --set auto_fetch_browser=false   # change a setting
python claude_ai_client.py --set project_mode=true          # ensure project mode is on
```

Inside the CLI: `/settings [key value]`, `/accounts`, `/account NAME`, `/account delete NAME`, `/import-cookies FILE`.
`/settings` saves changes to `settings.json`; changing `stealth`, `auto_mode`,
`project_mode`, `project_zip`, `reasoning`, or `reasoning_effort` takes effect immediately.
Changing `default_account` or `default_model` applies on the next start.
Session-only toggles (not saved): `/project on|off`, `/auto [on|off]`, `/manual`,
`/thinking on|off`, `/reasoning on|off`, and `/effort low|medium|high|max`.
The status bar shows `project`/`agentic`, `manual`/`auto`, and `thinking off` or `thinking <effort>`.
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
5. Enter an account name, optional `org_id`/`conv_id`, and the Cookie header when prompted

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
# Interactive project editing (default: whole folder snapshot in, changed files back)
python claude_ai_client.py

# Single prompt against the current project
python claude_ai_client.py --prompt "fix the bug in src/main.py"

# Attach specific files as extra context
python claude_ai_client.py --file src/main.py --file utils/helpers.py

# Toggle project mode off/on inside a session
/project off
/project on

# Choose a model
python claude_ai_client.py --model opus

# Opt in to deleting conversations after prompts (off by default)
python claude_ai_client.py --set stealth=true
```

---

### Interactive Session Example (project mode)

```
  claudex · my-project · claude-sonnet-4-6 · project · manual · thinking high
  ────────────────────────────────────────────────────────────────────────

  my-project ❯ fix the bug in src/main.py where parse_args crashes on empty input

  ◆ loading project my-project...
  loaded 12 file(s) as context
  ◆ write_file → overwrite: src/main.py  (52 lines)
  ❯ Write src/main.py? [y/N] y
  ✓ Updated: /home/user/code/my-project/src/main.py

  Fixed the empty-input crash and returned the complete updated file.

  my-project ❯ add tests for the empty-input case
```

---

## ⌨️ Commands

These are the slash commands implemented by the native CLI:

### Session

| Command | Description |
|---|---|
| `/help` | Print the built-in command menu |
| `/model [name]` | Show current model or switch model (starts a fresh conversation) |
| `/models` | List available model aliases with current selection |
| `/thinking [on\|off\|low\|medium\|high\|max]` | Show or change thinking mode/effort for this session |
| `/reasoning [on\|off]` | Alias for `/thinking` |
| `/effort [low\|medium\|high\|max]` | Show or set thinking effort for this session |
| `/auto [on\|off]` | Manual (confirm writes) or auto mode for this session |
| `/manual` | Switch to manual mode (confirm writes/commands) |
| `/project [on\|off]` | Whole-project mode (default) or legacy agentic mode for this session |
| `/sessions` | List recent claude.ai conversations with previews, dates, models, turn counts, and UUIDs |
| `/sessions more` | Load the next page of conversation history |
| `/sessions current` | Show the active conversation and its UUID |
| `/sessions <number>` | Continue the listed conversation by number (for example `/sessions 3`) |
| `/sessions <uuid-prefix>` | Continue a conversation by UUID or unique prefix (for example `/sessions d1bd0ba6`) |
| `/refresh` | Reset the request-timeout timer to the configured duration (20 minutes by default) |
| `/settings [key val]` | Show settings, one key, or persist a key/value change |
| `/accounts` | List saved cookie accounts |
| `/account [name]` | Show or switch saved account (remembered as default) |
| `/account delete <name>` | Delete a saved account |
| `/import-cookies <file>` | Import accounts from a cookie file |
| `/cd [path]` | Show or change the working directory |
| `/ls [path]` | List a directory |
| `/new` | Start a fresh conversation (cleans up the previous one when stealth is on) |
| `/clear-session` | Wipe saved credentials from disk/memory and exit |
| `exit / quit / q` | Quit (cleans up conversations when stealth is on) |

Continuing a chat from history:

```text
  my-project ❯ /sessions
  Conversations  use /sessions <number> to continue · /sessions more for older
  ────────────────────────────────────────────────────────────────────────────
     1. Fix the build issue in src/main.py
       2026-12-18 20:55  claude-sonnet-5-5  2 turns  d1bd0ba6-fc7c-4f0c-86fb-12e2f2e26800
     2. Named history chat
       ...

  my-project ❯ /sessions 1
  ✓ continuing conversation: Fix the build issue in src/main.py
  conv_id: d1bd0ba6-fc7c-4f0c-86fb-12e2f2e26800  ·  send a message to continue · /new for fresh chat

  ── last Claude message ──
  Fixed the empty-input crash and added a regression test.

  my-project ❯ also add regression tests
```

Selecting a conversation prints the last visible message Claude sent in that
chat so you can see where you left off. After selecting a conversation, prompts
in project mode continue that chat (and upload the current local project
snapshot each turn) until `/new`.

Use `/refresh` whenever you want to reset the request-timeout timer back to its
full duration (for example, `timer reset — request timeout: 20m 00s (1200s)`).
The timeout also restarts naturally on every new request.

### Files, Images & Output

| Command | Description |
|---|---|
| `@path` | Inline a file, folder, or image directly in your prompt |
| `/file <path>` | Stage a file for the next prompt |
| `/folder <path>` | Stage a folder for the next prompt |
| `/image <path>` | Attach an image file to the next prompt |
| `/context` | Show staged files |
| `/context clear` | Clear staged files |
| `/save [dir]` | Extract code blocks from the last response and write them (prompts per block) |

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

## 📦 Project Mode (default)

Project mode is the intended workflow: talk to Claude about your project, upload
the whole project folder as a zip archive, and let Claude edit it in the code
execution sandbox. Claudex then downloads the edited archive and writes the
changed files back into your folder.

```bash
cd ~/code/my-project
python /path/to/Claudex/claude_ai_client.py
```

### How it works

1. Claudex zips the current working directory. Ignored directories
   (`node_modules/`, `.git/`, `venv/`, `dist/`, `build/`, …), ignored files, and
   symlinks that point outside the project are skipped.
2. The zip is uploaded into the conversation's code execution sandbox (requires
   Claude's **Code execution and file creation** capability, enabled by default
   on most plans). Claudex instructs Claude to unzip it under
   `/home/claude/project`, edit the files there with shell/file tools, and
   create a result zip at a per-conversation path such as
   `/home/claude/claudex-result-<conversation>.zip` immediately after editing
   (before extra checks or explanation). Legacy tool XML, shell instructions,
   and machine-wide context are not included.
3. Claude works in the sandbox and replies with a brief summary, so large files
   (like a 250 KB `App.swift`) are not regenerated token-by-token in the chat
   response. This keeps requests well inside the timeout.
4. Claudex downloads the result zip from the sandbox
   (`/wiggle/download-file?path=...`) and writes only files that actually
   changed or were created. In manual mode (default) it asks
   `Write <path>? [y/N]` for each changed file; with `/auto on` (or
   `auto_mode: true`) it writes without asking.

If zipping or the sandbox upload fails, project mode automatically falls back to
sending the project as inline text context (and Claude returns full-file
`<file path="...">` blocks, as before). If the result zip is missing or cannot be
downloaded (for example, Claude was cut off by a usage limit before creating
it), Claudex inspects the conversation and downloads the edited files directly
from the sandbox's `/home/claude/project` folder, applying only files that
changed. If that recovers nothing, it falls back to explicit `<file>` blocks in
the response, if any. When Claude stops early because of a usage limit, Claudex
also prints a warning. Disable zip upload with `--set project_zip=false` or
`/settings project_zip off`.

### Project boundaries and limits

- Writes only accept relative paths inside the project directory. `../`
  traversals, absolute paths, symlink entries, and escapes through local
  symlinks are refused.
- Archive entries in ignored directories/files (`.git/`, `node_modules/`,
  lockfiles, etc.) are skipped, and unchanged files are left alone.
- Extracted files are size-capped (50 MB per file, 200 MB per archive).
- If the inline-text fallback returns `<file>` blocks they are applied directly;
  otherwise Claudex falls back to filename-hinted markdown code blocks, still
  restricted to the project directory and still confirmed per file in manual
  mode.
- Project prompts continue the active conversation across turns (including a
  chat selected through `/sessions`) until `/new`, `/model`, an account change,
  or exit. Reused conversations use unique sandbox result-zip paths each turn
  so a stale zip from an earlier turn cannot be applied over newer local edits.
- When stealth is on, Claudex-created conversations are cleaned up on `/new`,
  `/model`, account changes, and exit; resumed historical conversations are
  never auto-deleted.
- Zip mode includes up to 50 MB per file and 200 MB uncompressed per project.
- Inline-text fallback limits: 600,000 bytes per file, 600,000 characters of
  context per prompt (~150k tokens), and up to 60 text files per folder snapshot.
- `/project off` switches back to the legacy agentic mode; `/project on`
  restores project mode.

---

## 📁 File & Folder Context

CLAUDEX can read text-based files and attach images from your PC into Claude's context.

### @mention syntax

Type `@path` in an interactive prompt — CLAUDEX resolves it automatically:

```
my-project ❯ explain @src/parser.py and how it relates to @src/main.py
my-project ❯ review the whole @./src folder for security issues
my-project ❯ what does @config/settings.yaml do?
```

For images, use `@path/to/screenshot.png` or `/image path/to/screenshot.png` to attach the image to your next prompt.

### Staging with /file, /folder, and /image

Stage files in advance so they're included with your next prompt:

```
my-project ❯ /file src/main.py
◆ staged  src/main.py  (4.2 KB)

my-project ❯ /folder tests/
◆ staged 8 file(s) from tests/

my-project [9 staged] ❯ why are these tests failing?
```

In project mode, files already inside the project snapshot are not sent twice;
only explicitly staged files outside the project are appended as extra context.

### Supported file types

CLAUDEX reads any plain-text file: `.py`, `.js`, `.ts`, `.go`, `.rs`, `.java`, `.cs`, `.html`, `.css`, `.json`, `.yaml`, `.toml`, `.md`, `.sql`, `.sh`, `.ps1`, and more.

Automatically skipped in folder scans: ignored directories (`node_modules/`, `__pycache__/`, `.git/`, `venv/`, `dist/`, `build/`, etc.), files over 600,000 bytes, and binary files.

---

## 🧓 Legacy Agentic Mode (`/project off`)

With `/project off`, Claudex uses the older agentic prompt and markdown
code-block writer instead of whole-project snapshots. In this mode, Claudex
auto-loads project files when the request looks code-related, and reused
conversations can stay multi-turn until `/new`, `/model`, account changes, or
cleanup on exit. `/sessions` works in both modes to list history and resume a
previous conversation.

```bash
python claude_ai_client.py
my-project ❯ /project off
```

In this mode, Claude may return markdown code fences with filename hints. After
the response, Claudex asks before writing each block unless auto mode is on:

```
  [1] overwrite: src/main.py  (87 lines, python)  [via: hint]
      Write? [y/N] y
      ✓ Updated: /home/user/code/my-project/src/main.py
```

Auto mode in legacy mode can also run shell commands from Claude's response;
manual mode asks before each command. Project mode never executes local shell
commands — uploaded zip archives are unpacked only inside Claude's sandbox.

### /save

To write code blocks from the last response without sending a new prompt
(always asks before writing each block, with `y/N/rename`):

```
my-project ❯ /save
my-project ❯ /save ./output   ← write to a specific directory
```

---

## 🧹 Session Cleanup

Session cleanup (stealth mode) is **off by default**. When enabled,
conversations created by Claudex are deleted from your Claude.ai account when
cleanup runs (on `/new`, `/model`, account change, and on exit). Historical
conversations resumed with `/sessions` are not deleted automatically.

```bash
# Opt in persistently (delete Claudex-created conversations)
python claude_ai_client.py --set stealth=true

# Disable cleanup persistently (default)
python claude_ai_client.py --set stealth=false

# Toggle persistently during a session (applies immediately)
/settings stealth on
/settings stealth off
```

---

## 📦 Advanced Usage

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
  --reasoning           Enable extended thinking (on by default via settings)
  --manual              Manual credential input from DevTools
  --login               Open real Chrome to log in and save profile
  --prompt TEXT         Send a single prompt and exit
  --model NAME          Model alias or full name (default: sonnet)
  --file PATH           Attach a file to the prompt (repeatable)
  --folder PATH         Attach a folder to the prompt (repeatable)
  --no-stealth          Force cleanup off for this run (cleanup is off by default)
  --org-id ID           Pass org ID directly (with --cookie)
  --conv-id ID          Pass conversation ID directly (with --org-id/--cookie)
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
claudex
```

---

## 📁 Project Structure

```
claudex/
├── claude_ai_client.py    # Main client — auth, streaming, REPL, project mode
├── claudex_config.py      # Settings + multi-account cookie storage (outside repo)
├── claudex_core.py        # Streaming runtime used by the gateway
├── claudex_gateway.py     # Anthropic-compatible local gateway
├── claudex_launcher.py    # Optional Claude Code frontend launcher (falls back to CLI)
├── local_context.py       # File/folder reading, context injection, edit helpers
├── cli_ui.py              # Optional prompt_toolkit input/completion helpers
├── claudex.bat / claudex-cli.bat / claudex-gateway.bat  # Windows helpers
├── requirements.txt       # Python dependencies
├── .gitignore             # Excludes credentials and session data
└── README.md              # This file
```

### Stored on the machine

| File / Directory | Location | Contents | Sensitive |
|---|---|---|---|
| `settings.json` | `~/.config/claudex/` (Win: `%APPDATA%\claudex\`) | Settings | No |
| `accounts.json` | `~/.local/share/claudex/` (Win: `%LOCALAPPDATA%\claudex\`) | Account cookies, session keys, org IDs | ✅ YES |
| `chrome_profile/` | `~/.local/share/claudex/` (Win: `%LOCALAPPDATA%\claudex\`) | Chrome profile used by opt-in browser auth | ✅ YES |
| `last_response.txt` | Claudex script directory (git-ignored) | Last AI response cache | No |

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
├── HTTP Engine           — curl_cffi with Chrome TLS impersonation (requests fallback)
├── SSE Stream Parser     — Real-time content_block_delta extraction (text + thinking summaries)
├── Project Mode          — run_project() + _apply_project_zip() (sandbox zip writeback)
├── Session Cleanup       — Deletes Claudex-created conversations when stealth is on
└── REPL                  — All interactive commands
    ├── run_project()     — Upload zip, send prompt, download result zip, apply changed files
    ├── _apply_project_zip() — Safely write changed/new files from sandbox result zip
    ├── _recover_project_from_sandbox() — Fallback: download changed files directly from sandbox
    ├── _write_project_changes() — Fallback: parse <file path="..."> blocks safely
    └── run_agent()       — Legacy /project off mode (markdown blocks + optional shell)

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

- Manual mode (default) asks `Write <path>? [y/N]` for every file before writing
- Project mode only writes relative paths inside the project directory; `../`, absolute paths, and symlink escapes are refused
- Project mode never executes local shell commands or tool calls from Claude's response; the uploaded zip is only unpacked inside Claude's code execution sandbox, and the downloaded result archive or direct sandbox file fallback is validated entry-by-entry (relative paths only, no ignored/symlink entries) before writing
- Each write shows the target path and line count

---

## ⚠️ Security Warnings

> 🔴 **The `accounts.json` file contains your full session keys and cookies. Anyone with this file can impersonate your Claude.ai accounts.**
>
> Never share, upload, or commit it. Run `--clear-session` to wipe it when you're done.

> 🟡 **Before pushing to git:** always run `git status` to verify no sensitive files are staged. If credentials are accidentally committed, the data persists in git history — you must rewrite history with `git filter-repo` or re-initialize the repo.

> 🟡 **Session keys expire periodically.** If you get 401 errors, re-import cookies (`--import-cookies`), run `--manual`, or run `--auto-fetch` / `--login` again.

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
