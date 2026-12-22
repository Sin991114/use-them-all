#!/usr/bin/env python3
"""Collect local, non-interactive signals about the user's Google AI perks.

Prints one JSON object on stdout. Never prints secrets: API keys are reported
only as present or absent (plus an HTTP status when --check-api-key is given).

Every probe is best-effort. A failure is reported as
{"available": false, "reason": "..."} and never stops the other probes.

Standard library only. Python 3.8+.
"""

import argparse
import datetime as _dt
import http.client
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request

DEFAULT_LEDGER = os.path.join("~", ".gemini", "use-them-all", "perks-ledger.md")
LEGACY_LEDGER = os.path.join("~", ".gemini", "google-ai-pilot", "perks-ledger.md")
GEMINI_MODELS_URL = "https://generativelanguage.googleapis.com/v1beta/models?pageSize=1"
API_KEY_ENV_VARS = ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_API_KEY")
SECRET_ENV_VARS = API_KEY_ENV_VARS + (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "HF_TOKEN",
    "HUGGING_FACE_HUB_TOKEN",
    "WANDB_API_KEY",
)
NON_SECRET_PLACEHOLDERS = {
    "changeme",
    "change_me",
    "disabled",
    "example_api_key",
    "none",
    "not-configured",
    "not_configured",
    "not-set-yet",
    "null",
    "placeholder",
    "redacted",
    "todo",
    "unconfigured",
    "unknown",
    "unset",
    "your-api-key",
    "your_api_key",
    "your_api_key_here",
}
ACCOUNT_ID_RE = re.compile(r"\A[A-Za-z0-9_][A-Za-z0-9._%+@:-]{0,253}\Z")
GMAIL_MAX_OUTPUT_CHARS = 2000
GMAIL_FALLBACK_QUERIES = (
    (
        "plan_billing",
        "from:(payments-noreply@google.com OR googleplay-noreply@google.com OR googleone-noreply@google.com) "
        "((Google One) OR (Google AI) OR (Gemini Advanced))",
    ),
    (
        "family_group",
        "from:(family-noreply@google.com OR families-noreply@google.com) OR (from:googleone-noreply@google.com family)",
    ),
    (
        "perks_activation",
        "from:(google.com OR youtube.com) ((Google Developer Program) OR (AI Studio) OR (Google Cloud) OR (YouTube Premium))",
    ),
)

