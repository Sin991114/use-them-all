#!/usr/bin/env python3
"""Helper CLI for the Gemini app <-> Google Drive <-> Antigravity / Gemini CLI bridge.

Subcommands:
  parse-ref            Extract and validate a Drive/Docs file or folder ID from a URL, ID, or .gdoc pointer.
  find-plans           Search Google Drive (read-only via gdrive CLI) for Gemini app plans/Docs.
  inspect-plan         Parse a local exported Markdown/text plan into headings, frontmatter, and checklist items.
  render-gemini-prompt Render a zero-placeholder Gemini app / legacy Gem setup prompt from perks-ledger.md.
  export-gemini-skill  Export an upload-ready Gemini app Skill package (.zip or SKILL.md) from perks-ledger.md.
  render-handoff       Render a secret-checked, single-writer status/review Markdown file for Drive sync.
  record-state         Persist per-project bridge IDs (plan ID, status file ID, folder ID, account) locally.
  show-state           Show saved per-project bridge state and recommended gdrive sync commands.

Never prints or writes secrets. Never runs `gdrive mutate` commands directly so
Antigravity's native permission prompts remain in control of Drive mutations.

Standard library only. Python 3.8+.
"""

import argparse
import datetime as _dt
import hashlib
import io
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
import urllib.parse
import zipfile

DEFAULT_LEDGER = os.path.join("~", ".gemini", "use-them-all", "perks-ledger.md")
LEGACY_LEDGER = os.path.join("~", ".gemini", "google-ai-pilot", "perks-ledger.md")
DEFAULT_BRIDGE_ROOT = os.path.join(".use-them-all", "bridge")
DEFAULT_GEMINI_SKILL_ROOT = os.path.join(".use-them-all", "gemini-skill")
DEFAULT_GEMINI_SKILL_NAME = "use-them-all"
SKILL_NAME_RE = re.compile(r"\A[a-z0-9]+(?:-[a-z0-9]+)*\Z")
MAX_SKILL_NAME_LEN = 64
MAX_SKILL_DESCRIPTION_LEN = 1024
MAX_SKILL_BODY_CHARS = 500000
MAX_SKILL_MD_BYTES = 10 * 1024 * 1024
MAX_SKILL_ARCHIVE_BYTES = 100 * 1024 * 1024
MAX_SKILL_ARCHIVE_FILES = 100
BRIDGE_PROTOCOL_REF = os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "references", "bridge-protocol.md")
)


class SecretDetectedError(PermissionError):
    """Raised when a secret pattern or environment secret is detected in generated output."""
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
VALID_STATUSES = ("in-progress", "blocked", "ready-for-review", "done")
VALID_TIERS = {"free", "plus", "pro", "ultra", "unknown"}
VALID_ROLES = {"manager", "member", "none", "unknown"}

GOOGLE_HOSTS = {
    "drive.google.com",
    "drive.usercontent.google.com",
    "docs.google.com",
    "colab.research.google.com",
}

DRIVE_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{9,199}$")
EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
STRICT_EMAIL_RE = re.compile(r"\A[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\Z")
ACCOUNT_ID_RE = re.compile(r"\A[A-Za-z0-9_][A-Za-z0-9._%+@:-]{0,253}\Z")

_GDRIVE_RATE_LIMIT_RE = re.compile(
    r"(?:RATE_LIMIT_EXCEEDED|userRateLimitExceeded|rateLimitExceeded|"
    r"dailyLimitExceeded|Quota exceeded for quota metric|"
    r"\bError 429\b|\bHTTP 429\b|Too Many Requests)",
    re.I,
)
_GDRIVE_AUTH_ERROR_RE = re.compile(
    r"(?:needs authentication|no credentials found|gdrive auth login|"
    r"\binvalid_grant\b|token has been expired or revoked|"
    r"\bError 401\b|\bUNAUTHENTICATED\b)",
    re.I,
)

WINDOWS_RESERVED_NAMES = (
    {"con", "prn", "aux", "nul"}
    | {"com%d" % i for i in range(1, 10)}
    | {"lpt%d" % i for i in range(1, 10)}
)

SECRET_PATTERNS = (
    ("google_api_key", re.compile(r"(?<![0-9A-Za-z])AIza[0-9A-Za-z_-]{30,}")),
    ("google_oauth_token", re.compile(r"(?<![0-9A-Za-z])ya29\.[0-9A-Za-z._-]{16,}")),
    ("google_oauth_refresh_token", re.compile(r"(?<![0-9A-Za-z/])1//0[0-9A-Za-z_-]{30,}")),
    ("google_oauth_client_secret", re.compile(r"(?<![0-9A-Za-z])GOCSPX-[0-9A-Za-z_-]{16,}")),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
    ("github_token", re.compile(r"(?<![0-9A-Za-z])(?:gh[pousr]_[0-9A-Za-z]{30,}|github_pat_[0-9A-Za-z_]{20,})")),
    ("huggingface_token", re.compile(r"(?<![0-9A-Za-z])hf_[A-Za-z0-9]{30,}")),
    ("aws_access_key", re.compile(r"(?<![0-9A-Z])(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])")),
    ("slack_token", re.compile(r"(?<![0-9A-Za-z])xox[baprs]-[0-9A-Za-z-]{20,}")),
    ("sk_api_key", re.compile(r"(?<![0-9A-Za-z])sk-(?:proj-|ant-)?[0-9A-Za-z_-]{20,}")),
    ("jwt_token", re.compile(r"(?<![0-9A-Za-z_-])eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")),
    ("url_basic_auth", re.compile(r"https?://[^/\s:@]+:[^/\s@]{4,}@")),
)


# --------------------------------------------------------------------------
# Output & platform helpers
# --------------------------------------------------------------------------

def _configure_stdout():
    enc = (getattr(sys.stdout, "encoding", None) or "").lower().replace("-", "").replace("_", "")
    if enc and enc != "utf8" and hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, OSError, ValueError):
            pass
        enc = (getattr(sys.stdout, "encoding", None) or "").lower().replace("-", "").replace("_", "")
    return bool(enc and enc != "utf8")


def _emit_json(payload):
    ensure_ascii = _configure_stdout()
    json.dump(payload, sys.stdout, indent=2, ensure_ascii=ensure_ascii)
    sys.stdout.write("\n")


def _emit_text(text):
    non_utf8 = _configure_stdout()
    out = text if text.endswith("\n") else text + "\n"
    if non_utf8:
        enc = getattr(sys.stdout, "encoding", None) or "ascii"
        out = out.encode(enc, errors="replace").decode(enc, errors="replace")
    sys.stdout.write(out)


def _command_argv(exe, *args):
    if platform.system() == "Windows" and exe.lower().endswith((".cmd", ".bat")):
        return [os.environ.get("COMSPEC") or "cmd.exe", "/d", "/c", exe, *args]
    return [exe, *args]


# --------------------------------------------------------------------------
# Security & sanitization helpers
# --------------------------------------------------------------------------

def scan_for_secrets(text, env=None):
    """Return sorted secret pattern labels matched in text without echoing secrets."""
    if not text:
        return []
    env_map = os.environ if env is None else env
    hits = set()
    for label, pat in SECRET_PATTERNS:
        if pat.search(text):
            hits.add(label)
    for var in SECRET_ENV_VARS:
        raw = env_map.get(var, "")
        val = raw.strip() if isinstance(raw, str) else ""
        if len(val) >= 12 and val.lower() not in NON_SECRET_PLACEHOLDERS and val in text:
            hits.add("env:%s" % var)
    return sorted(hits)


def redact_secrets(text, env=None):
    """Replace any accidental secret patterns or secret env values with `<redacted>`."""
    if not isinstance(text, str) or not text:
        return text
    out = text
    env_map = os.environ if env is None else env
    for var in SECRET_ENV_VARS:
        raw = env_map.get(var, "")
        val = raw.strip() if isinstance(raw, str) else ""
        if len(val) >= 12 and val.lower() not in NON_SECRET_PLACEHOLDERS and val in out:
            out = out.replace(val, "<redacted>")
    for _, pat in SECRET_PATTERNS:
        out = pat.sub("<redacted>", out)
    return out


def is_valid_account_email(value):
    if not isinstance(value, str):
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    s = value.strip(" ")
    return bool(s and STRICT_EMAIL_RE.match(s))


def is_valid_account_id(value):
    """Validate an AGY_ACCOUNT identifier (email or safe non-email account slug from list_plugin_accounts)."""
    if not isinstance(value, str):
        return False
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return False
    s = value.strip(" ")
    if not s or any(ch.isspace() for ch in s):
        return False
    if scan_for_secrets(s):
        return False
    return bool(ACCOUNT_ID_RE.match(s))


def _is_gdrive_rate_limited(text):
    return bool(text and _GDRIVE_RATE_LIMIT_RE.search(text))


def _is_gdrive_auth_error(text):
    return bool(text and _GDRIVE_AUTH_ERROR_RE.search(text))


def _truncate_utf8(text, max_bytes=120):
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip(" .-")


