"""
local_context.py — Local file/folder context + edit utilities for Claude.ai RE Client

Responsibilities:
  - Read single files or entire directory trees
  - Build a structured context block injected into prompts
  - Parse @path mentions inline in prompts
  - Extract code blocks from Claude's responses, detect target filenames
  - Write files back to disk (with optional confirmation)
"""

import os
import re
import sys
from pathlib import Path

# ═══════════════════════════════════════════════════════════
#  CONFIGURATION
# ═══════════════════════════════════════════════════════════

# Extensions treated as plain text (safe to read and inject)
TEXT_EXTENSIONS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs",
    ".java", ".kt", ".scala", ".go", ".rs", ".c", ".cpp", ".h", ".hpp",
    ".cs", ".fs", ".vb", ".rb", ".php", ".swift", ".dart", ".lua",
    ".html", ".htm", ".css", ".scss", ".sass", ".less",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".md", ".txt", ".rst", ".csv", ".xml", ".svg",
    ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd",
    ".sql", ".graphql", ".proto",
    ".dockerfile", ".gitignore", ".gitattributes", ".editorconfig",
    ".prettierrc", ".eslintrc", ".babelrc", ".env.example",
}

# Directory names always skipped during folder walks
IGNORE_DIRS = {
    ".git", ".hg", ".svn",
    "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache",
    "venv", ".venv", "env",
    "dist", "build", "out", ".next", ".nuxt",
    ".idea", ".vscode", ".vs",
    "coverage", ".coverage", "htmlcov",
}

# File names always skipped
IGNORE_FILES = {
    ".DS_Store", "Thumbs.db", "desktop.ini",
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "poetry.lock", "Pipfile.lock",
}

MAX_FILE_BYTES  = 200_000   # 200 KB per file
MAX_TOTAL_CHARS = 80_000    # total context injected into one prompt
MAX_FOLDER_FILES = 60       # max files read from a folder walk


# ═══════════════════════════════════════════════════════════
#  FILE READING
# ═══════════════════════════════════════════════════════════

def read_file(path: str, base_dir: str = ".") -> dict:
    """
    Read a single file from disk.

    Returns:
        {
          "path":    str,       absolute path
          "relpath": str,       display path (relative to base_dir if possible)
          "ext":     str,       lowercased extension e.g. ".py"
          "size":    int,       bytes
          "content": str,       decoded text
          "error":   str|None
        }
    """
    # Resolve against base_dir if not absolute
    if not os.path.isabs(path):
        candidate = os.path.normpath(os.path.join(base_dir, path))
    else:
        candidate = os.path.normpath(path)

    # Friendly display path
    try:
        relpath = os.path.relpath(candidate, base_dir)
    except ValueError:
        relpath = candidate  # different drives on Windows

    result = {
        "path":    candidate,
        "relpath": relpath,
        "ext":     Path(candidate).suffix.lower(),
        "size":    0,
        "content": "",
        "error":   None,
    }

    if not os.path.exists(candidate):
        result["error"] = f"File not found: {candidate}"
        return result
    if not os.path.isfile(candidate):
        result["error"] = f"Not a file: {candidate}"
        return result

    size = os.path.getsize(candidate)
    result["size"] = size

    if size > MAX_FILE_BYTES:
        result["error"] = (
            f"File too large ({size:,} B). Max is {MAX_FILE_BYTES:,} B. "
            "Trim it or read a specific section."
        )
        return result

    try:
        with open(candidate, "r", encoding="utf-8", errors="replace") as f:
            result["content"] = f.read()
    except Exception as exc:
        result["error"] = f"Read error: {exc}"

    return result


# ═══════════════════════════════════════════════════════════
#  FOLDER WALKING
# ═══════════════════════════════════════════════════════════

def read_folder(path: str, base_dir: str = ".", extensions: set = None,
                max_files: int = MAX_FOLDER_FILES) -> list:
    """
    Recursively walk a directory and read all text files.

    Returns a list of read_file() dicts sorted by relative path.
    A sentinel dict with error="truncated" is appended if cap is hit.
    """
    abs_path = os.path.normpath(
        path if os.path.isabs(path) else os.path.join(base_dir, path)
    )

    if not os.path.exists(abs_path):
        return [_err_entry(path, f"Directory not found: {abs_path}")]
    if not os.path.isdir(abs_path):
        return [_err_entry(path, f"Not a directory: {abs_path}")]

    exts = extensions if extensions is not None else TEXT_EXTENSIONS
    collected = []

    for root, dirs, files in os.walk(abs_path):
        # Prune unwanted dirs in-place so os.walk doesn't descend into them
        dirs[:] = sorted(d for d in dirs if d not in IGNORE_DIRS
                         and not d.endswith(".egg-info"))

        for fname in sorted(files):
            if fname in IGNORE_FILES:
                continue
            ext = Path(fname).suffix.lower()
            if ext not in exts and fname.lower() not in TEXT_EXTENSIONS:
                continue

            fpath = os.path.join(root, fname)
            entry = read_file(fpath, base_dir=abs_path)
            collected.append(entry)

            if len(collected) >= max_files:
                collected.append(_err_entry(
                    f"[>{max_files} files]", "truncated", kind="truncated"
                ))
                return collected

    return collected


