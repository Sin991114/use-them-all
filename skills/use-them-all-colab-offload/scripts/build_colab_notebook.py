#!/usr/bin/env python3
"""Build, validate, and launch self-contained Google Colab (.ipynb) workloads.

Subcommands:
  check-eligibility  Check paid Colab eligibility and recommended tier settings from perks-ledger.md.
  build              Package Python scripts/snippets into a valid, secret-checked Colab .ipynb notebook.
  validate           Validate an .ipynb file's structure, Python syntax, Colab metadata, and secret safety.
  colab-url          Convert a Google Drive file URL or ID into a direct Colab launch URL.

Never embeds or prints secrets. Enforces `drive.flush_and_unmount()` before
`runtime.unassign()` inside a `finally:` block by default so checkpoints flush
cleanly to Google Drive and crashed runs do not leave GPUs idle.

Standard library only. Python 3.8+.
"""

import argparse
import ast
import datetime as _dt
import hashlib
import json
import os
import platform
import posixpath
import re
import shlex
import sys
import urllib.parse

DEFAULT_LEDGER = os.path.join("~", ".gemini", "use-them-all", "perks-ledger.md")
LEGACY_LEDGER = os.path.join("~", ".gemini", "google-ai-pilot", "perks-ledger.md")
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
VALID_GPUS = ("T4", "L4", "A100", "V100", "H100", "NONE")
VALID_ACCELERATORS = ("AUTO", "GPU", "TPU", "NONE")
VALID_TIERS = {"free", "plus", "pro", "ultra", "unknown"}
VALID_ROLES = {"manager", "member", "none", "unknown"}
MAX_EMBED_BYTES = 2 * 1024 * 1024  # 2 MiB per embedded source/helper file

GOOGLE_HOSTS = {
    "drive.google.com",
    "drive.usercontent.google.com",
    "docs.google.com",
    "colab.research.google.com",
}

DRIVE_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{9,199}$")
EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
COLAB_SECRET_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,127}$")
PIP_SPEC_BAD_RE = re.compile(r"[\r\n\x00]")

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
# Output & security helpers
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


def is_valid_drive_id(value):
    return isinstance(value, str) and bool(DRIVE_ID_RE.match(value))


# --------------------------------------------------------------------------
# Eligibility check against perks-ledger.md (read-only)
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


def _parse_frontmatter(lines):
    """Extract validated YAML frontmatter `(dict, body_start_idx)`."""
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
        if candidate and re.match(r"^\s+-\s+", raw):
            continue
        return {}, 0
    return {}, 0