_GDRIVE_RATE_LIMIT_RE = re.compile(
    r"(?:RATE_LIMIT_EXCEEDED|userRateLimitExceeded|rateLimitExceeded|"
    r"dailyLimitExceeded|Quota exceeded for quota (?:metric|group)|"
    r"(?:user[- ])?rate[- ]limit exceeded|\bRESOURCE_EXHAUSTED\b|"
    r"\bError 429\b|\bHTTP 429\b|Too Many Requests)",
    re.I,
)
_GDRIVE_AUTH_ERROR_RE = re.compile(
    r"(?:needs authentication|no credentials found|gdrive auth login|"
    r"\binvalid_grant\b|token has been expired or revoked|"
    r"\bError 401\b|\bUNAUTHENTICATED\b)",
    re.I,
)
_GMAIL_AUTH_ERROR_RE = re.compile(
    r"(?:needs authentication|no credentials found|gmail auth login|"
    r"\binvalid_grant\b|token has been expired or revoked|"
    r"\bError 401\b|\bUNAUTHENTICATED\b)",
    re.I,
)
_GMAIL_STDOUT_AUTH_ONLY_RE = re.compile(
    r"^(?:error:\s*)?(?:gmail(?:\s+plugin)?\s+)?(?:needs authentication|no credentials found:\s*run gmail auth login)\b",
    re.I,
)
_GMAIL_SCOPE_ERROR_RE = re.compile(
    r"(?:insufficient authentication scopes|insufficientPermissions|"
    r"Insufficient Permission|ACCESS_TOKEN_SCOPE_INSUFFICIENT|"
    r"PERMISSION_DENIED|missing permission|missing scope|"
    r"violates the current security policy)",
    re.I,
)
_SECRET_PATTERNS = (
    re.compile(r"(?<![0-9A-Za-z])AIza[0-9A-Za-z_-]{30,}"),
    re.compile(r"(?<![0-9A-Za-z])ya29\.[0-9A-Za-z._-]{16,}"),
    re.compile(r"(?<![0-9A-Za-z/])1//0[0-9A-Za-z_-]{30,}"),
    re.compile(r"(?<![0-9A-Za-z])GOCSPX-[0-9A-Za-z_-]{16,}"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?<![0-9A-Za-z])(?:gh[pousr]_[0-9A-Za-z]{30,}|github_pat_[0-9A-Za-z_]{20,})"),
    re.compile(r"(?<![0-9A-Za-z])hf_[A-Za-z0-9]{30,}"),
    re.compile(r"(?<![0-9A-Z])(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])"),
    re.compile(r"(?<![0-9A-Za-z])xox[baprs]-[0-9A-Za-z-]{20,}"),
    re.compile(r"(?<![0-9A-Za-z])sk-(?:proj-|ant-)?[0-9A-Za-z_-]{20,}"),
    re.compile(r"(?<![0-9A-Za-z_-])eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
    re.compile(r"https?://[^/\s:@]+:[^/\s@]{4,}@"),
)


def _contains_secret(text):
    if not isinstance(text, str) or not text:
        return False
    for var in SECRET_ENV_VARS:
        val = os.environ.get(var, "").strip()
        if len(val) >= 12 and val.lower() not in NON_SECRET_PLACEHOLDERS and val in text:
            return True
    for pat in _SECRET_PATTERNS:
        if pat.search(text):
            return True
    return False


def _redact_secrets(text):
    if not isinstance(text, str) or not text:
        return text
    out = text
    for var in SECRET_ENV_VARS:
        val = os.environ.get(var, "").strip()
        if len(val) >= 12 and val.lower() not in NON_SECRET_PLACEHOLDERS and val in out:
            out = out.replace(val, "<redacted>")
    for pat in _SECRET_PATTERNS:
        out = pat.sub("<redacted>", out)
    return out


def is_valid_account_id(value):
    """Validate an AGY_ACCOUNT identifier (email or safe non-email account slug)."""
    if not isinstance(value, str):
        return False
    if any(ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F for ch in value):
        return False
    s = value.strip(" ")
    if not s or any(ch.isspace() for ch in s):
        return False
    if _contains_secret(s):
        return False
    return bool(ACCOUNT_ID_RE.match(s))


def _unavailable(reason):
    return {"available": False, "reason": reason}


def _home():
    return os.path.expanduser("~")


# --------------------------------------------------------------------------
# Local Google accounts on this machine
# --------------------------------------------------------------------------

def probe_drive_desktop(home=None):
    """Google Drive for desktop mounts one folder per signed-in account."""
    explicit_home = home is not None
    if home is None:
        home = _home()
    root = os.path.join(home, "Library", "CloudStorage")
    if not os.path.isdir(root):
        system = platform.system()
        if system == "Windows":
            local = (os.environ.get("LOCALAPPDATA") if not explicit_home else None) or os.path.join(
                home, "AppData", "Local")
            drivefs = os.path.join(local, "Google", "DriveFS")
            if os.path.isdir(drivefs):
                return _unavailable(
                    "Drive for desktop found on Windows (%s), but mount drive letters do not expose account emails"
                    % drivefs
                )
            return _unavailable("Drive for desktop not found on Windows (no %s)" % drivefs)
        if system == "Linux":
            return _unavailable("Drive for desktop is not available on Linux (no %s)" % root)
        return _unavailable("no %s (Drive for desktop not installed)" % root)
    try:
        entries = os.listdir(root)
    except OSError as e:
        return _unavailable("could not list %s: %s" % (root, e))
    prefix = "GoogleDrive-"
    accounts = sorted(
        name[len(prefix):]
        for name in entries
        if name.startswith(prefix)
        and name[len(prefix):].strip()
        and os.path.isdir(os.path.join(root, name))
    )
    return {"available": True, "accounts": accounts}


def _chrome_local_state_candidates(home, use_env=True):
    system = platform.system()
    if system == "Darwin":
        base = [os.path.join(home, "Library", "Application Support", "Google", "Chrome")]
    elif system == "Windows":
        local = (os.environ.get("LOCALAPPDATA") if use_env else None) or os.path.join(
            home, "AppData", "Local")
        base = [os.path.join(local, "Google", "Chrome", "User Data")]
    else:
        base = [
            os.path.join(home, ".config", "google-chrome"),
            os.path.join(home, ".config", "chromium"),
        ]
    return [os.path.join(b, "Local State") for b in base]


def probe_chrome_profiles(home=None, candidates=None):
    explicit_home = home is not None
    if home is None:
        home = _home()
    if candidates is None:
        candidates = _chrome_local_state_candidates(home, use_env=not explicit_home)
    last_error = None
    found_valid = False
    profiles = []
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                state = json.load(f)
        except (OSError, ValueError) as e:
            last_error = "could not read Chrome Local State: %s" % e
            continue
        if not isinstance(state, dict):
            last_error = "Chrome Local State is not a JSON object"
            continue
        found_valid = True
        profile_obj = state.get("profile")
        cache = profile_obj.get("info_cache") if isinstance(profile_obj, dict) else {}
        if not isinstance(cache, dict):
            cache = {}
        for directory, info in sorted(cache.items()):
            if not isinstance(info, dict):
                continue
            user_name = info.get("user_name")
            name = info.get("name")
            profiles.append({
                "directory": directory,
                "profile_name": name if isinstance(name, str) else None,
                "account": user_name.strip() if isinstance(user_name, str) and user_name.strip() else None,
            })
    if found_valid:
        return {"available": True, "profiles": profiles}
    return _unavailable(last_error or "Chrome Local State not found")


def _command_argv(exe, *args):
    if platform.system() == "Windows" and exe.lower().endswith((".cmd", ".bat")):
        comspec = os.environ.get("COMSPEC") or "cmd.exe"
        # When exe contains spaces and args also contain spaces, `cmd.exe /c` strips the
        # first and last quotes unless prefixed with `call`.
        if " " in exe or "\t" in exe:
            return [comspec, "/d", "/c", "call", exe, *args]
        return [comspec, "/d", "/c", exe, *args]
    return [exe, *args]


def probe_gcloud(timeout=15.0):
    exe = shutil.which("gcloud")
    if not exe:
        return _unavailable("gcloud not on PATH")
    out = {"available": True}
    try:
        r = subprocess.run(
            _command_argv(exe, "auth", "list", "--format=json"),
            capture_output=True, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
        if r.returncode != 0:
            snippet = _redact_secrets(" ".join(((r.stdout or "") + " " + (r.stderr or "")).split()))[:300]
            return _unavailable("gcloud auth list failed (exit %s): %s" % (r.returncode, snippet))
        accounts = json.loads(r.stdout or "[]")
        if not isinstance(accounts, list):
            return _unavailable("gcloud auth list returned non-list JSON")
        out["accounts"] = [
            a["account"].strip() for a in accounts
            if isinstance(a, dict)
            and isinstance(a.get("account"), str)
            and a["account"].strip()
        ]
        out["active_account"] = next(
            (a["account"].strip() for a in accounts
             if isinstance(a, dict)
             and a.get("status") == "ACTIVE"
             and isinstance(a.get("account"), str)
             and a["account"].strip()), None)
    except (subprocess.SubprocessError, OSError, ValueError) as e:
        return _unavailable("gcloud failed: %s" % _redact_secrets(str(e)))
    try:
        r = subprocess.run(
            _command_argv(exe, "config", "get-value", "project"),
            capture_output=True, stdin=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            timeout=timeout,
        )
        proj = (r.stdout or "").strip() if r.returncode == 0 else ""
        out["project"] = proj if proj and proj != "(unset)" else None
    except (subprocess.SubprocessError, OSError):
        out["project"] = None
    return out


# --------------------------------------------------------------------------
# Perk activation signals
# --------------------------------------------------------------------------

def _is_safe_header_token(value):
    return bool(value) and all(0x21 <= ord(ch) <= 0x7E for ch in value)


def _api_key_status(key, timeout):
    if not _is_safe_header_token(key):
        return {
            "http_status": None,
            "valid": False,
            "error": "invalid API key format (whitespace, control, or non-ASCII characters)",
        }
    req = urllib.request.Request(GEMINI_MODELS_URL, headers={"x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return {"http_status": resp.status, "valid": resp.status == 200}
    except urllib.error.HTTPError as e:
        code = e.code
        if getattr(e, "fp", None) is not None:
            e.close()
        if isinstance(code, int) and (code == 429 or 500 <= code < 600):
            return {"http_status": code, "valid": None, "error": "transient HTTP %s" % code}
        return {"http_status": code, "valid": False}
    except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
        msg = str(getattr(e, "reason", e))
        if key in msg:
            msg = msg.replace(key, "<redacted>")
        return {"http_status": None, "valid": None, "error": "unreachable: %s" % _redact_secrets(msg)}


def probe_gemini_api_key(check=False, timeout=10.0):
    present = [name for name in API_KEY_ENV_VARS if os.environ.get(name, "").strip()]
    out = {"available": True, "env_vars_present": present}
    if check and present:
        # A models.list call is free; it proves the key works, not its billing tier.
        checks = []
        for var in present:
            res = _api_key_status(os.environ[var].strip(), timeout)
            res["env_var"] = var
            checks.append(res)
            if res.get("valid") is True or res.get("valid") is None:
                break
        valid = next((c for c in checks if c.get("valid") is True), None)
        out["check"] = valid or checks[0]
        if len(checks) > 1:
            out["checks"] = checks
    return out


def parse_gdrive_quota(text):
    """Parse `gdrive readonly quota` text output (Used/Limit/Trash lines)."""
    out = {}
    size_pat = r":\s*(\d+(?:,\d{3})*(?:\.\d+)?)\s*((?:[KMGTP]i?B)|B)\b"
    for key in ("Used", "Limit", "Trash"):
        m = re.search(r"^\s*" + key + size_pat, text, re.M | re.I)
        if m:
            unit = m.group(2).upper().replace("IB", "iB")
            out[key.lower()] = "%s %s" % (m.group(1), unit)
    m = re.search(r"^\s*Limit" + size_pat, text, re.M | re.I)
    if m:
        unit_key = m.group(2).upper().replace("IB", "B")
        factor = {"B": 1 / 1024 ** 3, "KB": 1 / 1024 ** 2, "MB": 1 / 1024,
                  "GB": 1, "TB": 1024, "PB": 1024 ** 2}[unit_key]
        out["limit_gb"] = round(float(m.group(1).replace(",", "")) * factor, 1)
    elif re.search(r"^\s*Limit:\s*unlimited\b", text, re.M | re.I):
        out["limit"] = "Unlimited"
        out["unlimited"] = True
    return out


def _is_gdrive_rate_limited(text):
    return bool(text and _GDRIVE_RATE_LIMIT_RE.search(text))


def _is_gdrive_auth_error(text):
    return bool(text and _GDRIVE_AUTH_ERROR_RE.search(text))


def probe_drive_quota(timeout=30.0, retry_delay=1.0):
    exe = shutil.which("gdrive")
    if not exe:
        return _unavailable(
            "gdrive CLI not on PATH (if the gdrive plugin is installed, initialize it via its skill; "
            "otherwise install the Google Drive plugin)"
        )
    argv = _command_argv(exe, "readonly", "quota")
    try:
        r = subprocess.run(argv, capture_output=True,
                           stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                           errors="replace", timeout=timeout)
        text = (r.stdout or "") + "\n" + (r.stderr or "")
        if r.returncode != 0 and _is_gdrive_rate_limited(text):
            if retry_delay and retry_delay > 0:
                time.sleep(retry_delay)
            r = subprocess.run(argv, capture_output=True,
                               stdin=subprocess.DEVNULL, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
            text = (r.stdout or "") + "\n" + (r.stderr or "")
    except (subprocess.SubprocessError, OSError) as e:
        return _unavailable("gdrive quota failed: %s" % _redact_secrets(str(e)))
    parsed = parse_gdrive_quota(text)
    if r.returncode != 0 or ("limit_gb" not in parsed and not parsed.get("unlimited")):
        snippet = _redact_secrets(" ".join(text.split()))[:300]
        if _is_gdrive_rate_limited(text):
            return {
                "available": False,
                "rate_limited": True,
                "auth_required": False,
                "reason": (
                    "gdrive quota hit a transient Drive API rate limit (exit %s; not a sign-in failure — "
                    "do not mark gdrive as needing re-auth; check list_plugin_accounts or retry later): %s"
                    % (r.returncode, snippet)
                ),
            }
        return {
            "available": False,
            "rate_limited": False,
            "auth_required": _is_gdrive_auth_error(text),
            "reason": "gdrive quota gave no limit (exit %s): %s" % (r.returncode, snippet),
        }
    parsed["available"] = True
    parsed["note"] = ("Storage is only a hint: family members see the shared pool, "
                      "and non-AI Google One plans have the same sizes.")
    return parsed


def _is_gmail_auth_error(text):
    return bool(text and _GMAIL_AUTH_ERROR_RE.search(text))


def _is_gmail_scope_error(text):
    return bool(text and _GMAIL_SCOPE_ERROR_RE.search(text))


def probe_gmail_cli():
    """Local PATH check for the gmail plugin CLI (zero network calls)."""
    exe = shutil.which("gmail")
    if not exe:
        return _unavailable(
            "gmail CLI not on PATH (if the gmail plugin is installed, initialize it via its skill; "
            "otherwise install the Gmail plugin)"
        )
    return {"available": True}


def probe_gmail_signals(account=None, timeout=30.0, retry_delay=1.0, max_results=5):
    """Opt-in read-only Gmail search fallback for Google One / AI plan & family-group hints.

    Uses strictly verified `gmail readonly search <query> --max N` invocations (never mutates,
    never runs `gmail auth login` or `gmail auth status`, and redacts any secret patterns).
    """
    clean_account = None
    if account is not None:
        if _contains_secret(account) or not is_valid_account_id(account):
            return {
                "available": False,
                "account": None,
                "rate_limited": False,
                "auth_required": False,
                "scope_error": False,
                "reason": "invalid gmail account identifier",
            }
        clean_account = account.strip(" ")

    env = dict(os.environ)
    if clean_account:
        env["AGY_ACCOUNT"] = clean_account
        reported_account = clean_account
    else:
        env_acct = env.get("AGY_ACCOUNT", "")
        reported_account = env_acct.strip(" ") if is_valid_account_id(env_acct) else None

    exe = shutil.which("gmail")
    if not exe:
        return {
            "available": False,
            "account": reported_account,
            "rate_limited": False,
            "auth_required": False,
            "scope_error": False,
            "reason": (
                "gmail CLI not on PATH (if the gmail plugin is installed, initialize it via its skill; "
                "otherwise install the Gmail plugin)"
            ),
        }

    if isinstance(max_results, bool):
        limit = 5
    else:
        try:
            limit = max(1, min(int(max_results), 10))
        except (TypeError, ValueError):
            limit = 5

    queries_out = {}
    for qname, query in GMAIL_FALLBACK_QUERIES:
        argv = _command_argv(exe, "readonly", "search", query, "--max", str(limit))
        try:
            r = subprocess.run(
                argv,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                env=env,
            )
            stdout_s = (r.stdout or "").strip()
            stderr_s = (r.stderr or "").strip()
            combined = (r.stdout or "") + "\n" + (r.stderr or "")
            stderr_rate_limited = (
                r.returncode == 0 and not stdout_s and bool(stderr_s) and _is_gdrive_rate_limited(stderr_s)
            )
            if (r.returncode != 0 and _is_gdrive_rate_limited(combined)) or stderr_rate_limited:
                if retry_delay and retry_delay > 0:
                    time.sleep(retry_delay)
                r = subprocess.run(
                    argv,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    env=env,
                )
                stdout_s = (r.stdout or "").strip()
                stderr_s = (r.stderr or "").strip()
                combined = (r.stdout or "") + "\n" + (r.stderr or "")
        except (subprocess.SubprocessError, OSError) as e:
            err_msg = "gmail readonly search (%s) failed: %s" % (qname, _redact_secrets(str(e)))
            if queries_out:
                return {
                    "available": True,
                    "partial": True,
                    "account": reported_account,
                    "rate_limited": False,
                    "auth_required": False,
                    "scope_error": False,
                    "queries": queries_out,
                    "reason": err_msg,
                    "note": (
                        "Read-only Gmail search hints only (unverified, partial). Distinguish billing receipts "
                        "from promos or newer cancellations/downgrades, watch for blind spots (App Store/carrier "
                        "billing, deleted emails, other accounts, recent changes), and confirm once with the user."
                    ),
                }
            return {
                "available": False,
                "account": reported_account,
                "rate_limited": False,
                "auth_required": False,
                "scope_error": False,
                "reason": err_msg,
            }

        stderr_only_err = (
            r.returncode == 0
            and not stdout_s
            and bool(stderr_s)
            and (
                _is_gdrive_rate_limited(stderr_s)
                or _is_gmail_scope_error(stderr_s)
                or _is_gmail_auth_error(stderr_s)
            )
        )
        stdout_auth_only = (
            r.returncode == 0
            and bool(stdout_s)
            and len(stdout_s) <= 400
            and bool(_GMAIL_STDOUT_AUTH_ONLY_RE.match(stdout_s))
        )

        if r.returncode != 0 or stderr_only_err or stdout_auth_only:
            err_text = combined if r.returncode != 0 else (stderr_s if stderr_only_err else stdout_s)
            snippet = _redact_secrets(" ".join(err_text.split()))[:300]
            if _is_gdrive_rate_limited(err_text):
                rl_reason = (
                    "gmail readonly search hit a transient Gmail API rate limit (exit %s; not a sign-in failure — "
                    "do not ask the user to re-auth Gmail; check list_plugin_accounts or skip Gmail fallback): %s"
                    % (r.returncode, snippet)
                )
                if queries_out:
                    return {
                        "available": True,
                        "partial": True,
                        "account": reported_account,
                        "rate_limited": True,
                        "auth_required": False,
                        "scope_error": False,
                        "queries": queries_out,
                        "reason": rl_reason,
                        "note": (
                            "Read-only Gmail search hints only (unverified, partial due to rate limit). "
                            "Distinguish billing receipts from promos or newer cancellations/downgrades, "
                            "watch for blind spots, and confirm once with the user."
                        ),
                    }
                return {
                    "available": False,
                    "account": reported_account,
                    "rate_limited": True,
                    "auth_required": False,
                    "scope_error": False,
                    "reason": rl_reason,
                }
            if _is_gmail_scope_error(err_text):
                return {
                    "available": False,
                    "account": reported_account,
                    "rate_limited": False,
                    "auth_required": False,
                    "scope_error": True,
                    "reason": (
                        "gmail CLI reported missing permissions/scopes or policy block (exit %s; not a sign-in problem): %s"
                        % (r.returncode, snippet)
                    ),
                }
            if _is_gmail_auth_error(err_text):
                return {
                    "available": False,
                    "account": reported_account,
                    "rate_limited": False,
                    "auth_required": True,
                    "scope_error": False,
                    "reason": (
                        "gmail CLI is not authenticated (exit %s; do not run `gmail auth login` or "
                        "`gmail auth status` — check list_plugin_accounts or skip Gmail fallback and confirm "
                        "with the user): %s" % (r.returncode, snippet)
                    ),
                }
            fail_reason = "gmail readonly search (%s) failed (exit %s): %s" % (qname, r.returncode, snippet)
            if queries_out:
                return {
                    "available": True,
                    "partial": True,
                    "account": reported_account,
                    "rate_limited": False,
                    "auth_required": False,
                    "scope_error": False,
                    "queries": queries_out,
                    "reason": fail_reason,
                    "note": (
                        "Read-only Gmail search hints only (unverified, partial). Distinguish billing receipts "
                        "from promos or newer cancellations/downgrades, watch for blind spots, and confirm once "
                        "with the user."
                    ),
                }
            return {
                "available": False,
                "account": reported_account,
                "rate_limited": False,
                "auth_required": False,
                "scope_error": False,
                "reason": fail_reason,
            }

        raw_out = _redact_secrets(stdout_s)
        truncated = len(raw_out) > GMAIL_MAX_OUTPUT_CHARS
        if truncated:
            raw_out = raw_out[:GMAIL_MAX_OUTPUT_CHARS].rstrip() + "\n...[truncated]"
        queries_out[qname] = {
            "query": query,
            "output": raw_out,
            "truncated": truncated,
        }

    return {
        "available": True,
        "account": reported_account,
        "rate_limited": False,
        "auth_required": False,
        "scope_error": False,
        "queries": queries_out,
        "note": (
            "Read-only Gmail search hints only (unverified). Distinguish billing receipts from "
            "promotional emails or newer cancellations/downgrades, watch for blind spots "
            "(App Store/carrier billing, deleted emails, other Google accounts, recent changes), "
            "inspect candidates with `gmail readonly read` if needed, and confirm once with the user."
        ),
    }


def _mcp_server_names(path, require_servers_key=False):
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(cfg, dict):
        return None
    if require_servers_key and "mcpServers" not in cfg and "servers" not in cfg:
        return None
    servers = cfg.get("mcpServers") or cfg.get("servers") or {}
    if not isinstance(servers, dict):
        return []
    excluded = set()
    mcp_block = cfg.get("mcp")
    if isinstance(mcp_block, dict) and isinstance(mcp_block.get("excluded"), list):
        excluded = {item for item in mcp_block["excluded"] if isinstance(item, str)}
    return sorted(
        name for name, entry in servers.items()
        if name not in excluded
        and not (isinstance(entry, dict) and entry.get("disabled") is True)
    )


def _load_gemini_extension_enablement(extensions_root):
    enablement_path = os.path.join(extensions_root, "extension-enablement.json")
    try:
        with open(enablement_path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _gemini_extension_disabled_for_home(enablement, ext_name, home):
    entry = enablement.get(ext_name)
    if not isinstance(entry, dict):
        return False
    overrides = entry.get("overrides")
    if not isinstance(overrides, list):
        return False
    home_norm = os.path.normcase(os.path.normpath(os.path.abspath(home))).replace("\\", "/").rstrip("/")
    disabled = False
    for raw_rule in overrides:
        if not isinstance(raw_rule, str) or not raw_rule.strip():
            continue
        rule = raw_rule.strip()
        neg = rule.startswith("!")
        body = rule[1:] if neg else rule
        body = body.replace("\\", "/")
        if body.endswith("/*"):
            body = body[:-2]
        elif body.endswith("*"):
            body = body[:-1]
        body_norm = os.path.normcase(body).rstrip("/")
        if not body_norm or home_norm == body_norm or home_norm.startswith(body_norm + "/"):
            disabled = neg
    return disabled


def _read_gemini_extension_name(ext_manifest, fallback):
    try:
        with open(ext_manifest, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return fallback
    if isinstance(data, dict):
        raw_name = data.get("name")
        if isinstance(raw_name, str) and raw_name.strip():
            return raw_name.strip()
    return fallback


def probe_mcp(home=None):
    explicit_home = home is not None
    if home is None:
        home = _home()
    candidates = [
        (os.path.join(home, ".gemini", "config", "mcp_config.json"), False),
        (os.path.join(home, ".gemini", "antigravity", "mcp_config.json"), False),
        (os.path.join(home, ".gemini", "settings.json"), True),
    ]
    if not explicit_home:
        app_data_dir = os.environ.get("ANTIGRAVITY_APP_DATA_DIR")
        if app_data_dir:
            candidates.append((os.path.join(app_data_dir, "mcp_config.json"), False))
    plugins_root = os.path.join(home, ".gemini", "config", "plugins")
    if os.path.isdir(plugins_root):
        try:
            for d in sorted(os.listdir(plugins_root)):
                plugin_dir = os.path.join(plugins_root, d)
                if not os.path.isdir(plugin_dir):
                    continue
                _, disabled = _read_plugin_manifest(plugin_dir, d)
                if disabled:
                    continue
                for fname in ("mcp_config.json", "mcp.json"):
                    p = os.path.join(plugin_dir, fname)
                    if os.path.isfile(p):
                        candidates.append((p, False))
        except OSError:
            pass
    extensions_root = os.path.join(home, ".gemini", "extensions")
    if os.path.isdir(extensions_root):
        enablement = _load_gemini_extension_enablement(extensions_root)
        try:
            for d in sorted(os.listdir(extensions_root)):
                ext_dir = os.path.join(extensions_root, d)
                if not os.path.isdir(ext_dir):
                    continue
                ext_manifest = os.path.join(ext_dir, "gemini-extension.json")
                if not os.path.isfile(ext_manifest):
                    continue
                ext_name = _read_gemini_extension_name(ext_manifest, d)
                if _gemini_extension_disabled_for_home(enablement, ext_name, home):
                    continue
                candidates.append((ext_manifest, True))
        except OSError:
            pass
    deduped = []
    seen = set()
    for p, req_key in candidates:
        norm = os.path.normpath(os.path.abspath(p))
        if norm not in seen:
            seen.add(norm)
            deduped.append((p, req_key))
    found = {}
    for p, req_key in deduped:
        names = _mcp_server_names(p, require_servers_key=req_key)
        if names is not None:
            found[p] = names
    all_names = sorted({n for names in found.values() for n in names})
    return {
        "available": True,
        "configs": found,
        "colab_mcp_configured": any("colab" in n.lower() for n in all_names),
    }


def _read_plugin_manifest(plugin_dir, fallback):
    manifest = os.path.join(plugin_dir, "plugin.json")
    try:
        with open(manifest, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except (OSError, UnicodeError):
        return fallback, False
    data = None
    try:
        data = json.loads(text)
    except ValueError:
        # plugin.json may be JSONC (comments / trailing commas).
        cleaned = re.sub(r"^\s*//[^\n]*$", "", text, flags=re.M)
        cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
        try:
            data = json.loads(cleaned)
        except ValueError:
            data = None
    if isinstance(data, dict):
        disabled = data.get("disabled") is True
        raw_name = data.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else fallback
        return name, disabled
    return fallback, False


def _read_plugin_name(plugin_dir, fallback):
    name, _ = _read_plugin_manifest(plugin_dir, fallback)
    return name


def probe_plugins(home=None):
    if home is None:
        home = _home()
    root = os.path.join(home, ".gemini", "config", "plugins")
    if not os.path.isdir(root):
        return _unavailable("no %s" % root)
    try:
        entries = os.listdir(root)
    except OSError as e:
        return _unavailable("could not list %s: %s" % (root, e))
    dirs = sorted(d for d in entries if os.path.isdir(os.path.join(root, d)))
    enabled_dirs = []
    names = []
    for d in dirs:
        name, disabled = _read_plugin_manifest(os.path.join(root, d), d)
        if disabled:
            continue
        enabled_dirs.append(d)
        names.append(name)
    names = sorted(set(names))
    lower_all = {d.lower() for d in enabled_dirs} | {n.lower() for n in names}
    return {
        "available": True,
        "installed": names,
        "gdrive_plugin": "gdrive" in lower_all,
        "gmail_plugin": "gmail" in lower_all,
    }


def _resolve_ledger_path(path, legacy_path=LEGACY_LEDGER):
    expanded = os.path.expanduser(path)
    default_expanded = os.path.expanduser(DEFAULT_LEDGER)
    if (
        not os.path.isfile(expanded)
        and os.path.normcase(os.path.realpath(expanded)) == os.path.normcase(os.path.realpath(default_expanded))
    ):
        legacy_expanded = os.path.expanduser(legacy_path)
        if os.path.isfile(legacy_expanded):
            return legacy_expanded, True
    return expanded, False


def probe_ledger(path, today=None):
    resolved, used_legacy = _resolve_ledger_path(path)
    today = today or _dt.date.today()
    if not os.path.isfile(resolved):
        return {"path": resolved, "exists": False, "stale": True}
    try:
        with open(resolved, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeError) as e:
        err_out = {"path": resolved, "exists": True, "stale": True, "error": _redact_secrets(str(e))}
        if used_legacy:
            err_out["legacy_fallback"] = True
            err_out["canonical_path"] = os.path.expanduser(DEFAULT_LEDGER)
        return err_out
    out = {"path": resolved, "exists": True}
    if used_legacy:
        out["legacy_fallback"] = True
        out["canonical_path"] = os.path.expanduser(DEFAULT_LEDGER)
    # Tolerate what agents commonly write: a BOM, indentation, a list bullet,
    # and YAML-quoted dates (next_check: "2027-01-19"). A miss here would mark
    # a fresh ledger stale and re-run onboarding on every heavy task.
    m = re.search(
        r"^\ufeff?[ \t]*(?:[-*][ \t]+)?next_check[ \t]*:[ \t]*[\"']?"
        r"(\d{4}-\d{2}-\d{2})(?=$|[\s\"'#T])",
        text, re.M)
    if m:
        out["next_check"] = m.group(1)
        try:
            out["stale"] = _dt.date.fromisoformat(m.group(1)) <= today
        except ValueError:
            out["stale"] = True
    else:
        out["next_check"] = None
        out["stale"] = True
    return out


# --------------------------------------------------------------------------

def collect(args):
    out = {
        "generated_at": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "os": platform.system(),
        "drive_desktop": probe_drive_desktop(),
        "chrome_profiles": probe_chrome_profiles(),
        "gcloud": probe_gcloud(),
        "gemini_api_key": probe_gemini_api_key(check=args.check_api_key),
        "drive_quota": (_unavailable("skipped (--no-drive)") if args.no_drive
                        else probe_drive_quota()),
        "gmail_cli": probe_gmail_cli(),
        "mcp": probe_mcp(),
        "plugins": probe_plugins(),
        "ledger": probe_ledger(args.ledger),
    }
    if getattr(args, "check_gmail", False) is True:
        raw_acct = getattr(args, "gmail_account", None)
        acct = raw_acct if isinstance(raw_acct, str) else None
        out["gmail_signals"] = probe_gmail_signals(account=acct)
    return out


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--ledger", default=DEFAULT_LEDGER,
                   help="ledger path to check (default: %(default)s)")
    p.add_argument("--check-api-key", action="store_true",
                   help="validate a Gemini API key from the environment with a free models.list call")
    p.add_argument("--no-drive", action="store_true",
                   help="skip the gdrive quota call")
    p.add_argument("--check-gmail", action="store_true",
                   help="run read-only Gmail search fallback via the gmail plugin CLI for billing/family plan hints")
    p.add_argument("--gmail-account", default=None,
                   help="AGY_ACCOUNT identifier for --check-gmail when multiple Gmail plugin accounts are connected")
    args = p.parse_args(argv)
    if args.gmail_account is not None:
        if _contains_secret(args.gmail_account):
            sys.stderr.write("error: refusing --gmail-account containing a secret pattern\n")
            return 2
        if not is_valid_account_id(args.gmail_account):
            sys.stderr.write("error: invalid --gmail-account identifier\n")
            return 1
        if not args.check_gmail:
            sys.stderr.write("error: --gmail-account requires --check-gmail\n")
            return 1
    enc = (getattr(sys.stdout, "encoding", None) or "").lower().replace("-", "").replace("_", "")
    if enc and enc != "utf8" and hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass
        enc = (getattr(sys.stdout, "encoding", None) or "").lower().replace("-", "").replace("_", "")
    ensure_ascii = bool(enc and enc != "utf8")
    json.dump(collect(args), sys.stdout, indent=2, ensure_ascii=ensure_ascii)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
