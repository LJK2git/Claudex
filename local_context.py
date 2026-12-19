"""
local_context.py — File system tools for the Claudex agentic loop

All functions here are called by the tool executor in claude_ai_client.py.
They operate on the local filesystem relative to the session working directory.

Tools exposed to Claude:
  list_dir(path)                  — directory listing
  read_file(path)                 — read file contents
  write_file(path, content)       — create or overwrite a file
  edit_file(path, old, new)       — exact string replace in a file
  glob_files(pattern, path)       — find files by glob
  search_files(pattern, path)     — grep-style search across files
  delete_file(path)               — delete a file (with confirmation)
  move_file(src, dst)             — rename / move a file

Context helpers (used internally by the client):
  build_context_block(files)      — format file dicts into prompt text
  extract_code_blocks(response)   — parse code blocks from a response
  format_file_summary(files)      — human-readable file list
"""

import fnmatch
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

# ═══════════════════════════════════════════════════════════
#  CONFIGURATION
# ═══════════════════════════════════════════════════════════

TEXT_EXTENSIONS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs",
    ".java", ".kt", ".scala", ".go", ".rs", ".c", ".cpp", ".h", ".hpp",
    ".cs", ".fs", ".vb", ".rb", ".php", ".swift", ".dart", ".lua",
    ".html", ".htm", ".css", ".scss", ".sass", ".less",
    ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf",
    ".md", ".txt", ".rst", ".csv", ".xml",
    ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd",
    ".sql", ".graphql", ".proto",
    ".dockerfile", ".gitignore", ".gitattributes", ".editorconfig",
    ".prettierrc", ".eslintrc", ".babelrc", ".env.example",
}

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}

IMAGE_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
}

BINARY_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".svg",  # images
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",  # docs
    ".zip", ".tar", ".gz", ".bz2", ".7z", ".rar",  # archives
    ".mp3", ".wav", ".flac", ".aac", ".ogg", ".mp4", ".avi", ".mkv", ".mov",  # media
    ".exe", ".dll", ".so", ".dylib", ".bin", ".dat",  # binaries
    ".pyc", ".pyo", ".class", ".o", ".a", ".lib",  # compiled
    ".db", ".sqlite", ".sqlite3",  # databases
    ".woff", ".woff2", ".ttf", ".eot",  # fonts
}

IGNORE_DIRS = {
    ".git", ".hg", ".svn",
    "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache",
    "venv", ".venv", "env",
    "dist", "build", "out", ".next", ".nuxt",
    ".idea", ".vscode", ".vs",
    "coverage", ".coverage", "htmlcov",
}

IGNORE_FILES = {
    ".DS_Store", "Thumbs.db", "desktop.ini",
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "poetry.lock", "Pipfile.lock",
}

MAX_FILE_BYTES   = 600_000   # ~586 KB per file
MAX_TOTAL_CHARS  = 600_000   # total context per prompt (~150k tokens)
MAX_FOLDER_FILES = 60
MAX_SEARCH_RESULTS = 50
MAX_GLOB_RESULTS = 200
MAX_IMAGE_BYTES = 8_000_000  # 8 MB per image (claude.ai typical cap)
MAX_ARCHIVE_FILE_BYTES = 50_000_000   # per-file limit when zipping a project
MAX_ARCHIVE_TOTAL_BYTES = 200_000_000 # total uncompressed zip size cap


# ═══════════════════════════════════════════════════════════
#  TOOL: list_dir
# ═══════════════════════════════════════════════════════════

def list_dir(path: str, base_dir: str = ".") -> dict:
    """
    List the contents of a directory.

    Returns:
        {
          "ok":      bool,
          "path":    str,        absolute path listed
          "entries": [           sorted: dirs first, then files
            {
              "name":  str,
              "type":  "dir" | "file",
              "size":  int,      bytes (0 for dirs)
            }
          ],
          "error":   str | None
        }
    """
    target = _resolve(path, base_dir)
    if not os.path.exists(target):
        return _err_result(f"Path not found: {target}")
    if not os.path.isdir(target):
        return _err_result(f"Not a directory: {target}")

    try:
        raw = list(os.scandir(target))
    except PermissionError:
        return _err_result(f"Permission denied: {target}")

    entries = []
    for e in sorted(raw, key=lambda x: (not x.is_dir(), x.name.lower())):
        try:
            size = e.stat().st_size if e.is_file() else 0
        except OSError:
            size = 0
        entries.append({
            "name": e.name,
            "type": "dir" if e.is_dir() else "file",
            "size": size,
        })

    return {"ok": True, "path": target, "entries": entries, "error": None}


