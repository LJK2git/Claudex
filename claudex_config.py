"""Settings and multi-account credential storage for Claudex.

Everything is stored per-user, outside the repository:

  settings:  ~/.config/claudex/settings.json
  accounts:  ~/.local/share/claudex/accounts.json

On Windows settings use %APPDATA%\\claudex and accounts use
%LOCALAPPDATA%\\claudex.  Override with CLAUDEX_CONFIG_DIR / CLAUDEX_DATA_DIR.
"""

from __future__ import annotations

import json
import os
import re
import sys

DEFAULT_SETTINGS = {
    "auto_fetch_browser": False,
    "default_account": None,
    "default_model": "sonnet",
    "stealth": False,
    "auto_mode": False,
    "project_mode": True,
    "project_zip": True,
    "reasoning": True,
    "reasoning_effort": "high",
    "request_timeout": 1200,
}

EFFORT_LEVELS = ("low", "medium", "high", "max")

SETTING_DESCRIPTIONS = {
    "auto_fetch_browser": "launch Chrome + CDP to grab cookies when no session is saved",
    "default_account": "account name used when --account is not passed",
    "default_model": "model alias/name used when --model is not passed",
    "stealth": "delete Claudex-created conversations after project prompts/on exit (off by default)",
    "auto_mode": "manual (false) asks before writes/commands; auto (true) runs them without asking",
    "project_mode": "send whole project folder and write only the changed files Claude returns",
    "project_zip": "upload the project as a zip archive for code execution instead of inline text",
    "reasoning": "enable extended thinking (thinking_mode auto) by default",
    "reasoning_effort": "thinking effort: low | medium | high | max",
    "request_timeout": "HTTP response timeout in seconds (30-3600)",
}


# ── Paths ────────────────────────────────────────────────

def _env_dir(name: str) -> str | None:
    value = os.environ.get(name)
    if value:
        return os.path.abspath(os.path.expanduser(value))
    return None


def config_dir() -> str:
    override = _env_dir("CLAUDEX_CONFIG_DIR")
    if override:
        return override
    if sys.platform == "win32":
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
        return os.path.join(base, "claudex")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(
        os.path.expanduser("~"), ".config"
    )
    return os.path.join(base, "claudex")


def data_dir() -> str:
    override = _env_dir("CLAUDEX_DATA_DIR")
    if override:
        return override
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get(
            "APPDATA", os.path.expanduser("~")
        )
        return os.path.join(base, "claudex")
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "share"
    )
    return os.path.join(base, "claudex")


def settings_path() -> str:
    return os.path.join(config_dir(), "settings.json")


def accounts_path() -> str:
    return os.path.join(data_dir(), "accounts.json")


def chrome_profile_dir() -> str:
    return os.path.join(data_dir(), "chrome_profile")


# ── Private file helpers ─────────────────────────────────

def ensure_private_dir(path: str) -> None:
    os.makedirs(path, exist_ok=True)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass


def _write_private(path: str, text: str) -> None:
    ensure_private_dir(os.path.dirname(path))
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _read_json(path: str):
    with open(path, encoding="utf-8-sig") as fh:
        return json.load(fh)


# ── Settings ─────────────────────────────────────────────

def coerce_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        v = value.strip().lower()
        if v in ("1", "true", "yes", "on", "y"):
            return True
        if v in ("0", "false", "no", "off", "n"):
            return False
    raise ValueError(f"Expected true/false, got {value!r}")


def coerce_timeout(value) -> int:
    if isinstance(value, bool):
        raise ValueError("Expected timeout in seconds (30-3600)")
    try:
        seconds = int(float(value))
    except (TypeError, ValueError):
        raise ValueError("Expected timeout in seconds (30-3600)")
    if not 30 <= seconds <= 3600:
        raise ValueError("Expected timeout in seconds (30-3600)")
    return seconds


def normalize_settings(data) -> tuple[dict, list[str]]:
    result = dict(data) if isinstance(data, dict) else {}
    # Old setting; auto_mode now controls both edits and code-block writes.
    result.pop("auto_write", None)
    issues: list[str] = []
    for key, default in DEFAULT_SETTINGS.items():
        if key not in result:
            result[key] = default
            continue
        value = result[key]
        if isinstance(default, bool):
            try:
                result[key] = coerce_bool(value)
            except ValueError:
                issues.append(f"{key}: {value!r} is not true/false; using {default}")
                result[key] = default
        elif key == "default_account":
            if value is None:
                result[key] = None
            elif isinstance(value, str):
                value = value.strip()
                result[key] = value or None
            else:
                issues.append(f"{key}: expected account name or null; ignoring")
                result[key] = None
        elif key == "reasoning_effort":
            text = str(value).strip().lower() if value is not None else ""
            if text in EFFORT_LEVELS:
                result[key] = text
            else:
                issues.append(
                    f"{key}: expected one of {', '.join(EFFORT_LEVELS)}; using {default}"
                )
                result[key] = default
        elif key == "request_timeout":
            try:
                result[key] = coerce_timeout(value)
            except ValueError:
                issues.append(
                    f"{key}: expected seconds between 30 and 3600; using {default}"
                )
                result[key] = default
        elif isinstance(default, str):
            if isinstance(value, str) and value.strip():
                result[key] = value.strip()
            else:
                issues.append(f"{key}: expected non-empty string; using {default}")
                result[key] = default
    return result, issues