def _err_entry(relpath: str, msg: str, kind: str = "error") -> dict:
    return {"path": "", "relpath": relpath, "ext": "", "size": 0,
            "content": "", "error": kind if kind == "truncated" else msg}


# ═══════════════════════════════════════════════════════════
#  CONTEXT BLOCK BUILDER
# ═══════════════════════════════════════════════════════════

def build_context_block(files: list, label: str = "") -> str:
    """
    Format file dicts into a prompt-injectable block that Claude can parse.

    Format per file:
        === FILE: src/main.py ===
        ```python
        <content>
        ```

    Claude is instructed (via FILE_EDIT_SYSTEM_PROMPT in the main client)
    to use the same === FILE: <name> === header when it returns edited code,
    so the client can extract and write back correctly.
    """
    parts = []
    total = 0

    for f in files:
        if f.get("error") == "truncated":
            parts.append(f"\n[Note: folder truncated — {f['relpath']}]")
            continue
        if f.get("error"):
            parts.append(f"\n[Could not load {f['relpath']}: {f['error']}]")
            continue

        header  = f"\n=== FILE: {f['relpath']} ===\n"
        lang    = _ext_to_lang(f["ext"])
        body    = f"```{lang}\n{f['content']}\n```"
        block   = header + body

        if total + len(block) > MAX_TOTAL_CHARS:
            remaining = MAX_TOTAL_CHARS - total
            if remaining > 300:
                parts.append(
                    header + f"```{lang}\n{f['content'][:remaining]}\n"
                    "[... truncated: context size limit]\n```"
                )
            parts.append("\n[Note: further files omitted — context limit reached]")
            break

        parts.append(block)
        total += len(block)

    if not parts:
        return ""

    prefix = f"### Local Context{': ' + label if label else ''}\n"
    suffix = "\n### End of Local Context\n"
    return prefix + "".join(parts) + suffix


# ═══════════════════════════════════════════════════════════
#  @MENTION PARSER
# ═══════════════════════════════════════════════════════════

# Matches @path, @"path with spaces", @'path with spaces'
_AT_RE = re.compile(r'@(?:"([^"]+)"|\'([^\']+)\'|([^\s,;]+))')


def parse_at_mentions(prompt: str, base_dir: str = ".") -> tuple:
    """
    Scan a prompt for @path references, load each as file or folder,
    strip the mentions from the prompt text, and return both parts.

    Usage:
        explain @src/main.py and @utils/

    Returns:
        (clean_prompt: str, context_block: str)
        context_block is "" when no valid mentions are found.
    """
    matches = _AT_RE.findall(prompt)
    if not matches:
        return prompt, ""

    files = []
    seen  = set()

    for groups in matches:
        raw = groups[0] or groups[1] or groups[2]
        norm = os.path.normpath(
            raw if os.path.isabs(raw) else os.path.join(base_dir, raw)
        )
        if norm in seen:
            continue
        seen.add(norm)

        if os.path.isdir(norm):
            files.extend(read_folder(norm, base_dir=base_dir))
        elif os.path.isfile(norm):
            files.append(read_file(norm, base_dir=base_dir))
        else:
            files.append(_err_entry(raw, f"Path not found: {norm}"))

    clean   = _AT_RE.sub("", prompt).strip()
    clean   = re.sub(r"  +", " ", clean)
    context = build_context_block(files)
    return clean, context


# ═══════════════════════════════════════════════════════════
#  CODE BLOCK EXTRACTOR
# ═══════════════════════════════════════════════════════════

# Fenced code block: optional language tag, then content
_FENCE_RE = re.compile(r"```(\w*)\n(.*?)```", re.DOTALL)

# === FILE: path/to/file.py === header (what Claude is instructed to emit)
_FILE_HEADER_RE = re.compile(r"===\s*FILE:\s*(.+?)\s*===")

# Fallback: filename hints like `src/main.py`, **main.py**, # main.py
_HINT_RE = re.compile(
    r'(?:file[:\s]+|`|#\s*|\*\*)'
    r'([\w./\\-]+\.[a-zA-Z0-9]{1,10})'
    r'(?:`|\*\*)?',
    re.IGNORECASE
)