def format_dir_listing(result: dict) -> str:
    """Format a list_dir result as readable text for Claude."""
    if not result["ok"]:
        return f"Error: {result['error']}"
    lines = [f"Contents of {result['path']}:", ""]
    for e in result["entries"]:
        if e["type"] == "dir":
            lines.append(f"  {e['name']}/")
        else:
            size_str = _fmt_size(e["size"])
            lines.append(f"  {e['name']}  ({size_str})")
    lines.append(f"\n{len(result['entries'])} items")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════
#  TOOL: read_file
# ═══════════════════════════════════════════════════════════

def read_file(path: str, base_dir: str = ".") -> dict:
    """
    Read a single file from disk.

    Returns:
        {
          "ok":      bool,
          "path":    str,
          "relpath": str,
          "ext":     str,
          "size":    int,
          "content": str,
          "error":   str | None
        }
    """
    target = _resolve(path, base_dir)
    try:
        relpath = os.path.relpath(target, base_dir)
    except ValueError:
        relpath = target

    result = {
        "ok":      False,
        "path":    target,
        "relpath": relpath,
        "ext":     Path(target).suffix.lower(),
        "size":    0,
        "content": "",
        "error":   None,
    }

    if not os.path.exists(target):
        result["error"] = f"File not found: {target}"
        return result
    if not os.path.isfile(target):
        result["error"] = f"Not a file: {target}"
        return result

    size = os.path.getsize(target)
    result["size"] = size

    if size > MAX_FILE_BYTES:
        result["error"] = (
            f"File too large ({_fmt_size(size)}). "
            f"Max is {_fmt_size(MAX_FILE_BYTES)}."
        )
        return result

    if not _is_text_file(target):
        result["error"] = (
            f"Cannot read '{result['relpath']}' (this model does not support "
            f"image/binary input). Supported text types: {', '.join(sorted(TEXT_EXTENSIONS))}"
        )
        return result

    try:
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            result["content"] = f.read()
        result["ok"] = True
    except Exception as exc:
        result["error"] = f"Read error: {exc}"

    return result


# ═══════════════════════════════════════════════════════════
#  TOOL: write_file
# ═══════════════════════════════════════════════════════════

def write_file(path: str, content: str, base_dir: str = ".") -> dict:
    """
    Write content to a file, creating parent directories as needed.

    Returns:
        {"ok": bool, "path": str, "created": bool, "error": str | None}
    """
    target  = _resolve(path, base_dir)
    created = not os.path.exists(target)
    try:
        os.makedirs(os.path.dirname(target) or base_dir, exist_ok=True)
        with open(target, "w", encoding="utf-8") as f:
            f.write(content)
        return {"ok": True, "path": target, "created": created, "error": None}
    except Exception as exc:
        return {"ok": False, "path": target, "created": False, "error": str(exc)}


# ═══════════════════════════════════════════════════════════
#  TOOL: edit_file  (exact string replace)
# ═══════════════════════════════════════════════════════════

def edit_file(path: str, old_string: str, new_string: str, base_dir: str = ".") -> dict:
    """Replace the first exact occurrence of old_string in a file."""
    target = _resolve(path, base_dir)
    if not os.path.isfile(target):
        return {"ok": False, "path": target, "error": f"File not found: {target}"}
    try:
        with open(target, "r", encoding="utf-8", errors="replace") as f:
            original = f.read()
    except Exception as exc:
        return {"ok": False, "path": target, "error": str(exc)}
    if old_string not in original:
        return {"ok": False, "path": target, "error": "old_string not found in file"}
    count = original.count(old_string)
    updated = original.replace(old_string, new_string, 1)
    try:
        with open(target, "w", encoding="utf-8") as f:
            f.write(updated)
        return {
            "ok": True, "path": target, "error": None,
            "replacements": 1, "occurrences": count,
        }
    except Exception as exc:
        return {"ok": False, "path": target, "error": str(exc)}


# ═══════════════════════════════════════════════════════════
#  TOOL: glob_files
# ═══════════════════════════════════════════════════════════