def load_settings(create: bool = False) -> dict:
    path = settings_path()
    if not os.path.exists(path):
        settings = dict(DEFAULT_SETTINGS)
        if create:
            try:
                save_settings(settings)
            except OSError as exc:
                sys.stderr.write(f"[!] Could not create settings file {path}: {exc}\n")
        return settings
    try:
        raw = _read_json(path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        sys.stderr.write(
            f"[!] Could not read settings {path}: {exc}; using defaults\n"
        )
        return dict(DEFAULT_SETTINGS)
    settings, issues = normalize_settings(raw)
    for issue in issues:
        sys.stderr.write(f"[!] Settings: {issue}\n")
    if raw != settings:
        try:
            save_settings(settings)
        except OSError:
            pass
    return settings


def save_settings(settings: dict) -> dict:
    normalized, _ = normalize_settings(settings)
    path = settings_path()
    _write_private(path, json.dumps(normalized, indent=2, ensure_ascii=False) + "\n")
    return normalized


def set_setting(key: str, value) -> object:
    if key not in DEFAULT_SETTINGS:
        valid = ", ".join(DEFAULT_SETTINGS)
        raise KeyError(f"Unknown setting '{key}'. Valid settings: {valid}")
    settings = load_settings(create=True)
    default = DEFAULT_SETTINGS[key]
    if isinstance(default, bool):
        settings[key] = coerce_bool(value)
    elif key == "default_account":
        if value is None:
            settings[key] = None
        else:
            text = str(value).strip()
            settings[key] = text or None
    elif key == "reasoning_effort":
        text = str(value).strip().lower()
        if text not in EFFORT_LEVELS:
            raise ValueError(
                f"Setting '{key}' must be one of: {', '.join(EFFORT_LEVELS)}"
            )
        settings[key] = text
    elif key == "request_timeout":
        try:
            settings[key] = coerce_timeout(value)
        except ValueError as exc:
            raise ValueError(f"Setting '{key}': {exc}")
    else:
        text = str(value).strip()
        if not text:
            raise ValueError(f"Setting '{key}' cannot be empty")
        settings[key] = text
    save_settings(settings)
    return settings[key]


# ── Cookie parsing ───────────────────────────────────────

_RECORD_RE = re.compile(r'(?P<name>[^"\n]*?)[ \t]*"(?P<cookie>[^"]+)"')
_NAME_TRIM = ",;:= \t\r\n"


def parse_cookie_header(raw: str) -> dict:
    cookies: dict[str, str] = {}
    for part in str(raw or "").split(";"):
        part = part.strip()
        if "=" not in part:
            continue
        key, val = part.split("=", 1)
        key = key.strip()
        if key:
            cookies[key] = val.strip()
    return cookies


def session_key_from_cookies(cookies: dict) -> str:
    return cookies.get("sessionKey") or cookies.get("sessionKeyV3") or ""


def parse_cookie_records(text: str) -> list[tuple[str, str]]:
    """Parse Name "cookie; header; ..." records.

    Records may be newline-separated or comma-separated (the format copied
    from account cookie dumps).  Each record is ``Name "cookie header"``.
    """
    records: list[tuple[str, str]] = []
    for match in _RECORD_RE.finditer(text or ""):
        name = match.group("name").strip().strip(_NAME_TRIM).strip()
        cookie = re.sub(r"\s+", " ", match.group("cookie")).strip()
        if name and cookie:
            records.append((name, cookie))
    return records


# ── Accounts ─────────────────────────────────────────────

def normalize_account_record(name: str, record) -> dict | None:
    if not isinstance(record, dict):
        return None
    raw_cookies = record.get("cookies")
    cookies = {}
    if isinstance(raw_cookies, dict):
        for key, value in raw_cookies.items():
            if key is None:
                continue
            cookies[str(key)] = "" if value is None else str(value)
    session_key = (
        record.get("session_key")
        or session_key_from_cookies(cookies)
    )
    if not session_key:
        return None
    session_key = str(session_key)
    org_id = record.get("org_id") or cookies.get("lastActiveOrg") or None
    org_id = str(org_id) if org_id else None
    cookies.setdefault("sessionKey", session_key)
    if org_id:
        cookies.setdefault("lastActiveOrg", org_id)
    conv_id = record.get("conv_id")
    out = {
        "name": name,
        "org_id": org_id,
        "conv_id": str(conv_id) if conv_id else None,
        "session_key": session_key,
        "cookies": cookies,
    }
    if record.get("updated_at"):
        out["updated_at"] = record["updated_at"]
    return out


def load_accounts() -> dict:
    path = accounts_path()
    if not os.path.exists(path):
        return {}
    try:
        raw = _read_json(path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        sys.stderr.write(f"[!] Could not read accounts {path}: {exc}\n")
        return {}
    if not isinstance(raw, dict):
        return {}
    entries = raw.get("accounts", raw)
    if not isinstance(entries, dict):
        return {}
    accounts = {}
    for name, record in entries.items():
        normalized = normalize_account_record(str(name), record)
        if normalized:
            accounts[str(name)] = normalized
    return accounts


def save_accounts(accounts: dict) -> None:
    payload = {"version": 1, "accounts": accounts}
    _write_private(
        accounts_path(),
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
    )


def resolve_account_name(name: str | None, accounts: dict) -> str | None:
    if not name:
        return None
    if name in accounts:
        return name
    matches = [key for key in accounts if key.lower() == name.lower()]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        raise KeyError(
            f"Ambiguous account '{name}': matches {', '.join(matches)}"
        )
    return None