def slugify_project(name):
    """Convert an arbitrary project name into a collision-resistant ASCII slug."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("project name must not be empty")
    cleaned = " ".join(name.strip().split())
    ascii_tokens = re.findall(r"[a-z0-9]+", cleaned.lower())
    base = "-".join(ascii_tokens)
    has_non_ascii_alnum = any(ord(ch) > 127 and ch.isalnum() for ch in cleaned)
    needs_hash = has_non_ascii_alnum or not base
    digest = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()[:8]
    if not base:
        slug = "project-%s" % digest
    elif needs_hash:
        slug = "%s-%s" % (base[:48].rstrip("-"), digest)
    else:
        slug = base[:64].rstrip("-")
    if slug.lower() in WINDOWS_RESERVED_NAMES:
        slug = "%s-project" % slug
    return slug


def is_valid_drive_id(value):
    return isinstance(value, str) and bool(DRIVE_ID_RE.match(value))


# --------------------------------------------------------------------------
# Drive reference / URL / .gdoc pointer parsing
# --------------------------------------------------------------------------

def _recommended_action(kind):
    if kind == "local_file":
        return "inspect_local"
    if kind == "document":
        return "export_md"
    if kind in ("spreadsheet", "presentation"):
        return "export"
    if kind == "folder":
        return "ls"
    if kind in ("file", "colab"):
        return "download"
    return "info_then_export_or_download"


def _parse_google_url(raw_url):
    try:
        parsed = urllib.parse.urlparse(raw_url.strip())
    except ValueError as e:
        return {"ok": False, "error": "Malformed URL: %s" % e}
    if parsed.scheme not in ("http", "https"):
        return {"ok": False, "error": "Unsupported URL scheme %r" % parsed.scheme}
    host = (parsed.hostname or "").lower()
    if host not in GOOGLE_HOSTS:
        return {
            "ok": False,
            "error": "Unsupported host %r; expected drive.google.com, docs.google.com, or colab.research.google.com" % host,
        }
    path = parsed.path or ""
    candidate = None
    kind = "unknown"

    if host == "docs.google.com":
        for prefix, doc_kind in (
            ("document", "document"),
            ("spreadsheets", "spreadsheet"),
            ("presentation", "presentation"),
        ):
            m = re.search(r"/%s/(?:u/\d+/)?d/([^/?#]+)" % prefix, path)
            if m:
                candidate = m.group(1)
                kind = doc_kind
                break
    elif host == "colab.research.google.com":
        m = re.search(r"/drive/([^/?#]+)", path)
        if m:
            candidate = m.group(1)
            kind = "colab"
        elif parsed.fragment:
            frag_qs = urllib.parse.parse_qs(parsed.fragment)
            frag_ids = frag_qs.get("fileId") or frag_qs.get("fileid") or []
            if frag_ids:
                candidate = frag_ids[0]
                kind = "colab"
    elif host in ("drive.google.com", "drive.usercontent.google.com"):
        m_folder = re.search(r"/(?:drive/(?:u/\d+/)?)?folders/([^/?#]+)", path)
        m_file = re.search(r"/(?:drive/u/\d+/)?file/(?:u/\d+/)?d/([^/?#]+)", path)
        if m_folder:
            candidate = m_folder.group(1)
            kind = "folder"
        elif m_file:
            candidate = m_file.group(1)
            kind = "file"
        else:
            qs = urllib.parse.parse_qs(parsed.query or "")
            ids = qs.get("id") or []
            if ids:
                candidate = ids[0]
                kind = "file"

    if not candidate:
        return {"ok": False, "error": "Could not find a Drive/Docs resource ID in URL"}
    if not is_valid_drive_id(candidate):
        return {"ok": False, "error": "Extracted resource ID has invalid format"}
    return {
        "ok": True,
        "id": candidate,
        "kind": kind,
        "source": "url",
        "recommended_gdrive_action": _recommended_action(kind),
    }


def _parse_pointer_file(path):
    ext = os.path.splitext(path)[1].lower()
    ext_kind = {
        ".gdoc": "document",
        ".gsheet": "spreadsheet",
        ".gslides": "presentation",
    }.get(ext, "document")
    expanded = os.path.expanduser(path)
    if not os.path.isfile(expanded):
        return {"ok": False, "error": "Pointer file not found: %s" % expanded}
    try:
        size = os.path.getsize(expanded)
    except OSError as e:
        return {"ok": False, "error": "Could not stat pointer file %s: %s" % (expanded, e)}
    if size == 0:
        return {
            "ok": False,
            "error": (
                "Local %s pointer stub is empty (Drive for desktop cloud stub without embedded JSON); "
                "find the file by title with `gdrive readonly search`" % ext
            ),
        }
    try:
        with open(expanded, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, UnicodeError, ValueError) as e:
        return {
            "ok": False,
            "error": "Could not read JSON from %s pointer file (%s); search by title with `gdrive readonly search`" % (ext, e),
        }
    if not isinstance(data, dict):
        return {"ok": False, "error": "%s pointer file does not contain a JSON object" % ext}
    for key in ("doc_id", "resource_id", "id"):
        val = data.get(key)
        if isinstance(val, str) and is_valid_drive_id(val.strip()):
            doc_id = val.strip()
            return {
                "ok": True,
                "id": doc_id,
                "kind": ext_kind,
                "source": "pointer_file",
                "recommended_gdrive_action": _recommended_action(ext_kind),
            }
    url_val = data.get("url")
    if isinstance(url_val, str) and url_val.strip():
        parsed = _parse_google_url(url_val.strip())
        if parsed.get("ok"):
            parsed["source"] = "pointer_file"
            if parsed["kind"] == "unknown":
                parsed["kind"] = ext_kind
                parsed["recommended_gdrive_action"] = _recommended_action(ext_kind)
            return parsed
    return {
        "ok": False,
        "error": "%s pointer file did not contain a valid doc_id or Google Docs URL" % ext,
    }


def parse_drive_ref(raw, allow_local_plan=False):
    """Parse a Google Docs/Drive/Colab URL, .gdoc/.gsheet/.gslides file, or bare ID."""
    if not isinstance(raw, str) or not raw.strip():
        return {"ok": False, "error": "Empty Drive reference"}
    s = raw.strip()
    if s.lower().endswith((".gdoc", ".gsheet", ".gslides")):
        return _parse_pointer_file(s)
    if s.startswith(("http://", "https://")) or "://" in s:
        return _parse_google_url(s)
    if allow_local_plan and s.lower().endswith((".md", ".markdown", ".txt")):
        expanded = os.path.expanduser(s)
        if os.path.isfile(expanded):
            return {
                "ok": True,
                "id": None,
                "path": os.path.abspath(expanded),
                "kind": "local_file",
                "source": "local_file",
                "recommended_gdrive_action": _recommended_action("local_file"),
            }
        return {"ok": False, "error": "Local plan file not found: %s" % expanded}
    if is_valid_drive_id(s):
        return {
            "ok": True,
            "id": s,
            "kind": "unknown",
            "source": "bare_id",
            "recommended_gdrive_action": _recommended_action("unknown"),
        }
    return {
        "ok": False,
        "error": "Input is neither a valid Google Drive/Docs URL, a .gdoc/.gsheet/.gslides pointer, nor a valid Drive ID",
    }


# --------------------------------------------------------------------------
# Read-only perks-ledger parser & Gemini App prompt builder
# --------------------------------------------------------------------------

def _clean_yaml_scalar(raw):
    s = raw.strip()
    if not s or s.startswith("#"):
        return ""
    if s.startswith('"'):
        m = re.match(r'^"((?:\\.|[^"\\])*)"(?:\s+#.*)?$', s)
        if m:
            try:
                return json.loads('"%s"' % m.group(1)).strip()
            except ValueError:
                return m.group(1).strip()
    if s.startswith("'"):
        m = re.match(r"^'((?:''|[^'])*)'(?:\s+#.*)?$", s)
        if m:
            return m.group(1).replace("''", "'").strip()
    val = re.sub(r"\s+#.*$", "", s).strip()
    if len(val) >= 2 and ((val[0] == val[-1] == '"') or (val[0] == val[-1] == "'")):
        val = val[1:-1].strip()
    return val


def _parse_frontmatter(lines):
    """Extract validated YAML frontmatter `(dict, body_start_idx)`.

    Rejects unclosed `---` blocks and Markdown horizontal-rule sections so body
    lines (`Note: ...`, `# Heading`, tasks) are never swallowed as frontmatter.
    """
    idx0 = 0
    while idx0 < len(lines) and not lines[idx0].strip():
        idx0 += 1
    if idx0 >= len(lines) or lines[idx0].strip() != "---":
        return {}, 0

    candidate = {}
    saw_heading_like = False
    for idx in range(idx0 + 1, len(lines)):
        raw = lines[idx]
        s = raw.strip()
        if s in ("---", "..."):
            if not candidate and saw_heading_like:
                return {}, 0
            return candidate, idx + 1
        if not s:
            continue
        if s.startswith("#"):
            if re.match(r"^#{1,6}\s+\S", s):
                saw_heading_like = True
            continue
        m = re.match(r"^\s*([A-Za-z0-9_-]+)\s*:\s*(.*)$", raw)
        if m:
            candidate[m.group(1).lower()] = _clean_yaml_scalar(m.group(2))
            continue
        # Indented YAML list continuation is allowed inside a real YAML block if keys exist.
        if candidate and re.match(r"^\s+-\s+", raw):
            continue
        # Non-YAML Markdown line (paragraph, top-level bullet, blockquote, etc.) -> not frontmatter!
        return {}, 0

    # Reached EOF without closing delimiter `---` / `...`.
    return {}, 0


def _extract_valid_account(text):
    if not isinstance(text, str):
        return None
    m = EMAIL_RE.search(text)
    if not m:
        return None
    email = m.group(1).strip()
    if email.lower() in ("someone@gmail.com", "you@gmail.com", "user@example.com", "me@example.com"):
        return None
    return email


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


def parse_ledger(path, env=None):
    """Read-only parser for perks-ledger.md. Never exposes column 4 (key locations) or secrets."""
    expanded, used_legacy = _resolve_ledger_path(path)
    base = {
        "path": expanded,
        "exists": False,
        "tier": "unknown",
        "tier_source": "unverified",
        "family_role": "unknown",
        "confirmed_by_user": False,
        "subscription_account": None,
        "gemini_app_account": None,
        "perks": [],
    }
    if not os.path.isfile(expanded):
        return base
    if used_legacy:
        base["legacy_fallback"] = True
        base["canonical_path"] = os.path.expanduser(DEFAULT_LEDGER)
    try:
        with open(expanded, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except (OSError, UnicodeError) as e:
        base["exists"] = True
        base["error"] = redact_secrets(str(e), env=env)
        return base

    base["exists"] = True
    lines = text.splitlines()
    fm, body_start = _parse_frontmatter(lines)

    tier = fm.get("tier", "unknown").lower()
    base["tier"] = tier if tier in VALID_TIERS else "unknown"
    base["tier_source"] = fm.get("tier_source") or "unverified"
    role = fm.get("family_role", "unknown").lower()
    base["family_role"] = role if role in VALID_ROLES else "unknown"
    base["confirmed_by_user"] = fm.get("confirmed_by_user", "").lower() == "true"
    base["subscription_account"] = _extract_valid_account(fm.get("subscription_account", ""))
    base["gemini_app_account"] = _extract_valid_account(fm.get("gemini_app_account", ""))

    in_perks_table = False
    for line in lines[body_start:]:
        stripped = line.strip()
        if re.match(r"^-\s*Gemini app\b", stripped, re.I):
            colon_pos = stripped.find(":")
            rhs = (stripped[colon_pos + 1:] if colon_pos >= 0 else stripped).strip()
            head_before_paren = rhs.split("(", 1)[0].strip()
            if not re.match(r"^unknown\b", head_before_paren, re.I):
                acct = _extract_valid_account(head_before_paren) or _extract_valid_account(rhs)
                if acct:
                    base["gemini_app_account"] = acct
        if stripped.startswith("|"):
            cells = [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", stripped.strip("|"))]
            if len(cells) >= 3:
                if cells[0].lower() == "perk" and cells[1].lower() == "status":
                    in_perks_table = True
                    continue
                if all(re.match(r"^:?-{2,}:?$", c) for c in cells if c):
                    continue
                if in_perks_table and cells[0]:
                    # Intentionally omit column 4 ("How") where key locations live, and redact any accidental tokens.
                    base["perks"].append({
                        "perk": redact_secrets(cells[0], env=env),
                        "status": redact_secrets(cells[1], env=env),
                        "use_for": redact_secrets(cells[2], env=env),
                    })
        elif in_perks_table and stripped.startswith("#"):
            in_perks_table = False

    return base


def render_gemini_prompt(ledger_path=DEFAULT_LEDGER, project=None):
    """Build a zero-placeholder Gemini app / Gem instruction block from the ledger."""
    ledger = parse_ledger(ledger_path)
    project_label = project.strip() if isinstance(project, str) and project.strip() else "<Project Name>"
    tier = ledger["tier"]
    role = ledger["family_role"]
    confirmed = ledger["confirmed_by_user"]

    tier_labels = {
        "free": "Free Google Account",
        "plus": "Google AI Plus",
        "pro": "Google AI Pro",
        "ultra": "Google AI Ultra",
        "unknown": "Unverified Google AI Plan",
    }
    role_labels = {
        "manager": "Plan Manager",
        "member": "Family Group Member",
        "none": "Individual Subscriber (no family sharing group)",
        "unknown": "Unconfirmed (do not assume manager-only perks until confirmed)",
    }

    lines = [
        "Use my Google AI setup and our Google Drive bridge workflow when we research, plan architecture, or review progress together:",
        "",
        "## Subscription Context",
        "- Plan tier: %s%s" % (
            tier_labels.get(tier, "Unverified Google AI Plan"),
            "" if confirmed and tier != "unknown" else " (not yet fully confirmed in local perks ledger)",
        ),
        "- Family role: %s" % role_labels.get(role, role_labels["unknown"]),
    ]
    bridge_acct = ledger.get("gemini_app_account") or ledger.get("subscription_account")
    if bridge_acct:
        lines.append("- Shared Google Drive account: %s (use this same account in Gemini and Antigravity)" % bridge_acct)

    if ledger["perks"]:
        lines.append("")
        lines.append("## Recorded Perks Summary")
        for item in ledger["perks"]:
            lines.append("- %s: %s (use for: %s)" % (item["perk"], item["status"], item["use_for"]))

    lines.append("")
    lines.append("## Perk-Aware Planning Rules")
    if role == "member":
        lines.append(
            "1. Family-member eligibility: Do NOT assume paid Colab compute units or monthly Google Developer Program / Gemini API credits (those are typically plan-manager/individual only). Warn before heavy Google Flow renders or multi-hundred-GB Drive uploads because family pools may be shared."
        )
    elif tier in ("pro", "ultra") and role in ("manager", "none"):
        confirm_note = (
            ""
            if confirmed
            else " (confirm my ledger in Antigravity once before burning paid compute units)"
        )
        lines.append(
            "1. Compute & credits: Prefer offloading GPU/ML training, embeddings, and sweeps to Google Colab%s (with auto-disconnect after saving outputs to Drive) and batch/scripted inference to my Gemini API / GCP credits if marked active above, instead of burning local laptop CPU/RAM or recommending new paid vendors."
            % confirm_note
        )
    elif tier == "plus" and role in ("manager", "none"):
        lines.append(
            "1. Compute & credits (Google AI Plus): Do NOT assume paid Colab compute units or monthly Developer Program API credits unless marked active above; use free-tier Colab (best-effort T4) or local execution for compute while leveraging higher Gemini app limits, Deep Research, Flow allowances, and bundled Drive storage."
        )
    elif tier == "free" and role != "unknown":
        lines.append(
            "1. Free-tier boundaries: Do NOT assume paid Colab compute units, monthly API credits, or expanded Drive storage unless a separate subscription is marked active above; use free-tier Colab (best-effort T4) when helpful."
        )
    else:
        lines.append(
            "1. Unverified perks: Until my plan tier and family role are confirmed in Antigravity (`Check which Google AI subscription perks I have`), do not assume paid Colab compute units or monthly API credits are active."
        )
    lines.append(
        "2. Storage & media: Prefer bundled Google Drive storage for large datasets/artifacts over paid third-party buckets, and draft Google Flow / Veo prompts when a UI or demo needs video or audio assets."
    )

    lines.extend([
        "",
        "## Google Drive Bridge Protocol (Gemini App <-> Antigravity)",
        "1. Separate quota pools: You are the Architect & Researcher; Antigravity is the Builder & Tester.",
        "2. Naming plans for Export to Docs: Start every implementation plan or spec with the top-level heading `# [UTA] %s — Plan` so clicking **Share & export -> Export to Docs** creates an easy-to-find Google Doc in My Drive." % project_label,
        "3. Actionable structure: Include `## Goal & Constraints`, `## Checklist` (using `- [ ]` task items), `## Verification Criteria`, and `## Open Risks`.",
        "4. Single-writer boundary: Antigravity treats your exported plan Docs as read-only and publishes build progress, test results, and next-phase review questions to `[UTA] %s - Status.md` in Google Drive. Read that status file (via **+ / Add from Drive** or `@Google Drive`) without trying to overwrite it in place." % project_label,
    ])

    rendered = "\n".join(lines) + "\n"
    leaks = scan_for_secrets(rendered)
    if leaks:
        raise ValueError("Refusing to emit Gemini prompt: secret pattern detected (%s)" % ", ".join(leaks))
    return rendered


def _has_control_chars(value, allow_whitespace=False):
    for ch in value:
        code = ord(ch)
        if allow_whitespace and ch in ("\t", "\n", "\r"):
            continue
        if code < 32 or 0x7F <= code <= 0x9F:
            return True
    return False


def validate_skill_name(name, env=None):
    """Validate a Gemini app / Agent Skills name (kebab-case, 1..64 chars, Windows-safe)."""
    if not isinstance(name, str):
        raise ValueError("skill name must be a non-empty string")
    if _has_control_chars(name):
        raise ValueError("invalid skill name (contains control characters)")
    clean = name.strip()
    if not clean:
        raise ValueError("skill name must not be empty")
    leaks = scan_for_secrets(clean, env=env)
    if leaks:
        raise SecretDetectedError("Refusing to export Gemini skill: secret pattern in skill name (%s)" % ", ".join(leaks))
    if len(clean) > MAX_SKILL_NAME_LEN:
        raise ValueError("invalid skill name (must be at most %d characters)" % MAX_SKILL_NAME_LEN)
    if not SKILL_NAME_RE.match(clean):
        raise ValueError(
            "invalid skill name (use lowercase letters a-z, digits 0-9, and single hyphens only; no leading/trailing hyphens)"
        )
    if clean in WINDOWS_RESERVED_NAMES:
        raise ValueError("invalid skill name (reserved filename on Windows)")
    return clean


def _build_gemini_skill_description(project=None):
    if project:
        proj_short = _truncate_utf8(project, max_bytes=120) or project[:40]
        desc = (
            "Plans architecture, Deep Research, and code reviews for %s using your Google AI "
            "subscription perks and the Google Drive bridge with Antigravity or Gemini CLI. "
            "Use when designing features, creating [UTA] plans for Export to Docs, or reviewing "
            "[UTA] build status handoffs."
        ) % proj_short
    else:
        desc = (
            "Plans architecture, Deep Research, and code reviews using your Google AI "
            "subscription perks and the Google Drive bridge with Antigravity or Gemini CLI. "
            "Use when designing systems, creating [UTA] plans for Export to Docs, or reviewing "
            "[UTA] build status handoffs."
        )
    if len(desc) > MAX_SKILL_DESCRIPTION_LEN:
        desc = desc[: MAX_SKILL_DESCRIPTION_LEN - 3].rstrip() + "..."
    return desc


def render_gemini_skill_markdown(
    ledger_path=DEFAULT_LEDGER,
    skill_name=DEFAULT_GEMINI_SKILL_NAME,
    project=None,
    include_reference_link=False,
    env=None,
):
    """Build a Gemini app upload-ready SKILL.md pre-filled from perks-ledger.md."""
    clean_name = validate_skill_name(skill_name, env=env)
    clean_project = None
    if project is not None:
        if not isinstance(project, str) or not project.strip():
            raise ValueError("project must not be empty")
        if _has_control_chars(project, allow_whitespace=True):
            raise ValueError("invalid project (contains control characters)")
        clean_project = " ".join(project.strip().split())
        proj_leaks = scan_for_secrets(clean_project, env=env)
        if proj_leaks:
            raise SecretDetectedError(
                "Refusing to export Gemini skill: secret pattern in project (%s)" % ", ".join(proj_leaks)
            )

    ledger = parse_ledger(ledger_path, env=env)
    tier = ledger["tier"]
    role = ledger["family_role"]
    confirmed = ledger["confirmed_by_user"]
    bridge_acct = ledger.get("gemini_app_account") or ledger.get("subscription_account")

    tier_labels = {
        "free": "Free Google Account",
        "plus": "Google AI Plus",
        "pro": "Google AI Pro",
        "ultra": "Google AI Ultra",
        "unknown": "Unverified Google AI Plan",
    }
    role_labels = {
        "manager": "Plan Manager",
        "member": "Family Group Member",
        "none": "Individual Subscriber (no family sharing group)",
        "unknown": "Unconfirmed (do not assume manager-only perks until confirmed)",
    }

    description = _build_gemini_skill_description(clean_project)
    heading = (
        "# Use Them All — %s" % clean_project
        if clean_project
        else "# Use Them All (Gemini App Companion)"
    )

    lines = [
        "---",
        "name: %s" % clean_name,
        "description: %s" % json.dumps(description, ensure_ascii=False),
        "---",
        "",
        heading,
        "",
        "Use my confirmed Google AI subscription perks and our Google Drive bridge workflow when we brainstorm, run Deep Research, design architecture, write implementation plans, or review build progress together.",
        "",
        "## Subscription Context",
        "- Plan tier: %s%s" % (
            tier_labels.get(tier, "Unverified Google AI Plan"),
            "" if confirmed and tier != "unknown" else " (not yet fully confirmed in local perks ledger)",
        ),
        "- Family role: %s" % role_labels.get(role, role_labels["unknown"]),
    ]
    if bridge_acct:
        lines.append(
            "- Shared Google Drive account: %s (use this same Google account in the Gemini app and Antigravity / Gemini CLI)"
            % bridge_acct
        )

    if ledger["perks"]:
        lines.append("")
        lines.append("## Recorded Perks Summary")
        for item in ledger["perks"]:
            lines.append("- %s: %s (use for: %s)" % (item["perk"], item["status"], item["use_for"]))

    lines.append("")
    lines.append("## Perk-Aware Planning & Routing Rules")
    if role == "member":
        lines.append(
            "1. Family-member eligibility: Do NOT assume paid Colab compute units or monthly Google Developer Program / Gemini API credits (those are typically plan-manager or individual only). Warn before heavy Google Flow renders or multi-hundred-GB Drive uploads because family pools may be shared."
        )
    elif tier in ("pro", "ultra") and role in ("manager", "none"):
        confirm_note = (
            ""
            if confirmed
            else " (confirm my ledger in Antigravity or Gemini CLI once before burning paid compute units)"
        )
        lines.append(
            "1. Compute & credits: Prefer offloading GPU/ML training, embeddings, and sweeps to Google Colab%s (with auto-disconnect after saving outputs to Drive) and batch/scripted inference to my Gemini API / GCP credits if marked active above, instead of burning local laptop CPU/RAM or recommending new paid vendors."
            % confirm_note
        )
    elif tier == "plus" and role in ("manager", "none"):
        lines.append(
            "1. Compute & credits (Google AI Plus): Do NOT assume paid Colab compute units or monthly Developer Program API credits unless marked active above; use free-tier Colab (best-effort T4) or local execution for compute while leveraging higher Gemini app limits, Deep Research, Flow allowances, and bundled Drive storage."
        )
    elif tier == "free" and role != "unknown":
        lines.append(
            "1. Free-tier boundaries: Do NOT assume paid Colab compute units, monthly API credits, or expanded Drive storage unless a separate subscription is marked active above; use free-tier Colab (best-effort T4) when helpful."
        )
    else:
        lines.append(
            "1. Unverified perks: Until my plan tier and family role are confirmed locally (`Check which Google AI subscription perks I have`), do not assume paid Colab compute units or monthly API credits are active."
        )
    lines.append(
        "2. Separate credit pools: Keep AI Studio Developer Program credits (`GEMINI_API_KEY` on `generativelanguage.googleapis.com`) strictly separate from GCP / Vertex AI credits (`vertexai=True` with Application Default Credentials); never treat them as interchangeable."
    )
    lines.append(
        "3. Storage & media: Prefer bundled Google Drive storage for large datasets/artifacts over paid third-party buckets, and draft Google Flow / Veo / Flow Music prompts when a UI or demo needs video or audio assets."
    )

    if clean_project:
        plan_heading_rule = (
            "Start every implementation plan or spec with the top-level heading `# [UTA] %s — Plan` so clicking **Share & export -> Export to Docs** creates an easy-to-find native Google Doc in My Drive."
            % clean_project
        )
        status_file_rule = (
            "Local agents treat exported plan Docs as read-only and publish build progress, test results, and next-phase questions to `[UTA] %s - Status.md` in Google Drive. Read that status file when attached via **+ / Add from Drive** or `@Google Drive` without trying to overwrite it in place."
            % clean_project
        )
    else:
        plan_heading_rule = (
            "Start every implementation plan or spec with the top-level heading `# [UTA] <Active Project Name> — Plan` (substituting the active project's real name) so clicking **Share & export -> Export to Docs** creates an easy-to-find native Google Doc in My Drive."
        )
        status_file_rule = (
            "Local agents treat exported plan Docs as read-only and publish build progress, test results, and next-phase questions to `[UTA] <Active Project Name> - Status.md` in Google Drive. Read that status file when attached via **+ / Add from Drive** or `@Google Drive` without trying to overwrite it in place."
        )

    lines.extend([
        "",
        "## Google Drive Bridge Protocol (Gemini App <-> Antigravity / Gemini CLI)",
        "1. Separate quota pools: You are the Architect, Researcher, and Reviewer in the Gemini app; Antigravity or Gemini CLI is the local Builder & Tester. Because the Gemini web/mobile app cannot access local files or run local shell tools directly, Google Drive is our handoff channel.",
        "2. Naming plans for Export to Docs: %s" % plan_heading_rule,
        "3. Actionable structure: Include `## Goal & Constraints`, `## Checklist` (using `- [ ]` task items), `## Verification Criteria`, and `## Open Risks`.",
        "4. Single-writer boundary: %s" % status_file_rule,
    ])
    if include_reference_link:
        lines.append(
            "5. Protocol reference: See [references/bridge-protocol.md](references/bridge-protocol.md) for Google Drive export, `.gdoc` pointer, and single-writer handoff details."
        )

    lines.extend([
        "",
        "## Security & Privacy",
        "- Never ask me to paste raw API keys, OAuth tokens, refresh tokens, or passwords into chat or exported Google Docs. Refer only to secret locations (for example `GEMINI_API_KEY` or a Colab Secret name).",
    ])

    rendered = "\n".join(lines) + "\n"
    leaks = scan_for_secrets(rendered, env=env)
    if leaks:
        raise SecretDetectedError(
            "Refusing to export Gemini skill: secret pattern detected (%s)" % ", ".join(leaks)
        )
    body_text = "\n".join(lines[4:]).lstrip("\n")
    if len(body_text) > MAX_SKILL_BODY_CHARS:
        raise ValueError("Generated SKILL.md body exceeds Gemini app 500,000-character limit")
    if len(rendered.encode("utf-8")) >= MAX_SKILL_MD_BYTES:
        raise ValueError("Generated SKILL.md exceeds Gemini app 10 MB file size limit")
    return rendered, ledger


def _gemini_skill_upload_steps(skill_name, fmt, output_path):
    target_label = output_path or ("SKILL.md" if fmt == "md" else ("%s.zip" % skill_name))
    return [
        "Open the Gemini web app (gemini.google.com) and go to Menu -> Customize -> Skills.",
        "Click Add skill -> Upload skill and select %s." % target_label,
        "Invoke it in any chat with /%s or @%s (or let Gemini trigger it automatically)." % (skill_name, skill_name),
        "Legacy / Workspace Gems fallback: if your account uses Gems instead of Skills, run `drive_bridge.py render-gemini-prompt` and paste the output into Gem instructions.",
    ]


def export_gemini_skill_package(
    ledger_path=DEFAULT_LEDGER,
    skill_name=DEFAULT_GEMINI_SKILL_NAME,
    project=None,
    fmt=None,
    output=None,
    workspace=None,
    include_references=True,
    reference_path=BRIDGE_PROTOCOL_REF,
    env=None,
):
    """Export an upload-ready Gemini app Skill (.zip or SKILL.md) pre-filled from perks-ledger.md."""
    clean_name = validate_skill_name(skill_name, env=env)
    if fmt is not None and fmt not in ("zip", "md"):
        raise ValueError("invalid format %r (expected 'zip' or 'md')" % fmt)

    if output is not None:
        if not isinstance(output, str) or not output.strip():
            raise ValueError("--output must not be empty")
        if _has_control_chars(output):
            raise ValueError("invalid --output (contains control characters)")
        out_leaks = scan_for_secrets(output, env=env)
        if out_leaks:
            raise SecretDetectedError(
                "Refusing to export Gemini skill: secret pattern in --output (%s)" % ", ".join(out_leaks)
            )
    if workspace is not None:
        if not isinstance(workspace, str) or not workspace.strip():
            raise ValueError("--workspace must not be empty")
        if _has_control_chars(workspace):
            raise ValueError("invalid --workspace (contains control characters)")
        ws_leaks = scan_for_secrets(workspace, env=env)
        if ws_leaks:
            raise SecretDetectedError(
                "Refusing to export Gemini skill: secret pattern in --workspace (%s)" % ", ".join(ws_leaks)
            )

    resolved_fmt = fmt
    if resolved_fmt is None:
        if output is not None and output.lower().endswith((".md", ".markdown")):
            resolved_fmt = "md"
        elif output is not None or workspace is not None:
            resolved_fmt = "zip"
        else:
            resolved_fmt = "md"

    out_path = None
    if output is not None:
        out_path = os.path.abspath(os.path.expanduser(output))
        out_lower = out_path.lower()
        if fmt == "zip" and out_lower.endswith((".md", ".markdown")):
            raise ValueError(
                "--format zip conflicts with Markdown output filename %r (use a .zip path or --format md)"
                % os.path.basename(out_path)
            )
        if fmt == "md" and out_lower.endswith(".zip"):
            raise ValueError(
                "--format md conflicts with ZIP output filename %r (use SKILL.md or --format zip)"
                % os.path.basename(out_path)
            )
    elif workspace is not None:
        ws_root = os.path.abspath(os.path.expanduser(workspace))
        skill_out_dir = os.path.join(ws_root, DEFAULT_GEMINI_SKILL_ROOT)
        if resolved_fmt == "zip":
            out_path = os.path.join(skill_out_dir, "%s.zip" % clean_name)
        else:
            out_path = os.path.join(skill_out_dir, clean_name, "SKILL.md")
    elif resolved_fmt == "zip":
        raise ValueError(
            "--format zip requires --output <file.zip> or --workspace <dir> (or use --format md to print SKILL.md to stdout)"
        )

    warnings = []
    if out_path is not None:
        if resolved_fmt == "md" and os.path.basename(out_path) != "SKILL.md":
            warnings.append(
                "output filename %r is not 'SKILL.md'; Gemini app standalone Skill uploads require exact filename 'SKILL.md'"
                % os.path.basename(out_path)
            )
        elif resolved_fmt == "zip" and not out_path.lower().endswith(".zip"):
            warnings.append(
                "output filename %r does not end with '.zip'; Gemini app Skill archive uploads expect a '.zip' file"
                % os.path.basename(out_path)
            )

    ref_text = None
    if resolved_fmt == "zip" and include_references:
        if reference_path and os.path.isfile(reference_path):
            try:
                ref_size = os.path.getsize(reference_path)
            except OSError as e:
                warnings.append("skipped reference file (%s)" % redact_secrets(str(e), env=env))
                ref_size = None
            if ref_size is not None:
                if ref_size >= MAX_SKILL_MD_BYTES:
                    raise ValueError(
                        "Reference file %s exceeds Gemini app 10 MB per-file size limit"
                        % os.path.basename(reference_path)
                    )
                try:
                    with open(reference_path, "r", encoding="utf-8-sig") as f:
                        raw_ref = f.read()
                except (OSError, UnicodeError) as e:
                    warnings.append("skipped reference file (%s)" % redact_secrets(str(e), env=env))
                else:
                    if not raw_ref.strip():
                        warnings.append("bridge-protocol.md reference is empty; exporting SKILL.md only")
                    else:
                        ref_text = raw_ref.replace("\r\n", "\n").replace("\r", "\n")
                        if not ref_text.endswith("\n"):
                            ref_text += "\n"
        else:
            warnings.append("bridge-protocol.md reference not found; exporting SKILL.md only")

    if ref_text is not None:
        ref_leaks = scan_for_secrets(ref_text, env=env)
        if ref_leaks:
            raise SecretDetectedError(
                "Refusing to export Gemini skill: secret pattern in reference file (%s)" % ", ".join(ref_leaks)
            )
        if len(ref_text.encode("utf-8")) >= MAX_SKILL_MD_BYTES:
            raise ValueError("Reference file exceeds Gemini app 10 MB per-file size limit")

    skill_md, ledger = render_gemini_skill_markdown(
        ledger_path=ledger_path,
        skill_name=clean_name,
        project=project,
        include_reference_link=(resolved_fmt == "zip" and ref_text is not None),
        env=env,
    )
    if ledger.get("error"):
        warnings.append("could not read perks ledger (%s); exported with unverified plan defaults" % ledger["error"])

    clean_project = " ".join(project.strip().split()) if isinstance(project, str) and project.strip() else None
    bridge_acct = ledger.get("gemini_app_account") or ledger.get("subscription_account")
    ledger_summary = {
        "exists": bool(ledger.get("exists")),
        "tier": ledger.get("tier", "unknown"),
        "family_role": ledger.get("family_role", "unknown"),
        "confirmed_by_user": bool(ledger.get("confirmed_by_user")),
        "bridge_account": bridge_acct,
    }

    if resolved_fmt == "zip":
        entries = [("SKILL.md", skill_md.encode("utf-8"))]
        if ref_text is not None:
            entries.append(("references/bridge-protocol.md", ref_text.encode("utf-8")))
        if len(entries) > MAX_SKILL_ARCHIVE_FILES:
            raise ValueError("Skill archive exceeds Gemini app 100-file limit")
        uncompressed_total = 0
        for arcname, data in entries:
            if len(data) >= MAX_SKILL_MD_BYTES:
                raise ValueError("Archive entry %s exceeds Gemini app 10 MB per-file size limit" % arcname)
            uncompressed_total += len(data)
        if uncompressed_total >= MAX_SKILL_ARCHIVE_BYTES:
            raise ValueError("Skill archive uncompressed content exceeds Gemini app 100 MB folder size limit")

        now_utc = _dt.datetime.now(_dt.timezone.utc)
        zip_dt = (
            max(1980, min(now_utc.year, 2107)),
            now_utc.month,
            now_utc.day,
            now_utc.hour,
            now_utc.minute,
            now_utc.second,
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for arcname, data in entries:
                zi = zipfile.ZipInfo(filename=arcname, date_time=zip_dt)
                zi.compress_type = zipfile.ZIP_DEFLATED
                zi.external_attr = 0o644 << 16
                zf.writestr(zi, data)
        raw_bytes = buf.getvalue()
        if len(raw_bytes) >= MAX_SKILL_ARCHIVE_BYTES:
            raise ValueError("Skill archive exceeds Gemini app 100 MB size limit")

        parent = os.path.dirname(out_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(out_path, "wb") as f:
            f.write(raw_bytes)

        result = {
            "ok": True,
            "format": "zip",
            "skill_name": clean_name,
            "project": clean_project,
            "output": out_path,
            "entries": [name for name, _ in entries],
            "size_bytes": len(raw_bytes),
            "ledger_summary": ledger_summary,
            "upload_steps": _gemini_skill_upload_steps(clean_name, "zip", out_path),
        }
    else:
        raw_bytes = skill_md.encode("utf-8")
        if out_path:
            parent = os.path.dirname(out_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(out_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(skill_md)
        result = {
            "ok": True,
            "format": "md",
            "skill_name": clean_name,
            "project": clean_project,
            "output": out_path,
            "entries": ["SKILL.md"],
            "size_bytes": len(raw_bytes),
            "ledger_summary": ledger_summary,
            "upload_steps": _gemini_skill_upload_steps(clean_name, "md", out_path),
        }
        if out_path is None:
            result["skill_md"] = skill_md

    if warnings:
        result["warnings"] = warnings
    return result


# --------------------------------------------------------------------------
# Read-only Drive search (`find-plans`) & local Markdown plan inspector
# --------------------------------------------------------------------------

def _extract_items_from_gdrive_json(raw_text):
    text = (raw_text or "").strip()
    if not text:
        return []
    try:
        data = json.loads(text)
    except ValueError:
        # Tolerate NDJSON (one JSON object per line) from streaming Go CLIs.
        nd_items = []
        for ln in text.splitlines():
            ln_s = ln.strip()
            if not ln_s:
                continue
            obj = json.loads(ln_s)
            if isinstance(obj, dict):
                nd_items.append(obj)
            else:
                raise ValueError("unexpected JSON structure from gdrive")
        return nd_items

    if data is None:
        return []
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict):
        lower_map = {k.lower(): v for k, v in data.items() if isinstance(k, str)}
        for key in ("files", "items", "results", "data", "entries"):
            if key in lower_map:
                val = lower_map[key]
                if val is None:
                    return []
                if isinstance(val, list):
                    return [x for x in val if isinstance(x, dict)]
        if any(k in lower_map for k in ("id", "fileid", "file_id")) and any(
            k in lower_map for k in ("name", "title")
        ):
            return [data]
    raise ValueError("unexpected JSON structure from gdrive")


def _first_str_field(item, *names):
    for key in names:
        val = item.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    lower_map = {k.lower(): v for k, v in item.items() if isinstance(k, str)}
    for key in names:
        val = lower_map.get(key.lower())
        if isinstance(val, str) and val.strip():
            return val.strip()
    return ""


def _normalize_drive_item(item, source_tag):
    file_id = _first_str_field(item, "id", "ID", "Id", "fileId", "file_id")
    if not file_id or not is_valid_drive_id(file_id):
        return None
    name = _first_str_field(item, "name", "Name", "title", "Title")
    mime = _first_str_field(item, "mimeType", "MimeType", "MIMEType", "mime_type", "type", "Type")
    if item.get("trashed") is True or item.get("Trashed") is True:
        return None
    is_folder = mime in ("application/vnd.google-apps.folder", "folder")
    if is_folder and not any(tok in name.lower() for tok in ("[uta]", "use-them-all", "[aip]", "ai-pilot")):
        return None
    is_doc = mime in ("application/vnd.google-apps.document", "document")
    is_plan_type = (
        is_doc
        or is_folder
        or mime.startswith("text/")
        or mime in ("markdown", "md")
        or name.lower().endswith((".md", ".markdown", ".txt"))
        or not mime
    )
    if source_tag == "recent" and not is_plan_type:
        return None
    is_status_handoff = bool(
        re.search(r"(?:^|\s)[—–-]\s*status(?:\.(?:md|markdown|txt))?$", name, re.I)
    )
    modified = _first_str_field(item, "modifiedTime", "ModifiedTime", "modified_time", "modified", "Modified") or None
    web_url = _first_str_field(item, "webViewLink", "WebViewLink", "url", "URL") or None
    return {
        "id": file_id,
        "name": name,
        "mime_type": mime or None,
        "modified_time": modified,
        "url": web_url,
        "is_google_doc": is_doc,
        "is_status_handoff": is_status_handoff,
        "fetch_hint": (
            "gdrive readonly ls %s --max 50" % file_id
            if is_folder
            else (
                "gdrive readonly export %s <local-plan.md> --format md" % file_id
                if is_doc
                else "gdrive readonly download %s --out <local-plan.md>" % file_id
            )
        ),
        "matched_via": source_tag,
    }


def find_plans(query="[UTA]", account=None, max_results=15, include_recent=True,
               no_drive=False, timeout=30.0, retry_delay=1.0):
    """Search Google Drive read-only for exported Gemini App plans."""
    if no_drive:
        return {"available": False, "reason": "skipped (--no-drive)", "plans": []}
    acct_clean = None
    if account is not None:
        raw_acct = str(account)
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw_acct):
            return {
                "available": False,
                "reason": "invalid account parameter (contains control characters)",
                "plans": [],
            }
        cand_check = raw_acct.strip(" ")
        if cand_check:
            if scan_for_secrets(cand_check):
                return {
                    "available": False,
                    "reason": "invalid account parameter (matches secret pattern; expected account identifier from list_plugin_accounts)",
                    "plans": [],
                }
            if not is_valid_account_id(cand_check):
                return {
                    "available": False,
                    "reason": "invalid account parameter (expected email or safe account identifier from list_plugin_accounts)",
                    "plans": [],
                }
            acct_clean = cand_check
    exe = shutil.which("gdrive")
    if not exe:
        return {
            "available": False,
            "reason": (
                "gdrive CLI not on PATH (initialize the gdrive plugin via its skill, "
                "or ask the user to paste/export the plan locally)"
            ),
            "plans": [],
        }
    max_results = max(1, min(int(max_results), 100))
    env = dict(os.environ)
    if acct_clean:
        env["AGY_ACCOUNT"] = acct_clean

    commands = []
    q = query.strip() if isinstance(query, str) else ""
    if q:
        commands.append(("search", _command_argv(
            exe, "readonly", "search", "--name-contains", q, "--max", str(max_results), "--json"
        )))
    if include_recent or not commands:
        commands.append(("recent", _command_argv(
            exe, "readonly", "recent", "--max", str(max_results), "--json"
        )))

    plans = []
    seen_ids = set()
    errors = []
    succeeded = 0
    saw_rate_limit = False
    saw_auth_error = False

    for tag, argv in commands:
        try:
            r = subprocess.run(
                argv,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                timeout=timeout,
            )
            combined = ((r.stdout or "") + "\n" + (r.stderr or ""))
            if r.returncode != 0 and _is_gdrive_rate_limited(combined):
                if retry_delay and retry_delay > 0:
                    time.sleep(retry_delay)
                r = subprocess.run(
                    argv,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    timeout=timeout,
                )
                combined = ((r.stdout or "") + "\n" + (r.stderr or ""))
        except (subprocess.SubprocessError, OSError) as e:
            errors.append("%s failed: %s" % (tag, redact_secrets(str(e))))
            continue
        if r.returncode != 0:
            if _is_gdrive_rate_limited(combined):
                saw_rate_limit = True
            if _is_gdrive_auth_error(combined):
                saw_auth_error = True
            snippet = redact_secrets(" ".join(combined.split())[:300])
            errors.append("%s exited %s: %s" % (tag, r.returncode, snippet))
            continue
        try:
            raw_items = _extract_items_from_gdrive_json(r.stdout)
        except ValueError as e:
            errors.append("%s output parse failed: %s" % (tag, e))
            continue
        succeeded += 1
        for raw_item in raw_items:
            norm = _normalize_drive_item(raw_item, tag)
            if norm and norm["id"] not in seen_ids:
                seen_ids.add(norm["id"])
                plans.append(norm)

    if succeeded == 0:
        if saw_rate_limit:
            return {
                "available": False,
                "rate_limited": True,
                "auth_required": False,
                "account": acct_clean,
                "reason": (
                    "Google Drive API rate limit exceeded (not a sign-in failure; do NOT ask the user to re-authenticate gdrive — "
                    "check list_plugin_accounts, retry after a brief pause, or export by Doc URL/ID): "
                    + "; ".join(errors)
                ),
                "plans": [],
            }
        return {
            "available": False,
            "rate_limited": False,
            "auth_required": saw_auth_error,
            "account": acct_clean,
            "reason": "; ".join(errors) if errors else "no gdrive queries ran",
            "plans": [],
        }
    # Keep real plan Docs ahead of Antigravity's own `... - Status.md` handoff files.
    plans.sort(key=lambda item: (1 if item.get("is_status_handoff") else 0))

    out = {
        "available": True,
        "account": acct_clean,
        "plans": plans,
    }
    if saw_rate_limit:
        out["rate_limited"] = True
    if errors:
        out["warnings"] = errors
    return out


_GDOCS_ESCAPED_RE = re.compile(r"""\\([!"#$%&'()*+,\-./:;<=>?@\[\\\]^_`{|}~])""")
_NON_SETEXT_LINE_RE = re.compile(r"^(?:[-*+]\s|\d+[.)]\s|>|#|\||={3,}\s*$|-{3,}\s*$)")


def _unescape_gdocs_md(text):
    return _GDOCS_ESCAPED_RE.sub(r"\1", text)


def inspect_plan(path):
    """Inspect an exported Markdown/text plan file and extract structure."""
    expanded = os.path.expanduser(path)
    if not os.path.isfile(expanded):
        return {"ok": False, "error": "Plan file not found: %s" % expanded}
    try:
        with open(expanded, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except UnicodeError:
        return {
            "ok": False,
            "error": "Plan file is not valid UTF-8 text/Markdown (did you download a binary file instead of exporting with `--format md`?)",
        }
    except OSError as e:
        return {"ok": False, "error": "Could not read plan file: %s" % e}

    stripped_all = text.strip()
    if expanded.lower().endswith((".gdoc", ".gsheet", ".gslides")) or (
        stripped_all.startswith("{") and stripped_all.endswith("}") and '"doc_id"' in stripped_all
    ):
        ref = _parse_pointer_file(expanded) if expanded.lower().endswith((".gdoc", ".gsheet", ".gslides")) else {}
        if not ref.get("ok"):
            try:
                obj = json.loads(stripped_all)
                if isinstance(obj, dict) and isinstance(obj.get("doc_id"), str) and is_valid_drive_id(obj["doc_id"].strip()):
                    ref = {"ok": True, "id": obj["doc_id"].strip()}
            except ValueError:
                pass
        err = {
            "ok": False,
            "error": (
                "File is a Google Docs pointer stub without document body; "
                "export it first with `gdrive readonly export <FILE_ID> <out.md> --format md`"
            ),
        }
        if ref.get("id"):
            err["doc_id"] = ref["id"]
        return err

    lines = text.splitlines()
    frontmatter, body_start = _parse_frontmatter(lines)

    headings = []
    checklist = []
    fence_char = None
    fence_len = 0
    skip_next = False
    body_lines = lines[body_start:]

    for i, raw_line in enumerate(body_lines):
        if skip_next:
            skip_next = False
            continue
        s = raw_line.strip()
        if fence_char is not None:
            if re.match(r"^%s{%d,}\s*$" % (re.escape(fence_char), fence_len), s):
                fence_char = None
                fence_len = 0
            continue
        m_fence = re.match(r"^(`{3,}|~{3,})(.*)$", s)
        if m_fence:
            f_seq, info = m_fence.group(1), m_fence.group(2)
            # Per CommonMark, a backtick code fence info string cannot contain backticks.
            if not (f_seq[0] == "`" and "`" in info):
                fence_char = f_seq[0]
                fence_len = len(f_seq)
                continue

        unesc = _unescape_gdocs_md(s)
        m_atx = re.match(r"^(#{1,6})\s+(.+?)\s*#*$", unesc)
        if m_atx:
            headings.append({"level": len(m_atx.group(1)), "text": m_atx.group(2).strip()})
            continue
        if s and i + 1 < len(body_lines) and not _NON_SETEXT_LINE_RE.match(s) and not _NON_SETEXT_LINE_RE.match(unesc):
            nxt = body_lines[i + 1].strip()
            if re.match(r"^={3,}$", nxt):
                headings.append({"level": 1, "text": unesc})
                skip_next = True
                continue
            if re.match(r"^-{3,}$", nxt):
                headings.append({"level": 2, "text": unesc})
                skip_next = True
                continue

        m_task = re.match(r"^(?:[-*+]|\d+[.)])\s+\[([ xX])\]\s+(.+)$", unesc)
        if m_task:
            checklist.append({
                "done": m_task.group(1).lower() == "x",
                "text": m_task.group(2).strip(),
            })
            continue
        m_box = re.match(r"^(?:[-*+]\s+)?([☐☑✅])\s+(.+)$", unesc)
        if m_box:
            checklist.append({
                "done": m_box.group(1) != "☐",
                "text": m_box.group(2).strip(),
            })

    title = (
        frontmatter.get("title")
        or frontmatter.get("project")
        or (headings[0]["text"] if headings else None)
        or os.path.splitext(os.path.basename(expanded))[0]
    )
    return {
        "ok": True,
        "path": os.path.abspath(expanded),
        "title": title,
        "frontmatter": frontmatter,
        "headings": headings,
        "checklist": checklist,
        "checklist_total": len(checklist),
        "checklist_remaining": sum(1 for item in checklist if not item["done"]),
        "line_count": len(lines),
        "char_count": len(text),
    }


# --------------------------------------------------------------------------
# Single-writer handoff builder & local bridge state persistence
# --------------------------------------------------------------------------

def resolve_state_dir(state_dir=None, workspace=None, project=None):
    if state_dir:
        return os.path.abspath(os.path.expanduser(state_dir))
    if not project:
        raise ValueError("either --state-dir or --project must be provided")
    slug = slugify_project(project)
    root = os.path.abspath(os.path.expanduser(workspace or "."))
    return os.path.join(root, DEFAULT_BRIDGE_ROOT, slug)


def load_bridge_state(state_dir):
    state_file = os.path.join(state_dir, "bridge-state.json")
    if not os.path.isfile(state_file):
        return {"exists": False, "state_file": state_file}
    try:
        with open(state_file, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, UnicodeError, ValueError) as e:
        return {"exists": True, "state_file": state_file, "error": str(e)}
    if not isinstance(data, dict):
        return {"exists": True, "state_file": state_file, "error": "bridge-state.json is not a JSON object"}
    data["exists"] = True
    data["state_file"] = state_file
    return data


def save_bridge_state(state_dir, updates):
    existing = load_bridge_state(state_dir)
    merged = {}
    if existing.get("exists") and "error" not in existing:
        for k, v in existing.items():
            if k not in ("exists", "state_file"):
                merged[k] = v
    for k, v in updates.items():
        if v is not None:
            merged[k] = v
    merged["schema"] = "use-them-all/bridge-state/v1"
    merged["updated_at"] = _dt.datetime.now().astimezone().isoformat(timespec="seconds")
    os.makedirs(state_dir, exist_ok=True)
    state_file = os.path.join(state_dir, "bridge-state.json")
    with open(state_file, "w", encoding="utf-8", newline="\n") as f:
        json.dump(merged, f, indent=2, ensure_ascii=False)
        f.write("\n")
    merged["exists"] = True
    merged["state_file"] = state_file
    return merged


def _quote_cli_arg(value, is_windows=False):
    s = str(value)
    if is_windows:
        # PowerShell single-quoted literal (doubles internal single quotes; prevents $var expansion).
        if any(ch in s for ch in ("$", "`", '"', "'")):
            return "'%s'" % s.replace("'", "''")
        return '"%s"' % s
    if any(ch in s for ch in ("$", "`", '"', "\\", "\n")):
        return shlex.quote(s)
    return '"%s"' % s


def _sync_command_hint(status_path, state):
    is_win = platform.system() == "Windows"
    acct = state.get("account")
    if isinstance(acct, str) and is_valid_account_id(acct):
        clean_acct = acct.strip(" ")
        if is_win:
            prefix = '$env:AGY_ACCOUNT = "%s"; ' % clean_acct
        else:
            prefix = "AGY_ACCOUNT=%s " % clean_acct
    else:
        prefix = ""
    status_id = state.get("status_file_id")
    folder_id = state.get("bridge_folder_id")
    quoted_path = _quote_cli_arg(status_path, is_windows=is_win)
    if isinstance(status_id, str) and is_valid_drive_id(status_id):
        return "%sgdrive mutate update %s %s" % (prefix, status_id, quoted_path)
    if isinstance(folder_id, str) and is_valid_drive_id(folder_id):
        return "%sgdrive mutate upload %s --parent %s" % (prefix, quoted_path, folder_id)
    return "%sgdrive mutate upload %s" % (prefix, quoted_path)


def build_handoff_markdown(project, status, summary, completed=None, deviations=None,
                           questions=None, plan_id=None, plan_title=None, env=None):
    if not isinstance(project, str) or not project.strip():
        raise ValueError("project must not be empty")
    if status not in VALID_STATUSES:
        raise ValueError("invalid status %r (expected one of %s)" % (status, ", ".join(VALID_STATUSES)))
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("summary must not be empty")
    if plan_id is not None and not is_valid_drive_id(plan_id):
        raise ValueError("plan_id is not a valid Google Drive ID")

    proj = " ".join(project.strip().split())
    today = _dt.date.today().isoformat()
    fm_lines = [
        "---",
        "schema: use-them-all/bridge-handoff/v1",
        "project: %s" % json.dumps(proj, ensure_ascii=False),
        "writer: antigravity",
        "status: %s" % status,
        "updated: %s" % today,
    ]
    if plan_id:
        fm_lines.append("source_plan_id: %s" % plan_id)
    if isinstance(plan_title, str) and plan_title.strip():
        fm_lines.append("source_plan_title: %s" % json.dumps(" ".join(plan_title.strip().split()), ensure_ascii=False))
    fm_lines.append("---")

    body = [
        "",
        "# [UTA] %s — Build Status & Handoff" % proj,
        "",
        "> Single-writer status file maintained by Antigravity. Read this in the Gemini app (via **+ / Add from Drive** or `@Google Drive`) to plan the next step without editing this file directly.",
        "",
        "## Current Status: `%s`" % status,
        "",
        summary.strip(),
    ]

    def _add_list_section(heading, items):
        clean_items = []
        for x in (items or []):
            if isinstance(x, str) and x.strip():
                norm_lines = [ln.strip() for ln in x.splitlines() if ln.strip()]
                if norm_lines:
                    clean_items.append("\n  ".join(norm_lines))
        if clean_items:
            body.extend(["", "## %s" % heading])
            for item in clean_items:
                body.append("- %s" % item)

    _add_list_section("Completed & Verified", completed)
    _add_list_section("Deviations & Decisions", deviations)
    _add_list_section("Questions / Next Phase for Gemini App", questions)
    body.append("")

    markdown = "\n".join(fm_lines + body)
    leaks = scan_for_secrets(markdown, env=env)
    if leaks:
        raise PermissionError("Refusing to write handoff: secret pattern detected (%s)" % ", ".join(leaks))
    return markdown


# --------------------------------------------------------------------------
# CLI entrypoints
# --------------------------------------------------------------------------

def _cmd_parse_ref(args):
    res = parse_drive_ref(args.ref, allow_local_plan=True)
    _emit_json(res)
    return 0 if res.get("ok") else 1


def _cmd_find_plans(args):
    res = find_plans(
        query=args.query,
        account=args.account,
        max_results=args.max,
        include_recent=not args.no_recent,
        no_drive=args.no_drive,
    )
    _emit_json(res)
    return 0


def _cmd_inspect_plan(args):
    res = inspect_plan(args.path)
    _emit_json(res)
    return 0 if res.get("ok") else 1


def _cmd_render_gemini_prompt(args):
    try:
        prompt = render_gemini_prompt(ledger_path=args.ledger, project=args.project)
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    if args.output:
        out_path = os.path.abspath(os.path.expanduser(args.output))
        try:
            parent = os.path.dirname(out_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(out_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(prompt)
        except OSError as e:
            sys.stderr.write("error: could not write prompt: %s\n" % redact_secrets(str(e)))
            return 1
    if args.json:
        _emit_json({
            "ok": True,
            "output": os.path.abspath(os.path.expanduser(args.output)) if args.output else None,
            "prompt": prompt,
        })
    else:
        _emit_text(prompt)
    return 0


def _cmd_export_gemini_skill(args):
    try:
        res = export_gemini_skill_package(
            ledger_path=args.ledger,
            skill_name=args.skill_name,
            project=args.project,
            fmt=args.format,
            output=args.output,
            workspace=args.workspace,
            include_references=not args.no_references,
        )
    except SecretDetectedError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    except OSError as e:
        sys.stderr.write("error: could not write Gemini skill package: %s\n" % redact_secrets(str(e)))
        return 1

    if args.json or res.get("output"):
        _emit_json(res)
    else:
        _emit_text(res.get("skill_md", ""))
    return 0


def _cmd_render_handoff(args):
    plan_id = None
    if args.plan_ref:
        parsed_ref = parse_drive_ref(args.plan_ref)
        if not parsed_ref.get("ok"):
            sys.stderr.write("error: invalid --plan-ref: %s\n" % parsed_ref.get("error"))
            return 1
        plan_id = parsed_ref["id"]

    state = {}
    state_dir = None
    if args.state_dir or args.workspace:
        try:
            state_dir = resolve_state_dir(
                state_dir=args.state_dir,
                workspace=args.workspace,
                project=args.project,
            )
        except ValueError as e:
            sys.stderr.write("error: %s\n" % e)
            return 1
        state = load_bridge_state(state_dir)

    effective_plan_id = plan_id
    if not effective_plan_id and isinstance(state.get("plan_file_id"), str) and is_valid_drive_id(state["plan_file_id"]):
        effective_plan_id = state["plan_file_id"]
    effective_plan_title = (
        args.plan_title.strip()
        if isinstance(args.plan_title, str) and args.plan_title.strip()
        else (state.get("plan_title") if isinstance(state.get("plan_title"), str) else None)
    )

    try:
        markdown = build_handoff_markdown(
            project=args.project,
            status=args.status,
            summary=args.summary,
            completed=args.completed,
            deviations=args.deviation,
            questions=args.question,
            plan_id=effective_plan_id,
            plan_title=effective_plan_title,
        )
    except PermissionError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1

    out_path = None
    if args.output:
        out_path = os.path.abspath(os.path.expanduser(args.output))
    elif state_dir:
        safe_proj = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", " ".join(args.project.strip().split())).strip(" .")
        safe_proj = _truncate_utf8(safe_proj, max_bytes=120)
        filename = "[UTA] %s - Status.md" % (safe_proj or slugify_project(args.project))
        out_path = os.path.join(state_dir, filename)

    if out_path:
        try:
            parent = os.path.dirname(out_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(out_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(markdown)
        except OSError as e:
            sys.stderr.write("error: could not write handoff: %s\n" % redact_secrets(str(e)))
            return 1

    if state_dir:
        state = save_bridge_state(state_dir, {
            "project": " ".join(args.project.strip().split()),
            "project_slug": slugify_project(args.project),
            "plan_file_id": effective_plan_id,
            "plan_title": effective_plan_title,
            "last_status": args.status,
            "last_handoff_path": out_path,
        })

    if args.json:
        payload = {
            "ok": True,
            "project": " ".join(args.project.strip().split()),
            "project_slug": slugify_project(args.project),
            "status": args.status,
            "output": out_path,
            "state_file": state.get("state_file"),
            "recommended_gdrive_sync": _sync_command_hint(out_path or "<status.md>", state),
        }
        if out_path is None:
            payload["markdown"] = markdown
        _emit_json(payload)
    elif out_path:
        _emit_json({
            "ok": True,
            "output": out_path,
            "state_file": state.get("state_file"),
            "recommended_gdrive_sync": _sync_command_hint(out_path, state),
        })
    else:
        _emit_text(markdown)
    return 0


def _validate_optional_ref(raw, label):
    if raw is None:
        return None
    parsed = parse_drive_ref(raw)
    if not parsed.get("ok"):
        raise ValueError("invalid %s: %s" % (label, parsed.get("error")))
    return parsed["id"]


def _cmd_record_state(args):
    try:
        clean_project = None
        clean_slug = None
        if args.project is not None:
            if not args.project.strip():
                raise ValueError("--project must not be empty")
            clean_project = " ".join(args.project.strip().split())
            clean_slug = slugify_project(clean_project)
        state_dir = resolve_state_dir(
            state_dir=args.state_dir,
            workspace=args.workspace,
            project=clean_project,
        )
        folder_id = _validate_optional_ref(args.bridge_folder, "--bridge-folder")
        plan_id = _validate_optional_ref(args.plan_ref, "--plan-ref")
        status_id = _validate_optional_ref(args.status_file, "--status-file")
        clean_account = None
        if args.account is not None:
            if any(ord(ch) < 32 or ord(ch) == 127 for ch in args.account):
                raise ValueError("invalid --account (contains control characters)")
            stripped_acct = args.account.strip(" ")
            if stripped_acct:
                leaks = scan_for_secrets(stripped_acct)
                if leaks:
                    raise PermissionError(
                        "Refusing to save bridge state: secret pattern in --account (%s)" % ", ".join(leaks)
                    )
                if not is_valid_account_id(stripped_acct):
                    raise ValueError(
                        "invalid --account (expected an email or safe account identifier from list_plugin_accounts)"
                    )
                clean_account = stripped_acct
        if args.status and args.status not in VALID_STATUSES:
            raise ValueError("invalid --status %r" % args.status)
        clean_plan_title = (
            " ".join(args.plan_title.strip().split())
            if isinstance(args.plan_title, str) and args.plan_title.strip()
            else None
        )
        for field_label, field_val in (("project", clean_project), ("plan-title", clean_plan_title)):
            leaks = scan_for_secrets(field_val or "")
            if leaks:
                raise PermissionError(
                    "Refusing to save bridge state: secret pattern in --%s (%s)" % (field_label, ", ".join(leaks))
                )
    except PermissionError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1

    updates = {
        "project": clean_project,
        "project_slug": clean_slug,
        "account": clean_account,
        "bridge_folder_id": folder_id,
        "plan_file_id": plan_id,
        "plan_title": clean_plan_title,
        "status_file_id": status_id,
        "last_status": args.status,
    }
    saved = save_bridge_state(state_dir, updates)
    saved["recommended_gdrive_sync"] = _sync_command_hint(
        saved.get("last_handoff_path") or os.path.join(state_dir, "status.md"),
        saved,
    )
    _emit_json(saved)
    return 0


def _cmd_show_state(args):
    try:
        state_dir = resolve_state_dir(
            state_dir=args.state_dir,
            workspace=args.workspace,
            project=args.project,
        )
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    state = load_bridge_state(state_dir)
    if state.get("exists") and "error" not in state:
        state["recommended_gdrive_sync"] = _sync_command_hint(
            state.get("last_handoff_path") or os.path.join(state_dir, "status.md"),
            state,
        )
    _emit_json(state)
    return 0 if "error" not in state else 1


def build_parser():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="subcommand")
    sub.required = True

    p_ref = sub.add_parser("parse-ref", help="extract and validate a Drive/Docs ID from a URL, ID, or .gdoc pointer")
    p_ref.add_argument("ref", help="Google Docs/Drive/Colab URL, local .gdoc/.gsheet/.gslides path, or bare file ID")
    p_ref.set_defaults(func=_cmd_parse_ref)

    p_find = sub.add_parser("find-plans", help="search Google Drive read-only for exported Gemini app plans")
    p_find.add_argument("--query", default="[UTA]", help="name substring to search for (default: %(default)s)")
    p_find.add_argument("--account", help="connected gdrive account identifier (email or slug from list_plugin_accounts) for AGY_ACCOUNT")
    p_find.add_argument("--max", type=int, default=15, help="max items per query (default: %(default)s)")
    p_find.add_argument("--no-recent", action="store_true", help="skip fallback `gdrive readonly recent` listing")
    p_find.add_argument("--no-drive", action="store_true", help="skip calling gdrive CLI")
    p_find.set_defaults(func=_cmd_find_plans)

    p_insp = sub.add_parser("inspect-plan", help="parse an exported Markdown/text plan file")
    p_insp.add_argument("path", help="path to local exported Markdown/text plan")
    p_insp.set_defaults(func=_cmd_inspect_plan)

    p_gem = sub.add_parser("render-gemini-prompt", help="render a zero-placeholder Gemini app / legacy Gem prompt from the ledger")
    p_gem.add_argument("--ledger", default=DEFAULT_LEDGER, help="perks ledger path (default: %(default)s)")
    p_gem.add_argument("--project", help="optional project name for plan/status file naming")
    p_gem.add_argument("--output", help="optional file path to write the rendered prompt")
    p_gem.add_argument("--json", action="store_true", help="emit JSON wrapper instead of plain text")
    p_gem.set_defaults(func=_cmd_render_gemini_prompt)

    p_skill = sub.add_parser("export-gemini-skill", help="export an upload-ready Gemini app Skill package (.zip or SKILL.md)")
    p_skill.add_argument("--ledger", default=DEFAULT_LEDGER, help="perks ledger path (default: %(default)s)")
    p_skill.add_argument("--skill-name", default=DEFAULT_GEMINI_SKILL_NAME,
                         help="kebab-case Gemini Skill name, 1..64 chars (default: %(default)s)")
    p_skill.add_argument("--project", help="optional project name to scope [UTA] plan/status conventions")
    p_skill.add_argument("--format", choices=("zip", "md"),
                         help="output format: 'zip' (SKILL.md + references/) or standalone 'md' (inferred from --output if omitted)")
    p_skill.add_argument("--output", help="explicit output file path (e.g. use-them-all.zip or SKILL.md)")
    p_skill.add_argument("--workspace", help="workspace root (writes to <workspace>/.use-them-all/gemini-skill/)")
    p_skill.add_argument("--no-references", action="store_true",
                         help="for zip output, omit references/bridge-protocol.md and bundle SKILL.md only")
    p_skill.add_argument("--json", action="store_true", help="always emit JSON summary")
    p_skill.set_defaults(func=_cmd_export_gemini_skill)

    p_ho = sub.add_parser("render-handoff", help="render a secret-checked single-writer status/review Markdown handoff")
    p_ho.add_argument("--project", required=True, help="project name")
    p_ho.add_argument("--status", default="ready-for-review", choices=VALID_STATUSES,
                      help="handoff status (default: %(default)s)")
    p_ho.add_argument("--summary", required=True, help="concise summary of current implementation/review state")
    p_ho.add_argument("--completed", action="append", default=[], help="completed/verified item (repeatable)")
    p_ho.add_argument("--deviation", action="append", default=[], help="deviation or architectural decision (repeatable)")
    p_ho.add_argument("--question", action="append", default=[], help="question or next-phase prompt for Gemini app (repeatable)")
    p_ho.add_argument("--plan-ref", help="source Gemini plan Drive/Docs URL or file ID")
    p_ho.add_argument("--plan-title", help="source Gemini plan title")
    p_ho.add_argument("--output", help="explicit output Markdown path")
    p_ho.add_argument("--state-dir", help="explicit directory for bridge-state.json and default status file")
    p_ho.add_argument("--workspace", help="workspace root (stores state under <workspace>/.use-them-all/bridge/<slug>/)")
    p_ho.add_argument("--json", action="store_true", help="always emit JSON summary")
    p_ho.set_defaults(func=_cmd_render_handoff)

    p_rec = sub.add_parser("record-state", help="record Drive file/folder IDs for a bridged project")
    p_rec.add_argument("--project", help="project name (required unless --state-dir is given)")
    p_rec.add_argument("--state-dir", help="explicit bridge state directory")
    p_rec.add_argument("--workspace", help="workspace root (default: current directory)")
    p_rec.add_argument("--account", help="connected gdrive account identifier (email or slug from list_plugin_accounts) used for this bridge")
    p_rec.add_argument("--bridge-folder", help="Drive folder URL or ID for use-them-all-bridge")
    p_rec.add_argument("--plan-ref", help="source plan Docs/Drive URL or file ID")
    p_rec.add_argument("--plan-title", help="source plan title")
    p_rec.add_argument("--status-file", help="Drive file URL or ID of the uploaded status Markdown file")
    p_rec.add_argument("--status", choices=VALID_STATUSES, help="current handoff status")
    p_rec.set_defaults(func=_cmd_record_state)

    p_show = sub.add_parser("show-state", help="inspect saved bridge state for a project")
    p_show.add_argument("--project", help="project name (required unless --state-dir is given)")
    p_show.add_argument("--state-dir", help="explicit bridge state directory")
    p_show.add_argument("--workspace", help="workspace root (default: current directory)")
    p_show.set_defaults(func=_cmd_show_state)

    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