def glob_files(pattern: str, path: str = ".", base_dir: str = ".") -> dict:
    """Find files matching a glob pattern (e.g. **/*.py) under path."""
    target = _resolve(path, base_dir)
    if not os.path.isdir(target):
        return {"ok": False, "pattern": pattern, "matches": [],
                "error": f"Not a directory: {target}"}
    matches = []
    for root, dirs, files in os.walk(target):
        dirs[:] = sorted(d for d in dirs if d not in IGNORE_DIRS)
        rel_root = os.path.relpath(root, target)
        for fname in sorted(files):
            if fname in IGNORE_FILES:
                continue
            rel = fname if rel_root == "." else os.path.join(rel_root, fname).replace("\\", "/")
            if fnmatch.fnmatch(rel, pattern) or fnmatch.fnmatch(fname, pattern):
                matches.append(rel)
                if len(matches) >= MAX_GLOB_RESULTS:
                    return {
                        "ok": True, "pattern": pattern, "matches": matches,
                        "truncated": True, "error": None,
                    }
    return {"ok": True, "pattern": pattern, "matches": matches,
            "truncated": False, "error": None}


def format_glob_results(result: dict) -> str:
    if not result["ok"]:
        return f"Error: {result['error']}"
    if not result["matches"]:
        return f"No files matching '{result['pattern']}'"
    lines = [f"Files matching '{result['pattern']}':"]
    lines.extend(f"  {m}" for m in result["matches"])
    if result.get("truncated"):
        lines.append(f"  ... (truncated at {MAX_GLOB_RESULTS})")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════
#  IMAGES
# ═══════════════════════════════════════════════════════════

def is_image_path(path: str) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTENSIONS


def image_mime(path: str) -> str:
    return IMAGE_MIME.get(Path(path).suffix.lower(), "application/octet-stream")


def describe_image(path: str, base_dir: str = ".") -> dict:
    """Stat an image file for upload. Does not read binary into the prompt."""
    target = _resolve(path, base_dir)
    try:
        relpath = os.path.relpath(target, base_dir)
    except ValueError:
        relpath = target
    if not os.path.isfile(target):
        return {"ok": False, "path": target, "relpath": relpath,
                "error": f"Image not found: {target}"}
    size = os.path.getsize(target)
    if size > MAX_IMAGE_BYTES:
        return {"ok": False, "path": target, "relpath": relpath,
                "error": f"Image too large ({_fmt_size(size)}; max {_fmt_size(MAX_IMAGE_BYTES)})"}
    if not is_image_path(target):
        return {"ok": False, "path": target, "relpath": relpath,
                "error": f"Not a supported image: {relpath}"}
    return {
        "ok": True, "path": target, "relpath": relpath,
        "size": size, "mime": image_mime(target), "error": None,
    }


def load_claude_md(base_dir: str = ".") -> str:
    for name in ("CLAUDEX.md", "CLAUDE.md", "claudex.md", "AGENTS.md"):
        p = os.path.join(base_dir, name)
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8", errors="replace") as f:
                    text = f.read()
                if len(text) > 40_000:
                    text = text[:40_000] + "\n[... truncated]"
                return f"### Project instructions ({name})\n{text}\n### End instructions\n"
            except OSError:
                continue
    return ""


# ═══════════════════════════════════════════════════════════
#  TOOL: search_files
# ═══════════════════════════════════════════════════════════

def search_files(pattern: str, path: str = ".", base_dir: str = ".") -> dict:
    """
    Search for a regex/text pattern across all text files in a directory.

    Returns:
        {
          "ok":      bool,
          "pattern": str,
          "matches": [
            {"file": str, "line": int, "text": str}
          ],
          "truncated": bool,
          "error":   str | None
        }
    """
    target = _resolve(path, base_dir)
    if not os.path.isdir(target):
        return _err_result(f"Not a directory: {target}", extra={"pattern": pattern, "matches": [], "truncated": False})

    try:
        regex = re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        return _err_result(f"Invalid pattern '{pattern}': {e}", extra={"pattern": pattern, "matches": [], "truncated": False})

    matches   = []
    truncated = False

    for root, dirs, files in os.walk(target):
        dirs[:] = sorted(d for d in dirs if d not in IGNORE_DIRS)
        for fname in sorted(files):
            if fname in IGNORE_FILES:
                continue
            ext = Path(fname).suffix.lower()
            if ext not in TEXT_EXTENSIONS and fname.lower() not in TEXT_EXTENSIONS:
                continue
            fpath = os.path.join(root, fname)
            try:
                with open(fpath, "r", encoding="utf-8", errors="replace") as f:
                    for lineno, line in enumerate(f, 1):
                        if regex.search(line):
                            rel = os.path.relpath(fpath, target)
                            matches.append({
                                "file": rel,
                                "line": lineno,
                                "text": line.rstrip(),
                            })
                            if len(matches) >= MAX_SEARCH_RESULTS:
                                truncated = True
                                break
            except OSError:
                continue
            if truncated:
                break
        if truncated:
            break

    return {
        "ok":       True,
        "pattern":  pattern,
        "matches":  matches,
        "truncated": truncated,
        "error":    None,
    }