def extract_code_blocks(response: str) -> list:
    """
    Parse all fenced code blocks from a Claude response.

    Tries to detect the target filename from:
      1. === FILE: path === header on the line immediately before the block
      2. A filename hint (backtick, bold, comment) on the preceding line
      3. Auto-generated fallback name

    Returns list of dicts:
        {
          "index":    int,
          "lang":     str,
          "content":  str,
          "filename": str,    target file path (may be relative)
          "source":   str,    "header" | "hint" | "auto"
        }
    """
    blocks = []
    response_lines = response.split("\n")

    for idx, m in enumerate(_FENCE_RE.finditer(response)):
        lang    = m.group(1).strip().lower()
        content = m.group(2)

        # Which line does this block start on?
        start_line = response[: m.start()].count("\n")
        prev_line  = response_lines[start_line - 1].strip() if start_line > 0 else ""
        prev2_line = response_lines[start_line - 2].strip() if start_line > 1 else ""

        filename = None
        source   = "auto"

        # 1. === FILE: ... === header (preferred — instructed format)
        for candidate_line in (prev_line, prev2_line):
            hm = _FILE_HEADER_RE.search(candidate_line)
            if hm:
                filename = hm.group(1).strip()
                source   = "header"
                break

        # 2. Inline filename hint
        if not filename:
            for candidate_line in (prev_line, prev2_line):
                hm = _HINT_RE.search(candidate_line)
                if hm:
                    filename = hm.group(1).strip()
                    source   = "hint"
                    break

        # 3. Auto-generate
        if not filename:
            filename = _auto_filename(idx + 1, lang)
            source   = "auto"

        blocks.append({
            "index":    idx + 1,
            "lang":     lang,
            "content":  content,
            "filename": filename,
            "source":   source,
        })

    return blocks


# ═══════════════════════════════════════════════════════════
#  FILE WRITER
# ═══════════════════════════════════════════════════════════

def write_files(blocks: list, base_dir: str = ".", confirm: bool = True) -> list:
    """
    Write extracted code blocks back to disk.

    Args:
        blocks   : list from extract_code_blocks()
        base_dir : root directory to resolve relative paths against
        confirm  : if True, prompt user before each write

    Returns:
        List of absolute paths that were written.
    """
    if not blocks:
        print("  [!] No code blocks found in last response.")
        return []

    written = []
    for b in blocks:
        rel  = b["filename"]
        dest = rel if os.path.isabs(rel) else os.path.join(base_dir, rel)
        dest = os.path.normpath(dest)

        # Show what we're about to do
        action = "overwrite" if os.path.exists(dest) else "create"
        lines  = b["content"].count("\n") + 1
        print(f"\n  [{b['index']}] {action}: {dest}  ({lines} lines, {b['lang'] or '?'})"
              f"  [detected via: {b['source']}]")

        if confirm:
            choice = input("      Write? [y/N/rename] ").strip().lower()
            if choice == "rename":
                new_name = input("      New path: ").strip()
                if new_name:
                    dest = (new_name if os.path.isabs(new_name)
                            else os.path.join(base_dir, new_name))
                    dest = os.path.normpath(dest)
            elif choice != "y":
                print("      Skipped.")
                continue

        os.makedirs(os.path.dirname(dest) if os.path.dirname(dest) else base_dir,
                    exist_ok=True)
        with open(dest, "w", encoding="utf-8") as f:
            f.write(b["content"])
        print(f"      ✓ Written: {dest}")
        written.append(dest)

    return written


# ═══════════════════════════════════════════════════════════
#  DISPLAY HELPERS
# ═══════════════════════════════════════════════════════════

def format_file_summary(files: list) -> str:
    """Short human-readable summary of a file list."""
    lines = []
    for f in files:
        if f.get("error") == "truncated":
            lines.append(f"    [!] {f['relpath']}")
        elif f.get("error"):
            lines.append(f"    [!] {f['relpath']}: {f['error']}")
        else:
            lines.append(f"    {f['relpath']}  ({f['size'] / 1024:.1f} KB)")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════
#  INTERNAL HELPERS
# ═══════════════════════════════════════════════════════════

def _ext_to_lang(ext: str) -> str:
    return {
        ".py": "python", ".js": "javascript", ".ts": "typescript",
        ".jsx": "jsx", ".tsx": "tsx", ".java": "java", ".kt": "kotlin",
        ".go": "go", ".rs": "rust", ".c": "c", ".cpp": "cpp",
        ".h": "c", ".hpp": "cpp", ".cs": "csharp", ".rb": "ruby",
        ".php": "php", ".swift": "swift", ".html": "html", ".css": "css",
        ".scss": "scss", ".json": "json", ".yaml": "yaml", ".yml": "yaml",
        ".toml": "toml", ".md": "markdown", ".sql": "sql",
        ".sh": "bash", ".bash": "bash", ".ps1": "powershell", ".xml": "xml",
        ".graphql": "graphql", ".proto": "protobuf",
    }.get(ext, "")


def _auto_filename(index: int, lang: str) -> str:
    ext = {
        "python": ".py", "javascript": ".js", "typescript": ".ts",
        "jsx": ".jsx", "tsx": ".tsx", "java": ".java", "kotlin": ".kt",
        "go": ".go", "rust": ".rs", "c": ".c", "cpp": ".cpp",
        "csharp": ".cs", "ruby": ".rb", "php": ".php", "swift": ".swift",
        "html": ".html", "css": ".css", "scss": ".scss", "json": ".json",
        "yaml": ".yaml", "toml": ".toml", "markdown": ".md", "sql": ".sql",
        "bash": ".sh", "shell": ".sh", "powershell": ".ps1", "xml": ".xml",
    }.get(lang, ".txt")
    return f"snippet_{index}{ext}"