def _ledger_marks_colab_paid_active(body_lines):
    for raw in body_lines:
        s = raw.strip()
        if not s.startswith("|"):
            continue
        cells = [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", s.strip("|"))]
        if len(cells) >= 2 and "colab" in cells[0].lower():
            if re.match(r"^active\b", cells[1], re.I):
                return True
    return False


def _resolve_ledger_path(ledger_path, legacy_path=LEGACY_LEDGER):
    expanded = os.path.expanduser(ledger_path)
    default_expanded = os.path.expanduser(DEFAULT_LEDGER)
    if (
        not os.path.isfile(expanded)
        and os.path.normcase(os.path.realpath(expanded)) == os.path.normcase(os.path.realpath(default_expanded))
    ):
        legacy_expanded = os.path.expanduser(legacy_path)
        if os.path.isfile(legacy_expanded):
            return legacy_expanded, True
    return expanded, False


def check_colab_eligibility(ledger_path=DEFAULT_LEDGER, today=None):
    """Read perks-ledger.md (read-only) and return Colab eligibility & tier advice."""
    expanded, used_legacy = _resolve_ledger_path(ledger_path)
    today = today or _dt.date.today()
    if not os.path.isfile(expanded):
        return {
            "ledger_path": expanded,
            "ledger_exists": False,
            "ledger_stale": True,
            "confirmed_by_user": False,
            "tier": "unknown",
            "family_role": "unknown",
            "subscription_account": None,
            "paid_colab_eligible": None,
            "mode": "unverified",
            "recommended_gpu": "T4",
            "smoke_test_first": True,
            "auto_disconnect": True,
            "note": "Perks ledger does not exist yet; run use-them-all-perks-onboarding or confirm tier and family role before assuming paid Colab compute units.",
        }
    try:
        with open(expanded, "r", encoding="utf-8-sig") as f:
            text = f.read()
    except (OSError, UnicodeError) as e:
        err_out = {
            "ledger_path": expanded,
            "ledger_exists": True,
            "ledger_stale": True,
            "error": redact_secrets(str(e)),
            "confirmed_by_user": False,
            "tier": "unknown",
            "family_role": "unknown",
            "subscription_account": None,
            "paid_colab_eligible": None,
            "mode": "unverified",
            "recommended_gpu": "T4",
            "smoke_test_first": True,
            "auto_disconnect": True,
            "note": "Could not read perks ledger; treat paid Colab compute units as unverified.",
        }
        if used_legacy:
            err_out["legacy_fallback"] = True
            err_out["canonical_path"] = os.path.expanduser(DEFAULT_LEDGER)
        return err_out

    lines = text.splitlines()
    fm, body_start = _parse_frontmatter(lines)

    tier = fm.get("tier", "unknown").lower()
    if tier not in VALID_TIERS:
        tier = "unknown"
    role = fm.get("family_role", "unknown").lower()
    if role not in VALID_ROLES:
        role = "unknown"
    confirmed = fm.get("confirmed_by_user", "").lower() == "true"
    acct = _extract_valid_account(fm.get("subscription_account", ""))

    ledger_stale = True
    next_check_raw = fm.get("next_check", "")
    m_date = re.match(r"^(\d{4}-\d{2}-\d{2})(?=$|[\s\"'#T])", next_check_raw)
    if m_date:
        try:
            ledger_stale = _dt.date.fromisoformat(m_date.group(1)) <= today
        except ValueError:
            ledger_stale = True

    colab_table_active = _ledger_marks_colab_paid_active(lines[body_start:])

    if role == "member":
        eligible = False
        mode = "ineligible_family_member"
        rec_gpu = "T4"
        smoke = True
        note = (
            "Paid Google AI Colab compute units belong to the individual subscriber or family plan manager, "
            "not family group members. Offer free-tier Colab (T4, shorter session limits) or local execution unless the user has a separate Colab subscription."
        )
    elif tier == "free":
        eligible = False
        mode = "free_tier"
        rec_gpu = "T4"
        smoke = True
        note = "Account is on the free tier; only free-tier Colab (best-effort T4, no background execution) is available."
    elif tier == "plus" and role in ("manager", "none"):
        if colab_table_active:
            eligible = True
            mode = "frugal_pro"
            rec_gpu = "T4"
            smoke = True
            note = "Colab paid tier is marked active in the ledger: run a quick local dry-run first, default to T4/L4 to conserve compute units, and keep auto-disconnect enabled."
        else:
            eligible = False
            mode = "plus_tier"
            rec_gpu = "T4"
            smoke = True
            note = (
                "Google AI Plus does not include paid Colab compute units by default; "
                "use free-tier Colab (best-effort T4, shorter session limits) or local execution unless the user holds a separate Colab subscription."
            )
        if not confirmed:
            note += " (Ledger is not yet confirmed by user.)"
    elif tier == "pro" and role in ("manager", "none"):
        eligible = True
        mode = "frugal_pro"
        rec_gpu = "T4"
        smoke = True
        note = "Google AI Pro eligible: run a quick local dry-run first when possible, default to T4/L4 to conserve compute units, and keep auto-disconnect enabled."
        if not confirmed:
            note += " (Ledger is not yet confirmed by user; confirm once before burning paid compute units.)"
    elif tier == "ultra" and role in ("manager", "none"):
        eligible = True
        mode = "full_ultra"
        rec_gpu = "L4"
        smoke = False
        note = "Google AI Ultra eligible: offload full GPU sweeps/training (L4/A100/H100), stream checkpoints to Drive, and auto-disconnect on completion."
        if not confirmed:
            note += " (Ledger is not yet confirmed by user; confirm once before burning paid compute units.)"
    else:
        eligible = None
        mode = "unverified"
        rec_gpu = "T4"
        smoke = True
        note = "Tier or family role is unconfirmed in the ledger; confirm before assuming paid Colab compute units or premium GPUs."

    if ledger_stale is True:
        note += " (Ledger next_check is due; refresh via use-them-all-perks-onboarding.)"

    res = {
        "ledger_path": expanded,
        "ledger_exists": True,
        "ledger_stale": ledger_stale,
        "confirmed_by_user": confirmed,
        "tier": tier,
        "family_role": role,
        "subscription_account": acct,
        "paid_colab_eligible": eligible,
        "mode": mode,
        "recommended_gpu": rec_gpu,
        "smoke_test_first": smoke,
        "auto_disconnect": True,
        "note": note,
    }
    if used_legacy:
        res["legacy_fallback"] = True
        res["canonical_path"] = os.path.expanduser(DEFAULT_LEDGER)
    return res


# --------------------------------------------------------------------------
# Path & Colab URL helpers
# --------------------------------------------------------------------------

def sanitize_rel_posix_path(raw_path, label="path"):
    """Validate a clean relative POSIX path without .. traversal or drive letters."""
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("%s must not be empty" % label)
    s = raw_path.strip().replace("\\", "/")
    if any(ord(ch) < 32 for ch in s):
        raise ValueError("%s contains control characters" % label)
    if s.startswith("/") or re.match(r"^[A-Za-z]:", s):
        raise ValueError("%s must be a relative path (got %r)" % (label, redact_secrets(raw_path)))
    parts = [seg for seg in s.split("/") if seg]
    if not parts:
        raise ValueError("%s must not be empty" % label)
    for seg in parts:
        if seg in (".", ".."):
            raise ValueError("%s must not contain '.' or '..' traversal segments (got %r)" % (label, redact_secrets(raw_path)))
        if ":" in seg:
            raise ValueError("%s must not contain ':' in path segments (got %r)" % (label, redact_secrets(raw_path)))
    return posixpath.join(*parts)


def split_bundle_spec(spec):
    """Split 'LOCAL_SRC[:REL_DEST]' safely on both POSIX and Windows drive paths."""
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError("bundle file spec must not be empty")
    s = spec.strip()
    is_win_drive = (
        len(s) >= 2
        and s[0].isalpha()
        and s[1] == ":"
        and (len(s) == 2 or s[2] in ("/", "\\"))
    )
    colon_idx = s.rfind(":")
    # Preserve Windows 'C:\...' or 'C:/...' when the only ':' is the drive letter at index 1.
    if colon_idx > 1 or (colon_idx == 1 and not is_win_drive) or colon_idx == 0:
        src = s[:colon_idx].strip()
        dest = s[colon_idx + 1:].strip()
        if not src or not dest:
            raise ValueError("invalid --bundle-file spec %r (expected SRC or SRC:REL_DEST)" % redact_secrets(spec))
        return src, sanitize_rel_posix_path(dest, label="bundle destination")
    src = s
    norm_src = src.replace("\\", "/").rstrip("/")
    base = norm_src.rsplit("/", 1)[-1] if norm_src else ""
    if not base or re.match(r"^[A-Za-z]:$", base):
        raise ValueError("could not determine filename from --bundle-file %r" % redact_secrets(spec))
    return src, sanitize_rel_posix_path(base, label="bundle destination")


def parse_colab_drive_url(raw):
    """Extract a file ID from a Drive/Colab file URL or bare ID and return Colab URL."""
    if not isinstance(raw, str) or not raw.strip():
        return {"ok": False, "error": "Empty Drive file reference"}
    s = raw.strip()
    file_id = None
    if s.startswith(("http://", "https://")) or "://" in s:
        try:
            parsed = urllib.parse.urlparse(s)
        except ValueError as e:
            return {"ok": False, "error": "Malformed URL: %s" % e}
        if parsed.scheme not in ("http", "https"):
            return {"ok": False, "error": "Unsupported URL scheme %r" % parsed.scheme}
        host = (parsed.hostname or "").lower()
        if host not in GOOGLE_HOSTS:
            return {
                "ok": False,
                "error": "Unsupported host %r; expected drive.google.com or colab.research.google.com" % host,
            }
        path = parsed.path or ""
        if host == "docs.google.com":
            return {
                "ok": False,
                "error": "Expected a Colab notebook (.ipynb) file URL or ID, got a Google Docs/Sheets/Slides URL",
            }
        if host == "colab.research.google.com":
            m = re.search(r"/drive/([^/?#]+)", path)
            if m:
                file_id = m.group(1)
            elif parsed.fragment:
                frag_qs = urllib.parse.parse_qs(parsed.fragment)
                frag_ids = frag_qs.get("fileId") or frag_qs.get("fileid") or []
                if frag_ids:
                    file_id = frag_ids[0]
        elif host in ("drive.google.com", "drive.usercontent.google.com"):
            if re.search(r"/(?:drive/(?:u/\d+/)?)?folders/[^/?#]+", path):
                return {"ok": False, "error": "Expected a Colab notebook file ID, got a Google Drive folder URL"}
            m_file = re.search(r"/(?:drive/u/\d+/)?file/(?:u/\d+/)?d/([^/?#]+)", path)
            if m_file:
                file_id = m_file.group(1)
            else:
                ids = (urllib.parse.parse_qs(parsed.query or "").get("id") or [])
                if ids:
                    file_id = ids[0]
        if not file_id:
            return {"ok": False, "error": "Could not extract notebook file ID from URL"}
    else:
        file_id = s

    if not is_valid_drive_id(file_id):
        return {"ok": False, "error": "Invalid Google Drive file ID format"}
    return {
        "ok": True,
        "id": file_id,
        "colab_url": "https://colab.research.google.com/drive/%s" % file_id,
    }


# --------------------------------------------------------------------------
# Notebook builder & validator
# --------------------------------------------------------------------------

def _to_ipynb_lines(text):
    if not text:
        return []
    out = text.splitlines(keepends=True)
    if out and not out[-1].endswith("\n"):
        out[-1] = out[-1] + "\n"
    return out


def _make_markdown_cell(text):
    return {
        "cell_type": "markdown",
        "metadata": {},
        "source": _to_ipynb_lines(text),
    }


def _make_code_cell(code_text):
    ast.parse(code_text)
    return {
        "cell_type": "code",
        "execution_count": None,
        "metadata": {},
        "outputs": [],
        "source": _to_ipynb_lines(code_text),
    }


def _read_utf8_source_file(path, label):
    expanded = os.path.expanduser(path)
    if not os.path.isfile(expanded):
        raise ValueError("%s not found: %s" % (label, expanded))
    size = os.path.getsize(expanded)
    if size > MAX_EMBED_BYTES:
        raise ValueError(
            "%s (%s bytes) exceeds %s-byte notebook embed limit; upload large datasets/weights to Google Drive via gdrive instead"
            % (expanded, size, MAX_EMBED_BYTES)
        )
    try:
        with open(expanded, "r", encoding="utf-8-sig") as f:
            return f.read()
    except UnicodeError:
        raise ValueError("%s is not valid UTF-8 text: %s" % (label, expanded))


def _is_forbidden_pip_token(tok):
    if tok in ("-e", "--editable", "-r", "--requirement", "-c", "--constraint", ".", ".."):
        return True
    if tok.startswith(("--editable=", "--requirement=", "--constraint=")):
        return True
    if not tok.startswith("--") and (
        tok.startswith("-e") or tok.startswith("-r") or tok.startswith("-c")
    ):
        return True
    if tok.startswith(("./", "../", ".\\", "..\\", "/", "\\", "~")):
        return True
    if re.match(r"^[A-Za-z]:[/\\]", tok):
        return True
    if "file:" in tok.lower():
        return True
    return False


def _parse_pip_entry(raw_entry, source_label):
    s = raw_entry.strip()
    if PIP_SPEC_BAD_RE.search(s):
        raise ValueError("invalid pip requirement %r" % redact_secrets(raw_entry))
    for raw_tok in s.split():
        if _is_forbidden_pip_token(raw_tok.strip("\"'")):
            raise ValueError(
                "Local filesystem or nested requirement %r in %s will not resolve inside remote Colab; "
                "flatten requirement files and use --bundle-file for local modules"
                % (redact_secrets(s), source_label)
            )
    try:
        tokens = shlex.split(s, posix=True)
    except ValueError as e:
        raise ValueError("invalid pip requirement %r in %s: %s" % (redact_secrets(raw_entry), source_label, redact_secrets(str(e))))
    if not tokens:
        return []
    for tok in tokens:
        if _is_forbidden_pip_token(tok):
            raise ValueError(
                "Local filesystem or nested requirement %r in %s will not resolve inside remote Colab; "
                "flatten requirement files and use --bundle-file for local modules"
                % (redact_secrets(s), source_label)
            )
    # Split pip CLI flags (e.g. `--extra-index-url https://...`) or `--hash=...` lines into
    # discrete subprocess argv elements while preserving PEP 508 requirement strings intact.
    if s.startswith("-") or " --" in s:
        return tokens
    return [s]


def _join_continued_lines(text):
    joined = []
    buf = ""
    for raw_line in text.splitlines():
        line = re.sub(r"\s+#.*$", "", raw_line)
        if line.lstrip().startswith("#"):
            continue
        rstripped = line.rstrip()
        if rstripped.endswith("\\"):
            buf += rstripped[:-1] + " "
        else:
            joined.append(buf + rstripped)
            buf = ""
    if buf.strip():
        joined.append(buf)
    return joined


def _load_pip_specs(pip_list, requirements_path, env=None):
    specs = []
    for item in (pip_list or []):
        if not isinstance(item, str) or not item.strip():
            continue
        leaks = scan_for_secrets(item, env=env)
        if leaks:
            raise PermissionError("Refusing to embed pip package spec: secret pattern detected (%s)" % ", ".join(leaks))
        specs.extend(_parse_pip_entry(item, "--pip"))
    if requirements_path:
        req_text = _read_utf8_source_file(requirements_path, "requirements file")
        leaks = scan_for_secrets(req_text, env=env)
        if leaks:
            raise PermissionError("Refusing to embed requirements: secret pattern detected (%s)" % ", ".join(leaks))
        for raw_line in _join_continued_lines(req_text):
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            specs.extend(_parse_pip_entry(line, requirements_path))
    for spec in specs:
        leaks = scan_for_secrets(spec, env=env)
        if leaks:
            raise PermissionError("Refusing to embed pip package spec: secret pattern detected (%s)" % ", ".join(leaks))
    return specs


def _format_lines_tuple(text):
    lines = text.splitlines(keepends=True)
    if not lines:
        return "()"
    formatted = ",\n        ".join(json.dumps(line, ensure_ascii=False) for line in lines)
    if len(lines) == 1:
        return "(\n        %s,\n    )" % formatted
    return "(\n        %s,\n    )" % formatted


def build_notebook_dict(
    title,
    notebook_filename="workload.ipynb",
    scripts=None,
    codes=None,
    script_args=None,
    bundle_files=None,
    gpu="T4",
    accelerator="AUTO",
    high_ram=False,
    pip_packages=None,
    requirements_path=None,
    mount_drive=None,
    drive_output_dir=None,
    colab_secrets=None,
    keep_alive=False,
    syntax_check=True,
    env=None,
):
    scripts = list(scripts or [])
    codes = list(codes or [])
    script_args = [str(a) for a in (script_args or [])]
    bundle_files = list(bundle_files or [])
    colab_secrets = list(colab_secrets or [])

    if not scripts and not codes:
        raise ValueError("at least one --script or --code workload must be provided")
    if not isinstance(title, str) or not title.strip():
        raise ValueError("notebook title must not be empty")
    clean_title = " ".join(title.strip().split())

    gpu_norm = (gpu or "T4").strip().upper()
    if gpu_norm not in VALID_GPUS:
        raise ValueError("unsupported --gpu %r (expected one of %s)" % (gpu, ", ".join(VALID_GPUS)))
    accel_norm = (accelerator or "AUTO").strip().upper()
    if accel_norm not in VALID_ACCELERATORS:
        raise ValueError("unsupported --accelerator %r (expected one of %s)" % (accelerator, ", ".join(VALID_ACCELERATORS)))
    if accel_norm == "AUTO":
        accel_norm = "NONE" if gpu_norm == "NONE" else "GPU"
    if accel_norm == "GPU" and gpu_norm == "NONE":
        gpu_norm = "T4"

    clean_drive_dir = None
    if drive_output_dir is not None and str(drive_output_dir).strip():
        raw_drive_dir = str(drive_output_dir)
        leaks = scan_for_secrets(raw_drive_dir, env=env)
        if leaks:
            raise PermissionError(
                "Refusing to build notebook: secret pattern in --drive-output-dir (%s)" % ", ".join(leaks)
            )
        clean_drive_dir = sanitize_rel_posix_path(raw_drive_dir, label="--drive-output-dir")
    use_drive = bool(clean_drive_dir) if mount_drive is None else bool(mount_drive)
    if use_drive and not clean_drive_dir:
        ascii_slug = re.sub(r"[^a-z0-9]+", "-", clean_title.lower()).strip("-")
        has_non_ascii = any(ord(ch) > 127 and ch.isalnum() for ch in clean_title)
        digest = hashlib.sha256(clean_title.lower().encode("utf-8")).hexdigest()[:8]
        if not ascii_slug:
            slug = "colab-job-%s" % digest
        elif has_non_ascii:
            slug = "%s-%s" % (ascii_slug[:36].rstrip("-"), digest)
        else:
            slug = ascii_slug[:48].rstrip("-")
        clean_drive_dir = "use-them-all-artifacts/%s" % slug

    clean_secrets = []
    for sec in colab_secrets:
        raw_sec = sec if isinstance(sec, str) else str(sec)
        leaks = scan_for_secrets(raw_sec, env=env)
        if leaks:
            raise PermissionError(
                "Refusing to build notebook: secret pattern in --colab-secret (%s); pass only the secret identifier NAME, never a secret value"
                % ", ".join(leaks)
            )
        s = raw_sec.strip() if isinstance(sec, str) else ""
        if not COLAB_SECRET_NAME_RE.match(s):
            raise ValueError(
                "invalid --colab-secret name (expected identifier letters/digits/underscore/hyphen, never a secret value)"
            )
        if s not in clean_secrets:
            clean_secrets.append(s)

    pip_specs = _load_pip_specs(pip_packages, requirements_path, env=env)

    # Scan title & CLI script args for accidental secrets.
    for piece_label, piece_text in (("title", clean_title), ("script arguments", "\n".join(script_args))):
        leaks = scan_for_secrets(piece_text, env=env)
        if leaks:
            raise PermissionError("Refusing to build notebook: secret pattern in %s (%s)" % (piece_label, ", ".join(leaks)))

    bundled_entries = []
    used_rel_paths = set()
    for spec in bundle_files:
        leaks = scan_for_secrets(str(spec), env=env)
        if leaks:
            raise PermissionError("Refusing to build notebook: secret pattern in --bundle-file (%s)" % ", ".join(leaks))
        src_path, rel_dest = split_bundle_spec(spec)
        if rel_dest in used_rel_paths:
            raise ValueError("duplicate embedded file destination %r" % rel_dest)
        content = _read_utf8_source_file(src_path, "bundled file")
        leaks = scan_for_secrets(content, env=env)
        if leaks:
            raise PermissionError(
                "Refusing to embed %s: secret pattern detected (%s). Store secrets in Colab Secrets (`google.colab.userdata`) instead."
                % (rel_dest, ", ".join(leaks))
            )
        used_rel_paths.add(rel_dest)
        bundled_entries.append((rel_dest, content))

    workload_entries = []
    for s_path in scripts:
        leaks = scan_for_secrets(str(s_path), env=env)
        if leaks:
            raise PermissionError("Refusing to build notebook: secret pattern in --script (%s)" % ", ".join(leaks))
        raw_base = s_path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        base_name = sanitize_rel_posix_path(raw_base, label="script filename")
        rel_name = base_name
        counter = 2
        while rel_name in used_rel_paths:
            stem, ext = os.path.splitext(base_name)
            rel_name = "%s_%d%s" % (stem, counter, ext)
            counter += 1
        content = _read_utf8_source_file(s_path, "script")
        leaks = scan_for_secrets(content, env=env)
        if leaks:
            raise PermissionError(
                "Refusing to embed script %s: secret pattern detected (%s). Use --colab-secret NAME and read `os.environ[NAME]` instead."
                % (base_name, ", ".join(leaks))
            )
        if syntax_check:
            try:
                ast.parse(content, filename=base_name)
            except SyntaxError as e:
                raise ValueError("Python syntax error in %s (line %s): %s" % (s_path, e.lineno, e.msg))
        used_rel_paths.add(rel_name)
        workload_entries.append((rel_name, content))

    for idx, code_snippet in enumerate(codes, start=1):
        if not isinstance(code_snippet, str) or not code_snippet.strip():
            raise ValueError("--code snippet #%d must not be empty" % idx)
        if len(code_snippet.encode("utf-8")) > MAX_EMBED_BYTES:
            raise ValueError("--code snippet #%d exceeds %d-byte embed limit" % (idx, MAX_EMBED_BYTES))
        leaks = scan_for_secrets(code_snippet, env=env)
        if leaks:
            raise PermissionError(
                "Refusing to embed --code snippet #%d: secret pattern detected (%s). Use --colab-secret NAME instead."
                % (idx, ", ".join(leaks))
            )
        rel_name = "inline_task_%d.py" % idx
        while rel_name in used_rel_paths:
            idx += 1
            rel_name = "inline_task_%d.py" % idx
        normalized_code = code_snippet if code_snippet.endswith("\n") else code_snippet + "\n"
        if syntax_check:
            try:
                ast.parse(normalized_code, filename=rel_name)
            except SyntaxError as e:
                raise ValueError("Python syntax error in --code snippet (line %s): %s" % (e.lineno, e.msg))
        used_rel_paths.add(rel_name)
        workload_entries.append((rel_name, normalized_code))

    # Build Cell 1: Markdown overview
    hw_desc = (
        "GPU (`%s`)" % gpu_norm
        if accel_norm == "GPU"
        else ("TPU" if accel_norm == "TPU" else "CPU (`NONE`)")
    )
    if high_ram:
        hw_desc += " + High-RAM (`machine_shape: hm`)"
    auto_disconnect = not keep_alive

    intro_lines = [
        "# %s" % clean_title,
        "",
        "Generated by **Use Them All (`use-them-all-colab-offload`)**.",
        "",
        "- **Target hardware**: %s" % hw_desc,
        "- **Google Drive mount**: %s" % (
            "enabled (`/content/drive/MyDrive/%s`)" % clean_drive_dir if use_drive else "disabled (`./colab-outputs`)"
        ),
        "- **Auto-disconnect on finish or crash**: %s" % (
            "enabled (`drive.flush_and_unmount()` -> `runtime.unassign()`)"
            if auto_disconnect
            else "disabled (`--keep-alive`; remember to disconnect manually when done)"
        ),
        "- **Background execution note**: On eligible Colab Pro+ / Google AI Ultra accounts, 24h background execution is an account/runtime UI setting (*Runtime -> Change runtime type*), not a JSON metadata flag.",
    ]
    if clean_secrets:
        intro_lines.append(
            "- **Required Colab Secrets** (add in left sidebar *Secrets* key icon & grant notebook access): %s"
            % ", ".join("`%s`" % s for s in clean_secrets)
        )

    cells = [_make_markdown_cell("\n".join(intro_lines) + "\n")]

    # Build Cell 2: Runtime, Drive mount, output dir, and Colab Secrets setup
    setup_lines = [
        "import os",
        "import subprocess",
        "import sys",
        "",
        "try:",
        "    import google.colab  # noqa: F401",
        "    _IN_COLAB = True",
        "except ImportError:",
        "    _IN_COLAB = False",
        "",
        "_MOUNT_DRIVE = %s" % ("True" if use_drive else "False"),
        "_DRIVE_REL_DIR = %s" % (json.dumps(clean_drive_dir, ensure_ascii=False) if clean_drive_dir else "None"),
        "_DRIVE_MOUNTED = False",
        "",
        "if _IN_COLAB and _MOUNT_DRIVE:",
        "    from google.colab import drive as _colab_drive",
        "    _colab_drive.mount('/content/drive')",
        "    _DRIVE_MOUNTED = True",
        "    UTA_OUTPUT_DIR = os.path.join('/content/drive/MyDrive', *_DRIVE_REL_DIR.split('/'))",
        "else:",
        "    UTA_OUTPUT_DIR = os.path.abspath(os.environ.get('UTA_OUTPUT_DIR') or os.environ.get('AI_PILOT_OUTPUT_DIR') or ('/content/colab-outputs' if _IN_COLAB else './colab-outputs'))",
        "",
        "os.makedirs(UTA_OUTPUT_DIR, exist_ok=True)",
        "os.environ['UTA_OUTPUT_DIR'] = UTA_OUTPUT_DIR",
        "os.environ['AI_PILOT_OUTPUT_DIR'] = UTA_OUTPUT_DIR",
        "print(f'[use-them-all] in_colab={_IN_COLAB} drive_mounted={_DRIVE_MOUNTED} output_dir={UTA_OUTPUT_DIR}')",
        "print(f'[use-them-all] python={sys.version.split()[0]}')",
        "",
        "try:",
        "    _smi = subprocess.run(['nvidia-smi', '-L'], capture_output=True, stdin=subprocess.DEVNULL, text=True, timeout=10)",
        "    if _smi.returncode == 0 and _smi.stdout.strip():",
        "        print('[use-them-all] GPU:', _smi.stdout.strip())",
        "except OSError:",
        "    pass",
    ]
    if clean_secrets:
        setup_lines.extend([
            "",
            "_REQUIRED_SECRETS = %s" % json.dumps(clean_secrets, ensure_ascii=False),
            "if _IN_COLAB:",
            "    from google.colab import userdata as _colab_userdata",
            "    for _sec_name in _REQUIRED_SECRETS:",
            "        _sec_val = _colab_userdata.get(_sec_name)",
            "        if not _sec_val:",
            "            raise RuntimeError(f'Missing or empty Colab Secret: {_sec_name}')",
            "        os.environ[_sec_name] = _sec_val",
            "    print(f'[use-them-all] loaded {len(_REQUIRED_SECRETS)} Colab Secret(s) into environment')",
        ])
    cells.append(_make_code_cell("\n".join(setup_lines) + "\n"))

    # Build Cell 3 (optional): pip dependencies (shell-free subprocess list!)
    if pip_specs:
        pip_lines = [
            "import subprocess",
            "import sys",
            "",
            "_PIP_PACKAGES = %s" % json.dumps(pip_specs, indent=2, ensure_ascii=False),
            "print(f'[use-them-all] installing {len(_PIP_PACKAGES)} package requirement(s)...')",
            "subprocess.check_call([sys.executable, '-m', 'pip', 'install', '-q', *_PIP_PACKAGES])",
        ]
        cells.append(_make_code_cell("\n".join(pip_lines) + "\n"))

    # Build Cell 4: Transparent embedded files + crash-safe runner & auto-disconnect
    runner_lines = [
        "import datetime as _dt",
        "import json",
        "import os",
        "import shutil",
        "import subprocess",
        "import sys",
        "import tempfile",
        "import time",
        "",
        "_AUTO_DISCONNECT = %s" % ("True" if auto_disconnect else "False"),
        "_NOTEBOOK_TITLE = %s" % json.dumps(clean_title, ensure_ascii=False),
        "",
        "# Embedded support files (written into working directory before workload runs)",
        "_BUNDLED_FILES = [",
    ]
    for rel_dest, content in bundled_entries:
        runner_lines.append("    (%s, %s)," % (json.dumps(rel_dest, ensure_ascii=False), _format_lines_tuple(content)))
    runner_lines.extend([
        "]",
        "",
        "# Workload scripts executed sequentially (readable line-by-line)",
        "_WORKLOAD_ENTRIES = [",
    ])
    last_idx = len(workload_entries) - 1
    for idx, (rel_name, content) in enumerate(workload_entries):
        entry_args = script_args if idx == last_idx else []
        runner_lines.append(
            "    (%s, %s, %s),"
            % (
                json.dumps(rel_name, ensure_ascii=False),
                _format_lines_tuple(content),
                json.dumps(entry_args, ensure_ascii=False),
            )
        )
    runner_lines.extend([
        "]",
        "",
        "_ORIG_CWD = os.getcwd()",
        "_WORK_DIR = '/content/work' if _IN_COLAB else tempfile.mkdtemp(prefix='use_them_all_colab_work_')",
        "os.makedirs(_WORK_DIR, exist_ok=True)",
        "_LOG_PATH = os.path.join(UTA_OUTPUT_DIR, 'colab-run.log')",
        "_MANIFEST_PATH = os.path.join(UTA_OUTPUT_DIR, 'run-manifest.json')",
        "_STARTED_AT = _dt.datetime.now(_dt.timezone.utc).isoformat(timespec='seconds')",
        "_T0 = time.time()",
        "_FINAL_RC = 1",
        "_FAILED_SCRIPT = None",
        "_MANIFEST_WRITTEN = False",
        "_INTERRUPTED = False",
        "",
        "def _write_manifest(status_str, rc_val, failed_name, err_note=None):",
        "    global _MANIFEST_WRITTEN",
        "    payload = {",
        "        'schema': 'use-them-all/colab-run/v1',",
        "        'title': _NOTEBOOK_TITLE,",
        "        'status': status_str,",
        "        'returncode': rc_val,",
        "        'failed_script': failed_name,",
        "        'started_at': _STARTED_AT,",
        "        'finished_at': _dt.datetime.now(_dt.timezone.utc).isoformat(timespec='seconds'),",
        "        'elapsed_seconds': round(max(0.0, time.time() - _T0), 3),",
        "        'scripts': [item[0] for item in _WORKLOAD_ENTRIES],",
        "        'log_file': 'colab-run.log',",
        "    }",
        "    if err_note:",
        "        payload['error'] = err_note",
        "    with open(_MANIFEST_PATH, 'w', encoding='utf-8', newline='\\n') as _mf:",
        "        json.dump(payload, _mf, indent=2, ensure_ascii=False)",
        "        _mf.write('\\n')",
        "    _MANIFEST_WRITTEN = True",
        "",
        "try:",
        "    for _rel_path, _lines in _BUNDLED_FILES:",
        "        _dst = os.path.join(_WORK_DIR, *_rel_path.split('/'))",
        "        os.makedirs(os.path.dirname(_dst) or '.', exist_ok=True)",
        "        with open(_dst, 'w', encoding='utf-8', newline='\\n') as _wf:",
        "            _wf.write(''.join(_lines))",
        "",
        "    for _rel_path, _lines, _ in _WORKLOAD_ENTRIES:",
        "        _dst = os.path.join(_WORK_DIR, *_rel_path.split('/'))",
        "        os.makedirs(os.path.dirname(_dst) or '.', exist_ok=True)",
        "        with open(_dst, 'w', encoding='utf-8', newline='\\n') as _wf:",
        "            _wf.write(''.join(_lines))",
        "",
        "    _FINAL_RC = 0",
        "    with open(_LOG_PATH, 'w', encoding='utf-8', newline='\\n') as _lf:",
        "        for _rel_path, _, _extra_args in _WORKLOAD_ENTRIES:",
        "            _script_path = os.path.join(_WORK_DIR, *_rel_path.split('/'))",
        "            _child_env = dict(os.environ)",
        "            _child_env['UTA_OUTPUT_DIR'] = UTA_OUTPUT_DIR",
        "            _child_env['AI_PILOT_OUTPUT_DIR'] = UTA_OUTPUT_DIR",
        "            _child_env['PYTHONUNBUFFERED'] = '1'",
        "            _existing_pp = _child_env.get('PYTHONPATH', '')",
        "            _child_env['PYTHONPATH'] = _WORK_DIR + (os.pathsep + _existing_pp if _existing_pp else '')",
        "            _proc = subprocess.Popen(",
        "                [sys.executable, '-u', _script_path, *_extra_args],",
        "                cwd=_WORK_DIR,",
        "                stdin=subprocess.DEVNULL,",
        "                stdout=subprocess.PIPE,",
        "                stderr=subprocess.STDOUT,",
        "                text=True,",
        "                encoding='utf-8',",
        "                errors='replace',",
        "                env=_child_env,",
        "            )",
        "            assert _proc.stdout is not None",
        "            try:",
        "                for _line in _proc.stdout:",
        "                    sys.stdout.write(_line)",
        "                    sys.stdout.flush()",
        "                    _lf.write(_line)",
        "                    _lf.flush()",
        "                _rc = _proc.wait()",
        "            finally:",
        "                if _proc.poll() is None:",
        "                    _proc.terminate()",
        "                    try:",
        "                        _proc.wait(timeout=5)",
        "                    except subprocess.TimeoutExpired:",
        "                        _proc.kill()",
        "                        _proc.wait()",
        "            if _rc != 0:",
        "                _FINAL_RC = _rc",
        "                _FAILED_SCRIPT = _rel_path",
        "                break",
        "",
        "    _write_manifest('succeeded' if _FINAL_RC == 0 else 'failed', _FINAL_RC, _FAILED_SCRIPT)",
        "    if _FINAL_RC != 0:",
        "        raise RuntimeError(f'Colab workload {_FAILED_SCRIPT} exited with code {_FINAL_RC}')",
        "except KeyboardInterrupt:",
        "    _INTERRUPTED = True",
        "    if not _MANIFEST_WRITTEN:",
        "        try:",
        "            _write_manifest('interrupted', 130, _FAILED_SCRIPT, err_note='KeyboardInterrupt')",
        "        except OSError:",
        "            pass",
        "    raise",
        "except BaseException as _exc:",
        "    if not _MANIFEST_WRITTEN:",
        "        try:",
        "            _write_manifest('failed', _FINAL_RC or 1, _FAILED_SCRIPT, err_note=f'{type(_exc).__name__}: {_exc}')",
        "        except OSError:",
        "            pass",
        "    raise",
        "finally:",
        "    sys.stdout.flush()",
        "    sys.stderr.flush()",
        "    if hasattr(os, 'sync'):",
        "        try:",
        "            os.sync()",
        "        except OSError:",
        "            pass",
        "    if not _IN_COLAB:",
        "        shutil.rmtree(_WORK_DIR, ignore_errors=True)",
        "    if _AUTO_DISCONNECT and _IN_COLAB and not _INTERRUPTED:",
        "        try:",
        "            os.chdir(_ORIG_CWD if not _ORIG_CWD.startswith('/content/drive') else '/content')",
        "        except OSError:",
        "            pass",
        "        if _DRIVE_MOUNTED:",
        "            try:",
        "                from google.colab import drive as _colab_drive_cleanup",
        "                print('[use-them-all] flushing Google Drive writes before disconnect...')",
        "                _colab_drive_cleanup.flush_and_unmount()",
        "            except Exception as _flush_err:",
        "                sys.stderr.write(f'[use-them-all] drive.flush_and_unmount warning: {_flush_err}\\n')",
        "        try:",
        "            from google.colab import runtime as _colab_runtime",
        "            print('[use-them-all] unassigning Colab runtime to conserve compute units...')",
        "            _colab_runtime.unassign()",
        "        except Exception as _unassign_err:",
        "            sys.stderr.write(f'[use-them-all] runtime.unassign warning: {_unassign_err}\\n')",
    ])
    cells.append(_make_code_cell("\n".join(runner_lines) + "\n"))

    colab_meta = {
        "name": os.path.basename(notebook_filename) or "workload.ipynb",
        "provenance": [],
    }
    if accel_norm == "GPU":
        colab_meta["gpuType"] = gpu_norm
    if high_ram:
        colab_meta["machine_shape"] = "hm"

    nb_meta = {
        "colab": colab_meta,
        "kernelspec": {
            "display_name": "Python 3",
            "name": "python3",
        },
        "language_info": {
            "name": "python",
        },
    }
    if accel_norm in ("GPU", "TPU"):
        nb_meta["accelerator"] = accel_norm

    notebook = {
        "nbformat": 4,
        "nbformat_minor": 0,
        "metadata": nb_meta,
        "cells": cells,
    }

    # Final full-document secret check invariant.
    full_serialized = json.dumps(notebook, ensure_ascii=False)
    leaks = scan_for_secrets(full_serialized, env=env)
    if leaks:
        raise PermissionError("Refusing to emit notebook: secret pattern detected (%s)" % ", ".join(leaks))

    return notebook


def _strip_ipython_magics(code_text):
    lines = code_text.splitlines(keepends=True)
    for first in lines:
        stripped_first = first.strip()
        if not stripped_first or stripped_first.startswith("#"):
            continue
        if stripped_first.startswith("%%"):
            return "pass\n"
        break
    cleaned = []
    for line in lines:
        s = line.lstrip(" \t")
        # Exclude Python's `!=` operator from `!shell` magic stripping.
        if s.startswith("%") or (s.startswith("!") and not s.startswith("!=")):
            indent = line[:len(line) - len(s)]
            cleaned.append(indent + "pass\n")
        else:
            cleaned.append(line)
    return "".join(cleaned)


def validate_notebook_file(path, env=None):
    """Validate an .ipynb file for JSON/nbformat structure, syntax, and secret safety."""
    expanded = os.path.expanduser(path)
    if not os.path.isfile(expanded):
        return {"ok": False, "code": "not_found", "errors": ["Notebook file not found: %s" % expanded]}
    try:
        with open(expanded, "r", encoding="utf-8-sig") as f:
            raw = f.read()
    except (OSError, UnicodeError) as e:
        return {"ok": False, "code": "read_error", "errors": ["Could not read notebook as UTF-8: %s" % e]}

    leaks = scan_for_secrets(raw, env=env)
    if leaks:
        return {
            "ok": False,
            "code": "secret_detected",
            "errors": ["Hardcoded secret pattern detected in notebook (%s)" % ", ".join(leaks)],
            "secret_rules": leaks,
        }

    try:
        nb = json.loads(raw)
    except ValueError as e:
        return {"ok": False, "code": "invalid_json", "errors": ["Invalid JSON: %s" % e]}

    errors = []
    if not isinstance(nb, dict):
        return {"ok": False, "code": "invalid_schema", "errors": ["Top-level .ipynb root must be a JSON object"]}
    if nb.get("nbformat") != 4:
        errors.append("Expected nbformat == 4 (got %r)" % nb.get("nbformat"))
    if not isinstance(nb.get("nbformat_minor"), int) or isinstance(nb.get("nbformat_minor"), bool):
        errors.append("Expected integer nbformat_minor (got %r)" % nb.get("nbformat_minor"))

    meta = nb.get("metadata")
    if not isinstance(meta, dict):
        errors.append("Expected metadata to be a JSON object")
    else:
        accel = meta.get("accelerator")
        if accel is not None and accel not in ("GPU", "TPU"):
            errors.append("Unsupported metadata.accelerator %r (expected 'GPU', 'TPU', or omitted)" % accel)
        colab = meta.get("colab")
        if colab is not None:
            if not isinstance(colab, dict):
                errors.append("metadata.colab must be a JSON object")
            else:
                if "gpuType" in colab and not isinstance(colab["gpuType"], str):
                    errors.append("metadata.colab.gpuType must be a string")
                if "machine_shape" in colab and not isinstance(colab["machine_shape"], str):
                    errors.append("metadata.colab.machine_shape must be a string")

    cells = nb.get("cells")
    if not isinstance(cells, list) or not cells:
        errors.append("Expected non-empty cells list")
    else:
        for idx, cell in enumerate(cells):
            if not isinstance(cell, dict):
                errors.append("Cell #%d is not a JSON object" % idx)
                continue
            ctype = cell.get("cell_type")
            if ctype not in ("code", "markdown", "raw"):
                errors.append("Cell #%d has invalid cell_type %r" % (idx, ctype))
            if not isinstance(cell.get("metadata"), dict):
                errors.append("Cell #%d metadata must be a JSON object" % idx)
            src = cell.get("source")
            if isinstance(src, str):
                src_text = src
            elif isinstance(src, list) and all(isinstance(x, str) for x in src):
                src_text = "".join(src)
            else:
                errors.append("Cell #%d source must be a string or list of strings" % idx)
                src_text = ""
            if ctype == "code":
                if not isinstance(cell.get("outputs"), list):
                    errors.append("Code cell #%d outputs must be a list" % idx)
                ec = cell.get("execution_count")
                if ec is not None and (not isinstance(ec, int) or isinstance(ec, bool)):
                    errors.append("Code cell #%d execution_count must be null or integer" % idx)
                if src_text:
                    try:
                        ast.parse(src_text, filename="cell_%d" % idx)
                    except SyntaxError:
                        try:
                            ast.parse(_strip_ipython_magics(src_text), filename="cell_%d" % idx)
                        except SyntaxError as e:
                            errors.append("Syntax error in code cell #%d (line %s): %s" % (idx, e.lineno, e.msg))

    if errors:
        return {"ok": False, "code": "invalid_schema", "errors": errors}
    colab_obj = (meta or {}).get("colab") if isinstance(meta, dict) else {}
    return {
        "ok": True,
        "path": os.path.abspath(expanded),
        "cell_count": len(cells),
        "accelerator": meta.get("accelerator"),
        "gpu_type": colab_obj.get("gpuType") if isinstance(colab_obj, dict) else None,
        "high_ram": (colab_obj.get("machine_shape") == "hm") if isinstance(colab_obj, dict) else False,
    }


# --------------------------------------------------------------------------
# CLI entrypoints
# --------------------------------------------------------------------------

def _cmd_check_eligibility(args):
    _emit_json(check_colab_eligibility(ledger_path=args.ledger))
    return 0


def _quote_cli_arg(value):
    s = str(value)
    if platform.system() == "Windows":
        if any(ch in s for ch in ("$", "`", '"', "'")):
            return "'%s'" % s.replace("'", "''")
        return '"%s"' % s
    if any(ch in s for ch in ("$", "`", '"', "\\", "\n")):
        return shlex.quote(s)
    return '"%s"' % s


def _cmd_build(args):
    out_path = os.path.abspath(os.path.expanduser(args.output))
    first_script_stem = None
    if args.script:
        first_base = args.script[0].replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
        first_script_stem = os.path.splitext(first_base)[0]
    explicit_title = args.title.strip() if isinstance(args.title, str) else ""
    default_title = " ".join(
        (
            explicit_title
            or first_script_stem
            or os.path.splitext(os.path.basename(out_path))[0]
            or "Colab Workload"
        ).split()
    )
    mount_drive = None
    if args.mount_drive:
        mount_drive = True
    elif args.no_mount_drive:
        mount_drive = False

    try:
        nb = build_notebook_dict(
            title=default_title,
            notebook_filename=os.path.basename(out_path),
            scripts=args.script,
            codes=args.code,
            script_args=args.script_arg,
            bundle_files=args.bundle_file,
            gpu=args.gpu,
            accelerator=args.accelerator,
            high_ram=args.high_ram,
            pip_packages=args.pip,
            requirements_path=args.requirements,
            mount_drive=mount_drive,
            drive_output_dir=args.drive_output_dir,
            colab_secrets=args.colab_secret,
            keep_alive=args.keep_alive,
            syntax_check=not args.no_syntax_check,
        )
    except PermissionError as e:
        sys.stderr.write("error: %s\n" % e)
        return 2
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1

    try:
        parent = os.path.dirname(out_path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(out_path, "w", encoding="utf-8", newline="\n") as f:
            json.dump(nb, f, indent=2, ensure_ascii=False)
            f.write("\n")
    except OSError as e:
        sys.stderr.write("error: could not write notebook: %s\n" % redact_secrets(str(e)))
        return 1

    colab_meta = nb["metadata"].get("colab", {})
    summary = {
        "ok": True,
        "output": out_path,
        "title": default_title,
        "cell_count": len(nb["cells"]),
        "accelerator": nb["metadata"].get("accelerator"),
        "gpu_type": colab_meta.get("gpuType"),
        "high_ram": colab_meta.get("machine_shape") == "hm",
        "auto_disconnect": not args.keep_alive,
        "recommended_gdrive_upload": (
            'gdrive mutate upload %s --mime-type "application/vnd.google.colaboratory"'
            % _quote_cli_arg(out_path)
        ),
    }
    _emit_json(summary)
    return 0


def _cmd_validate(args):
    res = validate_notebook_file(args.path)
    _emit_json(res)
    if res.get("ok"):
        return 0
    return 2 if res.get("code") == "secret_detected" else 1


def _cmd_colab_url(args):
    res = parse_colab_drive_url(args.ref)
    if args.json or not res.get("ok"):
        _emit_json(res)
    else:
        _emit_text(res["colab_url"])
    return 0 if res.get("ok") else 1


def build_parser():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="subcommand")
    sub.required = True

    p_el = sub.add_parser("check-eligibility", help="check paid Colab eligibility from perks-ledger.md")
    p_el.add_argument("--ledger", default=DEFAULT_LEDGER, help="perks ledger path (default: %(default)s)")
    p_el.set_defaults(func=_cmd_check_eligibility)

    p_b = sub.add_parser("build", help="package Python scripts/snippets into a valid Colab .ipynb")
    p_b.add_argument("--script", action="append", default=[], help="path to Python script to run (repeatable)")
    p_b.add_argument("--code", action="append", default=[], help="inline Python code snippet to run (repeatable)")
    p_b.add_argument("--script-arg", action="append", default=[], help="CLI arg passed to the final workload script (repeatable)")
    p_b.add_argument("--bundle-file", action="append", default=[],
                     help="embed a local UTF-8 helper/module file as SRC or SRC:REL_DEST without executing it directly")
    p_b.add_argument("--output", required=True, help="output .ipynb path")
    p_b.add_argument("--title", help="notebook display title")
    p_b.add_argument("--gpu", default="T4", help="Colab GPU type: T4, L4, A100, V100, H100, or NONE (default: %(default)s)")
    p_b.add_argument("--accelerator", default="AUTO", help="AUTO, GPU, TPU, or NONE (default: %(default)s)")
    p_b.add_argument("--high-ram", action="store_true", help="request High-RAM runtime (machine_shape='hm')")
    p_b.add_argument("--pip", action="append", default=[], help="pip requirement spec to install (repeatable)")
    p_b.add_argument("--requirements", help="path to requirements.txt")
    drive_grp = p_b.add_mutually_exclusive_group()
    drive_grp.add_argument("--mount-drive", action="store_true", help="mount Google Drive inside Colab")
    drive_grp.add_argument("--no-mount-drive", action="store_true", help="do not mount Google Drive inside Colab")
    p_b.add_argument("--drive-output-dir", help="relative output folder under MyDrive (implies --mount-drive unless --no-mount-drive)")
    p_b.add_argument("--colab-secret", action="append", default=[],
                     help="Colab Secret name to load via google.colab.userdata into os.environ (repeatable)")
    p_b.add_argument("--keep-alive", action="store_true", help="do not call runtime.unassign() automatically when finished")
    p_b.add_argument("--no-syntax-check", action="store_true", help="skip local Python syntax check on workload inputs")
    p_b.set_defaults(func=_cmd_build)

    p_val = sub.add_parser("validate", help="validate an .ipynb file for structure, syntax, and secret leaks")
    p_val.add_argument("path", help="path to .ipynb file")
    p_val.set_defaults(func=_cmd_validate)

    p_url = sub.add_parser("colab-url", help="build direct Colab launch URL from a Drive file link or ID")
    p_url.add_argument("ref", help="Google Drive/Colab file URL or bare file ID")
    p_url.add_argument("--json", action="store_true", help="emit JSON output")
    p_url.set_defaults(func=_cmd_colab_url)

    return p


_BUILD_VALUE_OPTS = {
    "--accelerator",
    "--bundle-file",
    "--code",
    "--colab-secret",
    "--drive-output-dir",
    "--gpu",
    "--output",
    "--pip",
    "--requirements",
    "--script",
    "--script-arg",
    "--title",
}


def _prepare_cli_argv(argv):
    """Normalize `build` CLI argv and preserve literal `--` values around argparse quirks."""
    tokens = list(sys.argv[1:] if argv is None else argv)
    if not tokens or tokens[0] != "build":
        return tokens, None, {}
    normalized = ["build"]
    extracted_script_args = []
    literal_dashdash_overrides = {}
    i = 1
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            extracted_script_args.extend(tokens[i + 1:])
            break
        if tok.startswith("--script-arg="):
            extracted_script_args.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok == "--script-arg":
            if i + 1 < len(tokens):
                extracted_script_args.append(tokens[i + 1])
                i += 2
                continue
            # Leave dangling `--script-arg` for argparse error reporting.
            normalized.append(tok)
            i += 1
            continue
        if tok in _BUILD_VALUE_OPTS:
            if i + 1 < len(tokens):
                val = tokens[i + 1]
                if val == "--" and tok == "--title":
                    literal_dashdash_overrides["title"] = "--"
                    normalized.extend([tok, "__LITERAL_DASHDASH__"])
                elif tok == "--pip" or val.startswith("-"):
                    normalized.append("%s=%s" % (tok, val))
                else:
                    normalized.extend([tok, val])
                i += 2
                continue
            normalized.append(tok)
            i += 1
            continue
        normalized.append(tok)
        i += 1
    return normalized, extracted_script_args, literal_dashdash_overrides


def _normalize_cli_argv(argv):
    """Backwards-compatible argv normalizer helper."""
    norm, script_args, _ = _prepare_cli_argv(argv)
    if script_args:
        norm = list(norm) + ["--script-arg=%s" % a for a in script_args]
    return norm


def main(argv=None):
    parser = build_parser()
    norm_argv, extracted_script_args, overrides = _prepare_cli_argv(argv)
    args = parser.parse_args(norm_argv)
    if extracted_script_args is not None:
        args.script_arg = list(args.script_arg or []) + extracted_script_args
    for attr, val in overrides.items():
        setattr(args, attr, val)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