def format_search_results(result: dict) -> str:
    """Format search results as readable text for Claude."""
    if not result["ok"]:
        return f"Error: {result['error']}"
    if not result["matches"]:
        return f"No matches found for '{result['pattern']}'"
    lines = [f"Search results for '{result['pattern']}':"]
    for m in result["matches"]:
        lines.append(f"  {m['file']}:{m['line']}: {m['text']}")
    if result["truncated"]:
        lines.append(f"  ... (truncated at {MAX_SEARCH_RESULTS} matches)")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════
#  TOOL: delete_file
# ═══════════════════════════════════════════════════════════

def delete_file(path: str, base_dir: str = ".") -> dict:
    """
    Delete a file from disk.

    Returns:
        {"ok": bool, "path": str, "error": str | None}
    """
    target = _resolve(path, base_dir)
    if not os.path.exists(target):
        return {"ok": False, "path": target, "error": f"File not found: {target}"}
    if os.path.isdir(target):
        return {"ok": False, "path": target, "error": f"Is a directory (use shell to remove dirs): {target}"}
    try:
        os.remove(target)
        return {"ok": True, "path": target, "error": None}
    except Exception as exc:
        return {"ok": False, "path": target, "error": str(exc)}


# ═══════════════════════════════════════════════════════════
#  TOOL: move_file
# ═══════════════════════════════════════════════════════════

def move_file(src: str, dst: str, base_dir: str = ".") -> dict:
    """
    Move or rename a file.

    Returns:
        {"ok": bool, "src": str, "dst": str, "error": str | None}
    """
    src_abs = _resolve(src, base_dir)
    dst_abs = _resolve(dst, base_dir)
    if not os.path.exists(src_abs):
        return {"ok": False, "src": src_abs, "dst": dst_abs,
                "error": f"Source not found: {src_abs}"}
    try:
        os.makedirs(os.path.dirname(dst_abs) or base_dir, exist_ok=True)
        shutil.move(src_abs, dst_abs)
        return {"ok": True, "src": src_abs, "dst": dst_abs, "error": None}
    except Exception as exc:
        return {"ok": False, "src": src_abs, "dst": dst_abs, "error": str(exc)}


# ═══════════════════════════════════════════════════════════
#  CONTEXT HELPERS  (used by client for manual staging)
# ═══════════════════════════════════════════════════════════

def read_folder(path: str, base_dir: str = ".", extensions: set = None,
                max_files: int = MAX_FOLDER_FILES) -> list:
    """Walk a directory and read all text files. Returns list of read_file dicts."""
    abs_path = _resolve(path, base_dir)
    if not os.path.exists(abs_path):
        return [_mk_err_entry(path, f"Directory not found: {abs_path}")]
    if not os.path.isdir(abs_path):
        return [_mk_err_entry(path, f"Not a directory: {abs_path}")]

    exts      = extensions if extensions is not None else TEXT_EXTENSIONS
    collected = []

    for root, dirs, files in os.walk(abs_path):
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
                collected.append(_mk_err_entry(
                    f"[>{max_files} files]", "truncated", kind="truncated"
                ))
                return collected
    return collected


def create_project_zip(work_dir: str) -> dict:
    """Create a zip archive of a project folder for claude.ai code execution.

    Returns {"ok", "path", "name", "file_count", "total_bytes", "names",
             "skipped", "error"}.
    Ignored directories/files and symlinks escaping the project are skipped.
    """
    root = os.path.realpath(work_dir)
    if not os.path.isdir(root):
        return {
            "ok": False, "path": None, "name": None, "file_count": 0,
            "total_bytes": 0, "names": [], "skipped": [],
            "error": f"Not a directory: {work_dir}",
        }
    base_name = os.path.basename(root.rstrip(os.sep)) or "project"
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", base_name).strip("-") or "project"
    zip_name = f"{safe_name}.zip"
    fd, archive_path = tempfile.mkstemp(prefix=f"claudex-{safe_name}-", suffix=".zip")
    os.close(fd)
    file_count = 0
    total_bytes = 0
    collected_names = []
    skipped = []
    try:
        with zipfile.ZipFile(archive_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for cur, dirs, names in os.walk(root):
                dirs[:] = sorted(
                    d for d in dirs
                    if d not in IGNORE_DIRS and not d.endswith(".egg-info")
                )
                for fname in sorted(names):
                    if fname in IGNORE_FILES:
                        continue
                    fpath = os.path.join(cur, fname)
                    target = os.path.realpath(fpath)
                    try:
                        if os.path.commonpath([root, target]) != root:
                            skipped.append({
                                "relpath": os.path.relpath(fpath, root).replace(os.sep, "/"),
                                "reason": "outside project",
                            })
                            continue
                    except ValueError:
                        continue
                    if not os.path.isfile(target):
                        continue
                    arcname = os.path.relpath(fpath, root).replace(os.sep, "/")
                    size = os.path.getsize(target)
                    if size > MAX_ARCHIVE_FILE_BYTES:
                        skipped.append({"relpath": arcname, "reason": "too large"})
                        continue
                    if total_bytes + size > MAX_ARCHIVE_TOTAL_BYTES:
                        skipped.append({"relpath": arcname, "reason": "archive size limit reached"})
                        continue
                    zf.write(target, arcname)
                    collected_names.append(arcname)
                    file_count += 1
                    total_bytes += size
        if file_count == 0:
            raise ValueError("no files to include")
    except Exception as exc:
        try:
            os.unlink(archive_path)
        except OSError:
            pass
        return {
            "ok": False, "path": None, "name": zip_name, "file_count": 0,
            "total_bytes": 0, "names": [], "skipped": skipped, "error": str(exc),
        }
    return {
        "ok": True, "path": archive_path, "name": zip_name,
        "file_count": file_count, "total_bytes": total_bytes,
        "names": collected_names, "skipped": skipped, "error": None,
    }


def build_context_block(files: list, label: str = "") -> str:
    """Format a list of file dicts into a === FILE: === prompt block."""
    parts = []
    total = 0
    for f in files:
        if f.get("error") == "truncated":
            parts.append(f"\n[Note: folder truncated — {f['relpath']}]")
            continue
        if f.get("error"):
            parts.append(f"\n[Could not load {f['relpath']}: {f['error']}]")
            continue
        header = f"\n=== FILE: {f['relpath']} ===\n"
        lang   = _ext_to_lang(f["ext"])
        body   = f"```{lang}\n{f['content']}\n```"
        block  = header + body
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


_AT_RE = re.compile(r'@(?:"([^"]+)"|\'([^\']+)\'|([^\s,;]+))')

def parse_at_mentions(prompt: str, base_dir: str = ".") -> tuple:
    """Resolve @path mentions. Returns (clean_prompt, context_block, image_paths)."""
    matches = _AT_RE.findall(prompt)
    if not matches:
        return prompt, "", []
    files = []
    images = []
    seen  = set()
    for groups in matches:
        raw  = groups[0] or groups[1] or groups[2]
        norm = _resolve(os.path.expanduser(raw), base_dir)
        if norm in seen:
            continue
        seen.add(norm)
        if os.path.isdir(norm):
            files.extend(read_folder(norm, base_dir=base_dir))
        elif os.path.isfile(norm) and is_image_path(norm):
            images.append(norm)
        elif os.path.isfile(norm):
            files.append(read_file(norm, base_dir=base_dir))
        else:
            files.append(_mk_err_entry(raw, f"Path not found: {norm}"))
    clean   = _AT_RE.sub("", prompt).strip()
    clean   = re.sub(r"  +", " ", clean)
    context = build_context_block(files)
    return clean, context, images


# Code block extraction (kept for /save command)
_FENCE_RE    = re.compile(r"```(\w*)\n(.*?)```", re.DOTALL)
_FILE_HDR_RE = re.compile(r"===\s*FILE:\s*(.+?)\s*===")
_HINT_RE     = re.compile(
    r'(?:file[:\s]+|`|#\s*|\*\*)([\\w./\\\\-]+\\.[a-zA-Z0-9]{1,10})(?:`|\\*\\*)?',
    re.IGNORECASE,
)

def extract_code_blocks(response: str) -> list:
    blocks = []
    lines  = response.split("\n")
    for idx, m in enumerate(_FENCE_RE.finditer(response)):
        lang       = m.group(1).strip().lower()
        content    = m.group(2)
        start_line = response[: m.start()].count("\n")
        prev1      = lines[start_line - 1].strip() if start_line > 0 else ""
        prev2      = lines[start_line - 2].strip() if start_line > 1 else ""
        filename   = None
        source     = "auto"
        for candidate in (prev1, prev2):
            hm = _FILE_HDR_RE.search(candidate)
            if hm:
                filename = hm.group(1).strip()
                source   = "header"
                break
        if not filename:
            for candidate in (prev1, prev2):
                hm = _HINT_RE.search(candidate)
                if hm:
                    filename = hm.group(1).strip()
                    source   = "hint"
                    break
        if not filename:
            filename = _auto_filename(idx + 1, lang)
            source   = "auto"
        blocks.append({"index": idx+1, "lang": lang, "content": content,
                        "filename": filename, "source": source})
    return blocks


def write_files(blocks: list, base_dir: str = ".", confirm: bool = True) -> list:
    """Write extracted code blocks to disk with per-file confirmation."""
    if not blocks:
        return []
    written = []
    for b in blocks:
        dest   = _resolve(b["filename"], base_dir)
        action = "overwrite" if os.path.exists(dest) else "create"
        lines  = b["content"].count("\n") + 1
        print(f"\n  [{b['index']}] {action}: {dest}  ({lines} lines, {b['lang'] or '?'})"
              f"  [via: {b['source']}]")
        if confirm:
            choice = input("      Write? [y/N/rename] ").strip().lower()
            if choice == "rename":
                new_name = input("      New path: ").strip()
                if new_name:
                    dest = _resolve(new_name, base_dir)
            elif choice != "y":
                print("      Skipped.")
                continue
        result = write_file(dest, b["content"], base_dir="/")  # already absolute
        if result["ok"]:
            print(f"      ✓ Written: {dest}")
            written.append(dest)
        else:
            print(f"      ✗ Failed: {result['error']}")
    return written


def format_file_summary(files: list) -> str:
    lines = []
    for f in files:
        if f.get("error") == "truncated":
            lines.append(f"    [!] {f.get('relpath','?')}")
        elif f.get("error"):
            lines.append(f"    [!] {f.get('relpath','?')}: {f['error']}")
        else:
            lines.append(f"    {f['relpath']}  ({f['size']/1024:.1f} KB)")
    return "\n".join(lines)


# ═══════════════════════════════════════════════════════════
#  INTERNAL HELPERS
# ═══════════════════════════════════════════════════════════

def _is_text_file(path: str) -> bool:
    ext = Path(path).suffix.lower()
    if ext in TEXT_EXTENSIONS:
        return True
    if ext in BINARY_EXTENSIONS:
        return False
    if not ext:
        return True
    return True


def _resolve(path: str, base_dir: str) -> str:
    """Resolve a path against base_dir, expanding ~ and normalizing."""
    path = os.path.expanduser(path)
    if os.path.isabs(path):
        return os.path.normpath(path)
    return os.path.normpath(os.path.join(base_dir, path))


def _err_result(msg: str, extra: dict = None) -> dict:
    base = {"ok": False, "error": msg}
    if extra:
        base.update(extra)
    return base


def _mk_err_entry(relpath: str, msg: str, kind: str = "error") -> dict:
    return {"ok": False, "path": "", "relpath": relpath, "ext": "",
            "size": 0, "content": "", "error": kind if kind == "truncated" else msg}


def _fmt_size(n: int) -> str:
    if n >= 1_048_576:
        return f"{n/1_048_576:.1f} MB"
    if n >= 1024:
        return f"{n/1024:.1f} KB"
    return f"{n} B"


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
        ".graphql": "graphql",
    }.get(ext, "")


def _auto_filename(index: int, lang: str) -> str:
    ext = {
        "python": ".py", "javascript": ".js", "typescript": ".ts",
        "jsx": ".jsx", "tsx": ".tsx", "java": ".java", "kotlin": ".kt",
        "go": ".go", "rust": ".rs", "c": ".c", "cpp": ".cpp",
        "csharp": ".cs", "ruby": ".rb", "php": ".php", "html": ".html",
        "css": ".css", "scss": ".scss", "json": ".json", "yaml": ".yaml",
        "toml": ".toml", "markdown": ".md", "sql": ".sql",
        "bash": ".sh", "shell": ".sh", "powershell": ".ps1", "xml": ".xml",
    }.get(lang, ".txt")
    return f"snippet_{index}{ext}"
