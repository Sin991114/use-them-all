#!/usr/bin/env python3
"""Check API/media perk readiness, route workloads, discover live models, and render briefs.

Subcommands:
  check-readiness     Inspect perks-ledger.md (read-only), local Gemini API env vars,
                      Vertex/GCP ADC readiness, and matching Chrome profiles without leaking secrets.
  recommend-route     Recommend the best perk-backed execution target (Flow browser, Gemini API,
                      Vertex AI, Colab GPU, or Antigravity built-in) for media or batch API jobs.
  discover-models     Query live models available to an env-var Gemini API key (no hardcoded model IDs).
  render-media-brief  Render a secret-checked, zero-placeholder production brief / shot list for Flow or Veo.

Never accepts raw API keys on CLI argv, never prints secrets, and separates AI Studio
Developer Program Gemini API credits (`GEMINI_API_KEY` on `generativelanguage.googleapis.com`)
from GCP / Vertex AI credits (`vertexai=True` + project + location + ADC).

Standard library only. Python 3.8+.
"""

import argparse
import datetime as _dt
import hashlib
import http.client
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_LEDGER = os.path.join("~", ".gemini", "use-them-all", "perks-ledger.md")
LEGACY_LEDGER = os.path.join("~", ".gemini", "google-ai-pilot", "perks-ledger.md")
DEFAULT_MEDIA_ROOT = os.path.join(".use-them-all", "media")
GEMINI_MODELS_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"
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

VALID_TIERS = {"free", "plus", "pro", "ultra", "unknown"}
VALID_ROLES = {"manager", "member", "none", "unknown"}
VALID_MODALITIES = ("video", "image", "music", "speech", "batch_llm", "embeddings")
VALID_BRIEF_MODALITIES = ("video", "image", "music", "speech")
VALID_EXECUTIONS = ("auto", "interactive", "scripted", "open_weights")
VALID_CAPABILITIES = ("all", "video", "image", "audio", "embedding", "text")

ENV_VAR_NAME_RE = re.compile(r"\A[A-Z_][A-Z0-9_]{1,63}\Z")
EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")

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
# Output, platform, and security helpers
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


def _is_safe_header_token(value):
    return bool(value) and all(0x21 <= ord(ch) <= 0x7E for ch in value)


def _truncate_utf8(text, max_bytes=120):
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    return encoded[:max_bytes].decode("utf-8", errors="ignore").rstrip(" .-")


def slugify_title(name):
    """Convert an arbitrary title into a collision-resistant, Windows-safe ASCII slug."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("title must not be empty")
    cleaned = " ".join(name.strip().split())
    ascii_tokens = re.findall(r"[a-z0-9]+", cleaned.lower())
    base = "-".join(ascii_tokens)
    has_non_ascii_alnum = any(ord(ch) > 127 and ch.isalnum() for ch in cleaned)
    digest = hashlib.sha256(cleaned.lower().encode("utf-8")).hexdigest()[:8]
    if not base:
        slug = "media-%s" % digest
    elif has_non_ascii_alnum:
        slug = "%s-%s" % (base[:48].rstrip("-"), digest)
    else:
        slug = base[:64].rstrip("-")
    if slug.lower() in WINDOWS_RESERVED_NAMES:
        slug = "%s-media" % slug
    return slug


# --------------------------------------------------------------------------
# Read-only ledger parsing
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


def _status_flags(status_cell):
    low = (status_cell or "").strip().lower()
    active = bool(re.match(r"^(?:active|available|enabled|ready)\b", low)) and "not " not in low[:16]
    needs_user = ("needs user" in low) or ("link billing" in low) or ("claim" in low) or ("not set up" in low)
    return active, needs_user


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


def parse_ledger_perks(ledger_path=DEFAULT_LEDGER, today=None, env=None):
    """Read-only parser for API credit and media perk rows in perks-ledger.md."""
    expanded, used_legacy = _resolve_ledger_path(ledger_path)
    today = today or _dt.date.today()
    empty_perks = {
        "gemini_api": {
            "listed": False,
            "active": False,
            "needs_user": False,
            "status": None,
            "key_in_ai_studio_noted": False,
            "key_in_os_keychain_noted": False,
        },
        "gcp_vertex": {
            "listed": False,
            "active": False,
            "needs_user": False,
            "status": None,
        },
        "flow": {
            "listed": False,
            "active": False,
            "music_mentioned": False,
            "status": None,
        },
        "colab": {
            "listed": False,
            "active": False,
            "status": None,
        },
        "drive_storage": {
            "listed": False,
            "active": False,
            "status": None,
        },
    }
    base = {
        "ledger_path": expanded,
        "ledger_exists": False,
        "ledger_stale": True,
        "confirmed_by_user": False,
        "tier": "unknown",
        "family_role": "unknown",
        "subscription_account": None,
        "perks": empty_perks,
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
        base["ledger_exists"] = True
        base["error"] = redact_secrets(str(e), env=env)
        return base

    base["ledger_exists"] = True
    lines = text.splitlines()
    fm, body_start = _parse_frontmatter(lines)

    tier = fm.get("tier", "unknown").lower()
    base["tier"] = tier if tier in VALID_TIERS else "unknown"
    role = fm.get("family_role", "unknown").lower()
    base["family_role"] = role if role in VALID_ROLES else "unknown"
    base["confirmed_by_user"] = fm.get("confirmed_by_user", "").lower() == "true"
    base["subscription_account"] = _extract_valid_account(fm.get("subscription_account", ""))

    next_check_raw = fm.get("next_check", "")
    m_date = re.match(r"^(\d{4}-\d{2}-\d{2})(?=$|[\s\"'#T])", next_check_raw)
    if m_date:
        try:
            base["ledger_stale"] = _dt.date.fromisoformat(m_date.group(1)) <= today
        except ValueError:
            base["ledger_stale"] = True
    else:
        base["ledger_stale"] = True

    in_table = False
    for raw in lines[body_start:]:
        s = raw.strip()
        if s.startswith("|"):
            cells = [c.replace("\\|", "|").strip() for c in re.split(r"(?<!\\)\|", s.strip("|"))]
            if len(cells) >= 3:
                if cells[0].lower() == "perk" and cells[1].lower() == "status":
                    in_table = True
                    continue
                if all(re.match(r"^:?-{2,}:?$", c) for c in cells if c):
                    continue
                if not in_table or not cells[0]:
                    continue
                perk_low = cells[0].lower()
                safe_status = redact_secrets(cells[1], env=env)
                how_low = (cells[3] if len(cells) >= 4 else "").lower()
                active, needs_user = _status_flags(cells[1])

                if "gemini api" in perk_low or "developer program" in perk_low:
                    entry = empty_perks["gemini_api"]
                    entry["listed"] = True
                    entry["active"] = entry["active"] or active
                    entry["needs_user"] = entry["needs_user"] or needs_user
                    entry["status"] = safe_status
                    if "ai studio" in how_low or "aistudio.google.com" in how_low:
                        entry["key_in_ai_studio_noted"] = True
                    if any(tok in how_low for tok in ("keychain", "credential manager", "secret-tool", "secret service")):
                        entry["key_in_os_keychain_noted"] = True
                elif any(tok in perk_low for tok in ("gcp", "vertex", "google cloud credit", "cloud credit")):
                    entry = empty_perks["gcp_vertex"]
                    entry["listed"] = True
                    entry["active"] = entry["active"] or active
                    entry["needs_user"] = entry["needs_user"] or needs_user
                    entry["status"] = safe_status
                elif "flow" in perk_low or "veo" in perk_low:
                    entry = empty_perks["flow"]
                    entry["listed"] = True
                    entry["active"] = entry["active"] or active
                    entry["music_mentioned"] = entry["music_mentioned"] or ("music" in perk_low or "flowmusic" in how_low)
                    entry["status"] = safe_status
                elif "colab" in perk_low:
                    entry = empty_perks["colab"]
                    entry["listed"] = True
                    entry["active"] = entry["active"] or active
                    entry["status"] = safe_status
                elif "drive" in perk_low:
                    entry = empty_perks["drive_storage"]
                    entry["listed"] = True
                    entry["active"] = entry["active"] or active
                    entry["status"] = safe_status
        elif in_table and s.startswith("#"):
            in_table = False

    return base


# --------------------------------------------------------------------------
# Local Gemini API, Vertex/GCP ADC, and Chrome profile probes
# --------------------------------------------------------------------------

def _api_key_status(key, timeout=10.0):
    if not _is_safe_header_token(key):
        return {
            "http_status": None,
            "valid": False,
            "error": "invalid API key format (whitespace, control, or non-ASCII characters)",
        }
    url = "%s?pageSize=1" % GEMINI_MODELS_BASE_URL
    req = urllib.request.Request(url, headers={"x-goog-api-key": key})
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
        return {"http_status": None, "valid": None, "error": "unreachable: %s" % redact_secrets(msg)}


def probe_local_gemini_api(ledger_info, check_api_key=False, timeout=10.0, env=None):
    """Inspect Gemini API env vars (names only, never values) and combine with ledger state."""
    env_map = os.environ if env is None else env
    present = []
    placeholders = []
    for var in API_KEY_ENV_VARS:
        raw = env_map.get(var, "")
        val = raw.strip() if isinstance(raw, str) else ""
        if not val:
            continue
        if val.lower() in NON_SECRET_PLACEHOLDERS:
            placeholders.append(var)
        else:
            present.append(var)

    check_result = None
    checks = []
    if check_api_key and present:
        for var in present:
            res = _api_key_status(env_map[var].strip(), timeout=timeout)
            res["env_var"] = var
            checks.append(res)
            if res.get("valid") is True or res.get("valid") is None:
                break
        valid_hit = next((c for c in checks if c.get("valid") is True), None)
        indeterminate_hit = next((c for c in checks if c.get("valid") is None), None)
        check_result = valid_hit or indeterminate_hit or checks[0]

    gem_ledger = ledger_info["perks"]["gemini_api"]
    tier = ledger_info["tier"]
    role = ledger_info["family_role"]
    recommended_env_var = None

    if present:
        if check_result and check_result.get("valid") is False:
            state = "invalid_key"
            action = (
                "Env var %s was rejected (HTTP %s); verify or recreate the key at https://aistudio.google.com/apikey."
                % (check_result.get("env_var"), check_result.get("http_status") or check_result.get("error"))
            )
        else:
            state = "ready"
            recommended_env_var = (
                check_result.get("env_var")
                if isinstance(check_result, dict) and check_result.get("env_var")
                else present[0]
            )
            action = "Use %s via environment variable (discover live models first with discover-models)." % recommended_env_var
    elif gem_ledger["active"] or gem_ledger["key_in_ai_studio_noted"] or gem_ledger["key_in_os_keychain_noted"]:
        state = "credits_active_key_missing_locally"
        if gem_ledger["key_in_os_keychain_noted"]:
            action = (
                "Gemini API credits are active and a key location is noted in the OS keychain/secret store; "
                "load it into GEMINI_API_KEY at runtime without printing or committing the secret."
            )
        else:
            action = (
                "Gemini API credits/billing are already active in AI Studio, but no local API key env var is set. "
                "Do NOT ask the user to link billing again — copy or create an API key from "
                "https://aistudio.google.com/apikey (using the subscription account's browser profile) and export GEMINI_API_KEY."
            )
    elif role == "member":
        state = "ineligible_family_member"
        action = (
            "Monthly Google Developer Program / AI Studio Gemini API credits typically apply only to the plan manager "
            "or individual subscriber, not family members."
        )
    elif tier in ("free", "plus") and role in ("manager", "none") and not gem_ledger["needs_user"]:
        state = "no_bundled_credits"
        action = (
            "Plan tier (%s) does not bundle monthly Developer Program Gemini API credits by default; "
            "only use Gemini API if the user chooses free-tier rate limits or links their own billing."
            % tier
        )
    elif gem_ledger["needs_user"] or (tier in ("pro", "ultra") and role in ("manager", "none")):
        state = "needs_billing_or_claim"
        action = (
            "User one-time step required: claim monthly Developer Program credits at https://developers.google.com/profile/ "
            "and link billing at https://aistudio.google.com/apikey (never pay or accept terms on the user's behalf)."
        )
    else:
        state = "unverified"
        action = "Run use-them-all-perks-onboarding or confirm plan tier and family role before assuming monthly Gemini API credits."

    out = {
        "state": state,
        "env_vars_present": present,
        "recommended_env_var": recommended_env_var,
        "placeholder_env_vars": placeholders,
        "ledger_active": gem_ledger["active"],
        "key_in_ai_studio_noted": gem_ledger["key_in_ai_studio_noted"],
        "key_in_os_keychain_noted": gem_ledger["key_in_os_keychain_noted"],
        "recommended_action": action,
    }
    if check_result is not None:
        out["check"] = check_result
    if len(checks) > 1:
        out["checks"] = checks
    return out


def _default_adc_path(home=None, env=None):
    explicit_home = home is not None
    env_map = os.environ if env is None else env
    if home is None:
        home = os.path.expanduser("~")
    if not explicit_home:
        sdk_cfg = env_map.get("CLOUDSDK_CONFIG", "").strip()
        if sdk_cfg:
            return os.path.join(os.path.expanduser(sdk_cfg), "application_default_credentials.json")
    if platform.system() == "Windows":
        appdata = (env_map.get("APPDATA", "").strip() if not explicit_home else "") or os.path.join(
            home, "AppData", "Roaming"
        )
        return os.path.join(appdata, "gcloud", "application_default_credentials.json")
    return os.path.join(home, ".config", "gcloud", "application_default_credentials.json")


def probe_local_vertex_gcp(ledger_info, home=None, no_gcloud=False, timeout=15.0, env=None):
    """Inspect local Vertex AI / GCP readiness without reading credential file contents."""
    env_map = os.environ if env is None else env
    raw_proj = (env_map.get("GOOGLE_CLOUD_PROJECT") or env_map.get("GCLOUD_PROJECT") or "").strip()
    project_env = redact_secrets(raw_proj, env=env_map) if raw_proj else None
    raw_loc = (env_map.get("GOOGLE_CLOUD_LOCATION") or env_map.get("CLOUD_ML_REGION") or "").strip()
    location_env = redact_secrets(raw_loc, env=env_map) if raw_loc else None

    gac = env_map.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    adc_present = False
    adc_source = None
    if gac and os.path.isfile(os.path.expanduser(gac)):
        adc_present = True
        adc_source = "GOOGLE_APPLICATION_CREDENTIALS"
    else:
        default_adc = _default_adc_path(home=home, env=env_map)
        if os.path.isfile(default_adc):
            adc_present = True
            adc_source = "gcloud_default"

    gcloud_installed = False
    active_account = None
    gcloud_project = None
    if not no_gcloud:
        exe = shutil.which("gcloud")
        if exe:
            gcloud_installed = True
            try:
                r = subprocess.run(
                    _command_argv(exe, "auth", "list", "--format=json"),
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                )
                if r.returncode == 0:
                    items = json.loads(r.stdout or "[]")
                    if isinstance(items, list):
                        active_account = next(
                            (
                                a["account"].strip()
                                for a in items
                                if isinstance(a, dict)
                                and a.get("status") == "ACTIVE"
                                and isinstance(a.get("account"), str)
                                and a["account"].strip()
                            ),
                            None,
                        )
            except (subprocess.SubprocessError, OSError, ValueError):
                pass
            try:
                r_proj = subprocess.run(
                    _command_argv(exe, "config", "get-value", "project"),
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                )
                cand_proj = (r_proj.stdout or "").strip() if r_proj.returncode == 0 else ""
                if cand_proj and cand_proj != "(unset)":
                    gcloud_project = redact_secrets(cand_proj, env=env_map)
            except (subprocess.SubprocessError, OSError):
                pass

    effective_project = project_env or gcloud_project
    sub_acct = ledger_info.get("subscription_account")
    acct_matches = (
        (active_account.lower() == sub_acct.lower())
        if (active_account and sub_acct)
        else None
    )
    gcp_ledger = ledger_info["perks"]["gcp_vertex"]

    if adc_present and effective_project:
        state = "ready"
    elif gcp_ledger["active"]:
        state = "credits_active_setup_needed"
    else:
        state = "not_configured"

    return {
        "state": state,
        "ledger_active": gcp_ledger["active"],
        "adc_file_present": adc_present,
        "adc_source": adc_source,
        "gcloud_installed": gcloud_installed,
        "gcloud_active_account": active_account,
        "account_matches_subscription": acct_matches,
        "project": effective_project,
        "location": location_env,
        "credit_boundary_note": (
            "GCP / Vertex AI credits cannot be spent with an AI Studio GEMINI_API_KEY on "
            "generativelanguage.googleapis.com; use Vertex AI (vertexai=True + project + location + ADC)."
        ),
    }


def _chrome_local_state_candidates(home=None, env=None):
    explicit_home = home is not None
    env_map = os.environ if env is None else env
    if home is None:
        home = os.path.expanduser("~")
    system = platform.system()
    if system == "Darwin":
        bases = [os.path.join(home, "Library", "Application Support", "Google", "Chrome")]
    elif system == "Windows":
        local = (env_map.get("LOCALAPPDATA", "").strip() if not explicit_home else "") or os.path.join(
            home, "AppData", "Local"
        )
        bases = [os.path.join(local, "Google", "Chrome", "User Data")]
    else:
        bases = [
            os.path.join(home, ".config", "google-chrome"),
            os.path.join(home, ".config", "chromium"),
        ]
    return [os.path.join(b, "Local State") for b in bases]


def find_matching_chrome_profiles(subscription_account, home=None, candidates=None, env=None):
    """Find local Chrome/Chromium profiles signed into `subscription_account`."""
    if not subscription_account:
        return []
    target = subscription_account.strip().lower()
    if candidates is None:
        candidates = _chrome_local_state_candidates(home=home, env=env)
    matches = []
    for path in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                state = json.load(f)
        except (OSError, ValueError):
            continue
        if not isinstance(state, dict):
            continue
        prof_obj = state.get("profile")
        cache = prof_obj.get("info_cache") if isinstance(prof_obj, dict) else {}
        if not isinstance(cache, dict):
            continue
        for directory, info in sorted(cache.items()):
            if not isinstance(info, dict):
                continue
            raw_user = info.get("user_name")
            acct = raw_user.strip() if isinstance(raw_user, str) and raw_user.strip() else None
            if acct and acct.lower() == target:
                raw_name = info.get("name")
                matches.append({
                    "directory": directory,
                    "profile_name": raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None,
                    "account": acct,
                })
    return matches


def check_readiness(ledger_path=DEFAULT_LEDGER, check_api_key=False, no_gcloud=False,
                    home=None, chrome_candidates=None, today=None, env=None):
    """Return complete, secret-free readiness across API credits, Vertex/GCP, Flow, and Colab."""
    ledger = parse_ledger_perks(ledger_path=ledger_path, today=today, env=env)
    gemini_api = probe_local_gemini_api(ledger, check_api_key=check_api_key, env=env)
    vertex_gcp = probe_local_vertex_gcp(ledger, home=home, no_gcloud=no_gcloud, env=env)
    matching_profiles = find_matching_chrome_profiles(
        ledger.get("subscription_account"),
        home=home,
        candidates=chrome_candidates,
        env=env,
    )
    tier = ledger["tier"]
    role = ledger["family_role"]
    flow_perk = ledger["perks"]["flow"]
    flow_available = flow_perk["active"] or (tier in ("plus", "pro", "ultra") and not (flow_perk["listed"] and not flow_perk["active"]))
    colab_perk = ledger["perks"]["colab"]
    if role == "member" or tier == "free":
        paid_colab_eligible = False
    elif role in ("manager", "none") and (tier in ("pro", "ultra") or colab_perk["active"]):
        paid_colab_eligible = True
    elif tier == "plus" and role in ("manager", "none"):
        paid_colab_eligible = False
    else:
        paid_colab_eligible = None

    out = {
        "ledger_path": ledger["ledger_path"],
        "ledger_exists": ledger["ledger_exists"],
        "ledger_stale": ledger["ledger_stale"],
        "confirmed_by_user": ledger["confirmed_by_user"],
        "tier": tier,
        "family_role": role,
        "subscription_account": ledger["subscription_account"],
        "matching_chrome_profiles": matching_profiles,
        "gemini_api": gemini_api,
        "vertex_gcp": vertex_gcp,
        "flow_media": {
            "available": flow_available,
            "ledger_active": flow_perk["active"],
            "music_mentioned": flow_perk["music_mentioned"],
            "status": flow_perk["status"],
            "flow_url": "https://flow.google.com/",
            "flow_music_url": "https://flowmusic.app",
        },
        "colab_gpu": {
            "paid_colab_eligible": paid_colab_eligible,
            "ledger_active": colab_perk["active"],
            "status": colab_perk["status"],
        },
    }
    if ledger.get("legacy_fallback"):
        out["legacy_fallback"] = True
        if ledger.get("canonical_path"):
            out["canonical_path"] = ledger["canonical_path"]
    return out


# --------------------------------------------------------------------------
# Deterministic workload router (`recommend-route`)
# --------------------------------------------------------------------------

def _profile_hint(readiness):
    acct = readiness.get("subscription_account")
    profiles = readiness.get("matching_chrome_profiles") or []
    if profiles:
        p0 = profiles[0]
        label = p0.get("profile_name") or p0.get("directory")
        return "Chrome profile %r (%s)" % (label, p0.get("account"))
    if acct:
        return "browser session signed into %s" % acct
    return "the user's subscribed Google browser session"


def recommend_route(modality, execution="auto", count=1, readiness=None,
                    ledger_path=DEFAULT_LEDGER, check_api_key=False, no_gcloud=False,
                    home=None, today=None, env=None):
    """Recommend primary execution target + fallbacks for media or batch API jobs."""
    mod = (modality or "").strip().lower()
    if mod not in VALID_MODALITIES:
        raise ValueError("unsupported --modality %r (expected one of %s)" % (modality, ", ".join(VALID_MODALITIES)))
    exec_mode = (execution or "auto").strip().lower()
    if exec_mode not in VALID_EXECUTIONS:
        raise ValueError("unsupported --execution %r (expected one of %s)" % (execution, ", ".join(VALID_EXECUTIONS)))
    if count is None:
        item_count = 1
    else:
        item_count = int(count)
        if item_count < 1:
            raise ValueError("--count must be >= 1 (got %r)" % count)

    rd = readiness or check_readiness(
        ledger_path=ledger_path,
        check_api_key=check_api_key,
        no_gcloud=no_gcloud,
        home=home,
        today=today,
        env=env,
    )

    gem_state = rd["gemini_api"]["state"]
    gem_usable = gem_state in ("ready", "credits_active_key_missing_locally")
    gem_claimable = gem_state == "needs_billing_or_claim"
    vtx_state = rd["vertex_gcp"]["state"]
    vtx_usable = vtx_state in ("ready", "credits_active_setup_needed")
    flow_avail = rd["flow_media"]["available"]
    prof_text = _profile_hint(rd)

    warnings = []
    if not rd["ledger_exists"] or rd["ledger_stale"]:
        warnings.append("Perks ledger is missing or stale; run use-them-all-perks-onboarding first (per rules/AGENTS.md).")
    elif not rd["confirmed_by_user"]:
        warnings.append("Perks ledger has confirmed_by_user=false; confirm unverified core fields before spending paid credits.")

    def _scripted_api_order():
        order = []
        if gem_state == "ready":
            order.append("gemini_api")
            if vtx_usable:
                order.append("vertex_ai")
        elif vtx_state == "ready":
            order.append("vertex_ai")
            if gem_usable or gem_claimable:
                order.append("gemini_api")
        else:
            if gem_usable:
                order.append("gemini_api")
            if vtx_usable:
                order.append("vertex_ai")
            if gem_claimable and "gemini_api" not in order:
                order.append("gemini_api")
        if "colab_gpu" not in order:
            order.append("colab_gpu")
        return order

    has_api_or_vertex = gem_usable or gem_claimable or vtx_usable

    if exec_mode == "open_weights":
        primary = "colab_gpu"
        fallbacks = [r for r in _scripted_api_order() if r != "colab_gpu"]
        if mod in ("video", "image", "music") and flow_avail:
            fallbacks.insert(0, "flow_browser")
        rationale = (
            "Open-weights diffusion, video, audio, or FFmpeg GPU rendering should be offloaded to Google Colab "
            "(via use-them-all-colab-offload) rather than burning local laptop CPU/RAM."
        )
        next_step = (
            "Delegate to use-them-all-colab-offload (`build_colab_notebook.py check-eligibility` -> `build`), "
            "using `--colab-secret GEMINI_API_KEY` if combining API calls with GPU post-processing."
        )
    elif mod == "video":
        if exec_mode == "scripted" or (exec_mode == "auto" and item_count > 5 and has_api_or_vertex):
            api_order = _scripted_api_order()
            primary = api_order[0]
            fallbacks = api_order[1:] + (["flow_browser"] if flow_avail else [])
            if primary == "colab_gpu":
                rationale = (
                    "No active Gemini API or Vertex/GCP credits are available for programmatic video calls; "
                    "offload open-weights video generation/encoding to Google Colab GPU instead of local laptop CPU/RAM."
                )
            else:
                rationale = (
                    "Programmatic or batch video generation fits %s (discover live Veo/video models first; poll long-running operations) "
                    "instead of running local CPU video generators."
                    % primary
                )
            next_step = _next_step_for_target(primary, mod, rd, prof_text)
        elif flow_avail:
            primary = "flow_browser"
            fallbacks = _scripted_api_order()
            rationale = (
                "Interactive AI video / multi-shot clip generation uses bundled Flow credits at https://flow.google.com/ "
                "without burning dollar API credits or local laptop CPU/RAM."
            )
            next_step = (
                "Render a shot list with `render-media-brief --modality video`, target %s at https://flow.google.com/, "
                "and either drive Flow via browser tools (if available and requested) or hand off the link + prompts."
                % prof_text
            )
        else:
            api_order = _scripted_api_order()
            primary = api_order[0]
            fallbacks = api_order[1:]
            if primary == "colab_gpu":
                rationale = (
                    "No active Flow, Gemini API, or Vertex/GCP video credits recorded; offload open-weights video generation "
                    "to Google Colab GPU rather than local laptop CPU/RAM."
                )
            else:
                rationale = "No active Flow perk recorded; route video generation to %s instead of local laptop CPU." % primary
            next_step = _next_step_for_target(primary, mod, rd, prof_text)
    elif mod == "music":
        if exec_mode == "scripted" or (exec_mode == "auto" and item_count > 5 and has_api_or_vertex):
            api_order = _scripted_api_order()
            primary = api_order[0]
            fallbacks = api_order[1:] + (["flow_browser"] if flow_avail else [])
            if primary == "colab_gpu":
                rationale = (
                    "No active Gemini API or Vertex/GCP audio credits are available; offload open-weights music/audio "
                    "generation to Google Colab GPU instead of local CPU."
                )
            else:
                rationale = "Programmatic/batch music or audio generation routes through %s." % primary
            next_step = _next_step_for_target(primary, mod, rd, prof_text)
        elif flow_avail:
            primary = "flow_browser"
            fallbacks = _scripted_api_order()
            target_url = (
                "https://flowmusic.app (or https://flow.google.com/)"
                if rd["flow_media"]["music_mentioned"] or rd["tier"] in ("pro", "ultra")
                else "https://flow.google.com/"
            )
            rationale = (
                "Interactive music generation uses bundled Flow Music / Flow credits at %s instead of local CPU synthesis."
                % target_url
            )
            next_step = (
                "Render a sonic brief with `render-media-brief --modality music`, open %s in %s, "
                "and drive or hand off the prompt pack."
                % (target_url, prof_text)
            )
        else:
            api_order = _scripted_api_order()
            primary = api_order[0]
            fallbacks = api_order[1:]
            rationale = (
                "No active Flow or API audio credits recorded; offload open-weights music/audio synthesis to Google Colab GPU rather than local CPU."
                if primary == "colab_gpu"
                else "Route music/audio generation to %s rather than local CPU." % primary
            )
            next_step = _next_step_for_target(primary, mod, rd, prof_text)
    elif mod == "speech":
        api_order = _scripted_api_order()
        primary = api_order[0]
        fallbacks = api_order[1:]
        rationale = (
            "No active Gemini API or Vertex/GCP credits configured; offload open-weights TTS/speech pipelines to Google Colab GPU instead of local CPU."
            if primary == "colab_gpu"
            else "TTS, narration, and speech pipelines route through %s (or Colab GPU for open-weights TTS/Whisper)." % primary
        )
        next_step = _next_step_for_target(primary, mod, rd, prof_text)
    elif mod == "image":
        if exec_mode == "scripted" or (exec_mode == "auto" and item_count > 3 and has_api_or_vertex):
            api_order = _scripted_api_order()
            primary = api_order[0]
            fallbacks = api_order[1:] + (["flow_browser"] if flow_avail else []) + ["antigravity_builtin"]
            if primary == "colab_gpu":
                rationale = (
                    "No active Gemini API or Vertex/GCP credits are available for scripted image generation (%d item(s)); "
                    "offload open-weights diffusion/image batches to Google Colab GPU instead of local CPU/RAM."
                    % item_count
                )
            else:
                rationale = (
                    "Batch or scripted image generation (%d item(s)) routes to %s so your app/pipeline runs against API/cloud credits."
                    % (item_count, primary)
                )
            next_step = _next_step_for_target(primary, mod, rd, prof_text)
        elif item_count > 3 and flow_avail:
            primary = "flow_browser"
            fallbacks = ["antigravity_builtin"] + _scripted_api_order()
            rationale = (
                "Multi-image interactive generation (%d items) uses bundled Flow credits at https://flow.google.com/ "
                "without burning local CPU/RAM or requiring separate API billing."
                % item_count
            )
            next_step = (
                "Render an image prompt pack with `render-media-brief --modality image` and open https://flow.google.com/ in %s."
                % prof_text
            )
        elif item_count > 3 and exec_mode == "auto":
            primary = "colab_gpu"
            fallbacks = ["antigravity_builtin"]
            rationale = (
                "No active Flow, Gemini API, or Vertex/GCP image credits recorded for a %d-image batch; "
                "offload open-weights batch image generation to Google Colab GPU (or use Antigravity's built-in `generate_image` for a few assets)."
                % item_count
            )
            next_step = _next_step_for_target(primary, mod, rd, prof_text)
        else:
            primary = "antigravity_builtin"
            fallbacks = (["flow_browser"] if flow_avail else []) + _scripted_api_order()
            rationale = (
                "For 1-3 static images/assets inside Antigravity, the built-in `generate_image` tool uses your Antigravity "
                "plan quota immediately with zero key setup (or use Flow / Gemini API when specific model controls are needed)."
            )
            next_step = "Call Antigravity's built-in `generate_image` tool directly, or switch to `--execution scripted` for API code."
    else:
        # batch_llm or embeddings
        api_order = _scripted_api_order()
        primary = api_order[0]
        fallbacks = api_order[1:]
        if primary == "colab_gpu":
            rationale = (
                "No active Gemini API or Vertex/GCP credits are available for %s; offload open-weights batch inference/embeddings "
                "to Google Colab GPU instead of burning local laptop CPU/RAM."
                % mod
            )
        else:
            rationale = (
                "Bulk/scripted %s workloads should spend %s credits (or offload open-weights inference to Colab GPU) "
                "instead of interactive chat quota or local CPU."
                % (mod, primary)
            )
        next_step = _next_step_for_target(primary, mod, rd, prof_text)

    # Deduplicate fallbacks while preserving order and excluding primary.
    clean_fallbacks = []
    for fb in fallbacks:
        if fb != primary and fb not in clean_fallbacks:
            clean_fallbacks.append(fb)

    return {
        "modality": mod,
        "execution": exec_mode,
        "count": item_count,
        "recommended_route": primary,
        "fallbacks": clean_fallbacks,
        "rationale": rationale,
        "next_step": next_step,
        "avoid": "Do not run heavy video/audio/diffusion generators on local laptop CPU/RAM unless the user explicitly declines perk routes.",
        "warnings": warnings,
        "readiness_summary": {
            "tier": rd["tier"],
            "family_role": rd["family_role"],
            "confirmed_by_user": rd["confirmed_by_user"],
            "subscription_account": rd["subscription_account"],
            "gemini_api_state": gem_state,
            "vertex_gcp_state": vtx_state,
            "flow_available": flow_avail,
            "paid_colab_eligible": rd["colab_gpu"]["paid_colab_eligible"],
        },
    }


def _next_step_for_target(target, modality, rd, prof_text):
    cap_map = {
        "video": "video",
        "image": "image",
        "music": "audio",
        "speech": "audio",
        "embeddings": "embedding",
        "batch_llm": "text",
    }
    cap = cap_map.get(modality, "all")
    if target == "gemini_api":
        gem = rd["gemini_api"]
        if gem["state"] == "ready":
            env_name = gem.get("recommended_env_var") or gem["env_vars_present"][0]
            return (
                "Run `discover-models --api-key-env %s --capability %s` to pick a live model ID, "
                "then execute via `google-genai` (`genai.Client()`) reading `os.environ[%r]`."
                % (env_name, cap, env_name)
            )
        return gem["recommended_action"]
    if target == "vertex_ai":
        vtx = rd["vertex_gcp"]
        if vtx["state"] == "ready":
            return (
                "Use Vertex AI (`genai.Client(vertexai=True, project=%r, location=%r)`) so calls draw from GCP / Vertex credits."
                % (vtx["project"], vtx["location"] or "us-central1")
            )
        return (
            "GCP / Vertex credits are marked active, but local ADC/project is not configured yet: "
            "run `gcloud auth application-default login` (with %s) and set `GOOGLE_CLOUD_PROJECT`."
            % (rd.get("subscription_account") or "the GCP-billed account")
        )
    if target == "colab_gpu":
        return (
            "Delegate to `use-them-all-colab-offload` (`build_colab_notebook.py check-eligibility` -> `build`) "
            "to run on a remote Colab GPU with auto-disconnect."
        )
    if target == "flow_browser":
        return "Open https://flow.google.com/ in %s with prompts from `render-media-brief`." % prof_text
    return "Use Antigravity's built-in `generate_image` tool."


# --------------------------------------------------------------------------
# Live Gemini API model discovery (`discover-models`) — zero hardcoded IDs
# --------------------------------------------------------------------------

def _classify_model_capabilities(model_id, display_name, description, methods):
    low_id = (model_id or "").lower()
    low_meta = ("%s %s %s" % (model_id or "", display_name or "", description or "")).lower()
    method_set = set(methods or [])
    caps = []

    if (
        re.search(r"(?:^|[-_/])veo(?:$|[-_/0-9])|video[-_]?gen", low_id)
        or "generateVideos" in method_set
        or ("predictLongRunning" in method_set and "video" in low_meta)
        or re.search(r"\b(?:video\s+generation|generates?\s+videos?|text-to-video|image-to-video)\b", low_meta)
    ):
        caps.append("video")
    if (
        re.search(r"(?:^|[-_/])(?:imagen|nano[-_]?banana)(?:$|[-_/0-9])|[-_/]image(?:$|[-_/0-9])", low_id)
        or "generateImages" in method_set
        or ("predict" in method_set and "image" in low_meta and "video" not in caps)
        or re.search(
            r"\bnano\s+banana\b|\b(?:image\s+generation|generates?\s+images?|text-to-image|native\s+image\s+output)\b",
            low_meta,
        )
    ):
        caps.append("image")
    if (
        re.search(r"(?:^|[-_/])(?:lyria|tts|audio|chirp|music)(?:$|[-_/0-9])", low_id)
        or "bidiGenerateContent" in method_set
        or re.search(
            r"\b(?:lyria|text-to-speech|speech\s+generation|music\s+generation|audio\s+generation|"
            r"generates?\s+(?:audio|music|speech)|native\s+audio\s+output)\b",
            low_meta,
        )
    ):
        caps.append("audio")
    if "embedContent" in method_set or "batchEmbedContents" in method_set or "embedding" in low_id:
        caps.append("embedding")
    if "generateContent" in method_set and "embedding" not in caps:
        caps.append("text")
    if not caps:
        caps.append("other")
    return caps


def _fetch_raw_models_for_key(chosen_var, key, timeout, max_pages, env_map):
    if not _is_safe_header_token(key):
        return None, {
            "available": False,
            "env_var": chosen_var,
            "transient": False,
            "reason": "environment variable %s contains invalid header characters (whitespace/control/non-ASCII)" % chosen_var,
            "models": [],
        }

    raw_models = []
    page_token = None
    for _ in range(max(1, int(max_pages))):
        params = {"pageSize": "100"}
        if page_token:
            params["pageToken"] = page_token
        url = "%s?%s" % (GEMINI_MODELS_BASE_URL, urllib.parse.urlencode(params))
        req = urllib.request.Request(url, headers={"x-goog-api-key": key})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            code = e.code
            if getattr(e, "fp", None) is not None:
                e.close()
            transient = isinstance(code, int) and (code == 429 or 500 <= code < 600)
            return None, {
                "available": False,
                "env_var": chosen_var,
                "http_status": code,
                "transient": transient,
                "reason": "models.list returned HTTP %s" % code,
                "models": [],
            }
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            msg = str(getattr(e, "reason", e))
            if key in msg:
                msg = msg.replace(key, "<redacted>")
            return None, {
                "available": False,
                "env_var": chosen_var,
                "transient": True,
                "reason": "unreachable: %s" % redact_secrets(msg, env=env_map),
                "models": [],
            }

        try:
            payload = json.loads(body)
        except ValueError as e:
            return None, {
                "available": False,
                "env_var": chosen_var,
                "transient": False,
                "reason": "invalid JSON from models.list: %s" % redact_secrets(str(e), env=env_map),
                "models": [],
            }
        if not isinstance(payload, dict):
            return None, {
                "available": False,
                "env_var": chosen_var,
                "transient": False,
                "reason": "unexpected non-object JSON from models.list",
                "models": [],
            }
        batch = payload.get("models")
        if isinstance(batch, list):
            raw_models.extend(x for x in batch if isinstance(x, dict))
        nxt = payload.get("nextPageToken")
        if isinstance(nxt, str) and nxt.strip():
            page_token = nxt.strip()
        else:
            break
    return raw_models, None


def discover_models(api_key_env=None, capability="all", query=None, timeout=15.0, max_pages=5, env=None):
    """List live models enabled for the API key in `api_key_env` (never accepts a raw key)."""
    env_map = os.environ if env is None else env
    cap = (capability or "all").strip().lower()
    if cap not in VALID_CAPABILITIES:
        raise ValueError("unsupported --capability %r (expected one of %s)" % (capability, ", ".join(VALID_CAPABILITIES)))

    candidate_vars = []
    if api_key_env is not None and str(api_key_env).strip():
        cand = str(api_key_env).strip()
        if not ENV_VAR_NAME_RE.match(cand) or scan_for_secrets(cand, env=env_map):
            return {
                "available": False,
                "reason": (
                    "invalid --api-key-env (pass an uppercase environment variable NAME such as GEMINI_API_KEY, "
                    "never a raw API key or secret)"
                ),
                "models": [],
            }
        raw_key = env_map.get(cand, "")
        key = raw_key.strip() if isinstance(raw_key, str) else ""
        if not key or key.lower() in NON_SECRET_PLACEHOLDERS:
            return {
                "available": False,
                "env_var": cand,
                "reason": "environment variable %s is empty or set to a placeholder" % cand,
                "models": [],
            }
        candidate_vars.append((cand, key))
    else:
        for var in API_KEY_ENV_VARS:
            raw = env_map.get(var, "")
            val = raw.strip() if isinstance(raw, str) else ""
            if val and val.lower() not in NON_SECRET_PLACEHOLDERS:
                candidate_vars.append((var, val))

    if not candidate_vars:
        return {
            "available": False,
            "reason": "no Gemini API key environment variable is set (checked %s)" % ", ".join(API_KEY_ENV_VARS),
            "models": [],
        }

    chosen_var = None
    raw_models = None
    first_err = None
    for var_name, key_val in candidate_vars:
        fetched, err = _fetch_raw_models_for_key(var_name, key_val, timeout=timeout, max_pages=max_pages, env_map=env_map)
        if err is None:
            chosen_var = var_name
            raw_models = fetched
            break
        if first_err is None:
            first_err = err
        if err.get("transient"):
            return err
    if raw_models is None:
        return first_err

    q_low = query.strip().lower() if isinstance(query, str) and query.strip() else None
    normalized = []
    seen = set()
    for item in raw_models:
        full_name = item.get("name")
        if not isinstance(full_name, str) or not full_name.strip():
            continue
        full_name = full_name.strip()
        if full_name in seen:
            continue
        seen.add(full_name)
        short_id = full_name[len("models/"):] if full_name.startswith("models/") else full_name
        disp = item.get("displayName") if isinstance(item.get("displayName"), str) else None
        desc = item.get("description") if isinstance(item.get("description"), str) else None
        raw_methods = item.get("supportedGenerationMethods")
        methods = [m for m in raw_methods if isinstance(m, str)] if isinstance(raw_methods, list) else []
        caps = _classify_model_capabilities(short_id, disp, desc, methods)

        if cap != "all" and cap not in caps:
            continue
        if q_low:
            hay = ("%s %s %s" % (short_id, disp or "", desc or "")).lower()
            if q_low not in hay:
                continue
        normalized.append({
            "id": short_id,
            "name": full_name,
            "display_name": disp,
            "capabilities": caps,
            "methods": methods,
            "input_token_limit": item.get("inputTokenLimit") if isinstance(item.get("inputTokenLimit"), int) else None,
            "output_token_limit": item.get("outputTokenLimit") if isinstance(item.get("outputTokenLimit"), int) else None,
        })

    return {
        "available": True,
        "env_var": chosen_var,
        "capability_filter": cap,
        "count": len(normalized),
        "models": normalized,
    }


# --------------------------------------------------------------------------
# Secret-checked Flow / Veo / Music production brief builder
# --------------------------------------------------------------------------

def build_media_brief_markdown(
    title,
    modality,
    prompts,
    aspect_ratio=None,
    duration=None,
    style=None,
    audio_cues=None,
    negative_prompt=None,
    readiness=None,
    env=None,
):
    if not isinstance(title, str) or not title.strip():
        raise ValueError("title must not be empty")
    mod = (modality or "").strip().lower()
    if mod not in VALID_BRIEF_MODALITIES:
        raise ValueError(
            "unsupported brief --modality %r (expected one of %s)" % (modality, ", ".join(VALID_BRIEF_MODALITIES))
        )
    clean_prompts = [
        " ".join(ln.strip() for ln in p.splitlines() if ln.strip())
        for p in (prompts or [])
        if isinstance(p, str) and p.strip()
    ]
    if not clean_prompts:
        raise ValueError("at least one non-empty --prompt is required")

    clean_title = " ".join(title.strip().split())
    clean_ratio = " ".join(aspect_ratio.strip().split()) if isinstance(aspect_ratio, str) and aspect_ratio.strip() else (
        "16:9" if mod == "video" else ("1:1" if mod == "image" else None)
    )
    clean_duration = " ".join(duration.strip().split()) if isinstance(duration, str) and duration.strip() else None
    clean_style = " ".join(style.strip().split()) if isinstance(style, str) and style.strip() else None
    clean_neg = " ".join(negative_prompt.strip().split()) if isinstance(negative_prompt, str) and negative_prompt.strip() else None
    clean_audio = [
        " ".join(ln.strip() for ln in c.splitlines() if ln.strip())
        for c in (audio_cues or [])
        if isinstance(c, str) and c.strip()
    ]

    for label, piece in (
        ("title", clean_title),
        ("aspect-ratio", clean_ratio or ""),
        ("duration", clean_duration or ""),
        ("style", clean_style or ""),
        ("negative-prompt", clean_neg or ""),
        ("prompts", "\n".join(clean_prompts)),
        ("audio-cues", "\n".join(clean_audio)),
    ):
        leaks = scan_for_secrets(piece, env=env)
        if leaks:
            raise PermissionError("Refusing to write media brief: secret pattern in %s (%s)" % (label, ", ".join(leaks)))

    target_url = (
        "https://flowmusic.app"
        if mod == "music"
        else ("https://flow.google.com/" if mod in ("video", "image") else "Gemini Audio / TTS API")
    )
    acct = readiness.get("subscription_account") if isinstance(readiness, dict) else None
    profiles = (readiness.get("matching_chrome_profiles") or []) if isinstance(readiness, dict) else []

    today = _dt.date.today().isoformat()
    lines = [
        "---",
        "schema: use-them-all/media-brief/v1",
        "title: %s" % json.dumps(clean_title, ensure_ascii=False),
        "modality: %s" % mod,
        "updated: %s" % today,
        "---",
        "",
        "# [UTA] %s — Media Production Brief" % clean_title,
        "",
        "## Execution Target",
        "- **Modality**: `%s`" % mod,
        "- **Primary studio / endpoint**: %s" % target_url,
    ]
    if acct:
        lines.append("- **Subscription Google account**: `%s`" % acct)
    if profiles:
        p0 = profiles[0]
        lines.append(
            "- **Local Chrome profile match**: `%s` (directory `%s`)"
            % (p0.get("profile_name") or p0.get("directory"), p0.get("directory"))
        )
    if clean_ratio:
        lines.append("- **Aspect ratio**: `%s`" % clean_ratio)
    if clean_duration:
        lines.append("- **Target duration**: `%s`" % clean_duration)
    if clean_style:
        lines.append("- **Style / direction**: %s" % clean_style)
    if clean_neg:
        lines.append("- **Avoid / negative cues**: %s" % clean_neg)

    section_label = "Scenes / Shot List" if mod == "video" else "Prompts"
    lines.extend(["", "## %s" % section_label])
    for idx, prompt_text in enumerate(clean_prompts, start=1):
        item_heading = "Shot %d" % idx if mod == "video" else "Prompt %d" % idx
        max_ticks = max((len(m.group(0)) for m in re.finditer(r"`+", prompt_text)), default=0)
        fence = "`" * max(3, max_ticks + 1)
        lines.extend([
            "",
            "### %s" % item_heading,
            "",
            "%stext" % fence,
            prompt_text,
            fence,
        ])

    if clean_audio:
        lines.extend(["", "## Audio & Music Cues"])
        for cue in clean_audio:
            lines.append("- %s" % cue)

    lines.append("")
    rendered = "\n".join(lines)
    leaks = scan_for_secrets(rendered, env=env)
    if leaks:
        raise PermissionError("Refusing to write media brief: secret pattern detected (%s)" % ", ".join(leaks))
    return rendered


# --------------------------------------------------------------------------
# CLI entrypoints
# --------------------------------------------------------------------------

def _cmd_check_readiness(args):
    res = check_readiness(
        ledger_path=args.ledger,
        check_api_key=args.check_api_key,
        no_gcloud=args.no_gcloud,
    )
    _emit_json(res)
    return 0


def _cmd_recommend_route(args):
    try:
        res = recommend_route(
            modality=args.modality,
            execution=args.execution,
            count=args.count,
            ledger_path=args.ledger,
            check_api_key=args.check_api_key,
            no_gcloud=args.no_gcloud,
        )
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    _emit_json(res)
    return 0


def _cmd_discover_models(args):
    try:
        res = discover_models(
            api_key_env=args.api_key_env,
            capability=args.capability,
            query=args.query,
            timeout=args.timeout,
        )
    except ValueError as e:
        sys.stderr.write("error: %s\n" % e)
        return 1
    _emit_json(res)
    return 0 if res.get("available") else 1


def _cmd_render_media_brief(args):
    rd = check_readiness(ledger_path=args.ledger, check_api_key=False, no_gcloud=True)
    try:
        markdown = build_media_brief_markdown(
            title=args.title,
            modality=args.modality,
            prompts=args.prompt,
            aspect_ratio=args.aspect_ratio,
            duration=args.duration,
            style=args.style,
            audio_cues=args.audio_cue,
            negative_prompt=args.negative_prompt,
            readiness=rd,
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
    elif args.workspace:
        ws_root = os.path.abspath(os.path.expanduser(args.workspace))
        slug = slugify_title(args.title)
        safe_title = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "-", " ".join(args.title.strip().split())).strip(" .")
        safe_title = _truncate_utf8(safe_title, max_bytes=120)
        stem_before_dot = safe_title.split(".", 1)[0].strip().lower() if safe_title else ""
        if not safe_title or safe_title.lower() in WINDOWS_RESERVED_NAMES or stem_before_dot in WINDOWS_RESERVED_NAMES:
            safe_title = slug
        out_path = os.path.join(ws_root, DEFAULT_MEDIA_ROOT, "%s - Media Brief.md" % safe_title)

    if out_path:
        try:
            parent = os.path.dirname(out_path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(out_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(markdown)
        except OSError as e:
            sys.stderr.write("error: could not write media brief: %s\n" % redact_secrets(str(e)))
            return 1

    if args.json or out_path:
        payload = {
            "ok": True,
            "title": " ".join(args.title.strip().split()),
            "modality": args.modality,
            "shot_count": len([p for p in args.prompt if isinstance(p, str) and p.strip()]),
            "output": out_path,
            "subscription_account": rd.get("subscription_account"),
            "matching_chrome_profiles": rd.get("matching_chrome_profiles"),
        }
        if out_path is None:
            payload["markdown"] = markdown
        _emit_json(payload)
    else:
        _emit_text(markdown)
    return 0


def build_parser():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="subcommand")
    sub.required = True

    p_rd = sub.add_parser(
        "check-readiness",
        help="inspect perks-ledger.md, local Gemini API env vars, Vertex/GCP ADC, and matching Chrome profiles",
    )
    p_rd.add_argument("--ledger", default=DEFAULT_LEDGER, help="perks ledger path (default: %(default)s)")
    p_rd.add_argument("--check-api-key", action="store_true",
                      help="validate a set Gemini API key env var with a free models.list call")
    p_rd.add_argument("--no-gcloud", action="store_true", help="skip calling `gcloud` CLI")
    p_rd.set_defaults(func=_cmd_check_readiness)

    p_rt = sub.add_parser(
        "recommend-route",
        help="recommend the best perk-backed execution target for media or batch API jobs",
    )
    p_rt.add_argument("--modality", required=True, choices=VALID_MODALITIES,
                      help="workload modality")
    p_rt.add_argument("--execution", default="auto", choices=VALID_EXECUTIONS,
                      help="execution style: auto, interactive, scripted, or open_weights (default: %(default)s)")
    p_rt.add_argument("--count", type=int, default=1, help="estimated asset/request batch size (default: %(default)s)")
    p_rt.add_argument("--ledger", default=DEFAULT_LEDGER, help="perks ledger path (default: %(default)s)")
    p_rt.add_argument("--check-api-key", action="store_true", help="validate set Gemini API key online")
    p_rt.add_argument("--no-gcloud", action="store_true", help="skip calling `gcloud` CLI")
    p_rt.set_defaults(func=_cmd_recommend_route)

    p_dm = sub.add_parser(
        "discover-models",
        help="list live models available to an env-var Gemini API key without hardcoded model IDs",
    )
    p_dm.add_argument("--api-key-env",
                      help="uppercase environment variable NAME holding the key (default: auto-detect GEMINI_API_KEY / GOOGLE_API_KEY / GOOGLE_GENAI_API_KEY)")
    p_dm.add_argument("--capability", default="all", choices=VALID_CAPABILITIES,
                      help="filter by inferred capability (default: %(default)s)")
    p_dm.add_argument("--query", help="case-insensitive substring filter on model ID/display name")
    p_dm.add_argument("--timeout", type=float, default=15.0, help="HTTP timeout in seconds (default: %(default)s)")
    p_dm.set_defaults(func=_cmd_discover_models)

    p_mb = sub.add_parser(
        "render-media-brief",
        help="render a secret-checked production brief / shot list for Flow, Flow Music, or Veo",
    )
    p_mb.add_argument("--title", required=True, help="brief or video/music project title")
    p_mb.add_argument("--modality", default="video", choices=VALID_BRIEF_MODALITIES,
                      help="brief modality (default: %(default)s)")
    p_mb.add_argument("--prompt", action="append", required=True,
                      help="scene/shot or asset prompt (repeatable for multi-shot sequences)")
    p_mb.add_argument("--aspect-ratio", help="target aspect ratio, e.g. 16:9, 9:16, 1:1")
    p_mb.add_argument("--duration", help="target duration, e.g. 8s or 3x8s")
    p_mb.add_argument("--style", help="visual or musical style direction")
    p_mb.add_argument("--audio-cue", action="append", default=[],
                      help="sound design, narration, or music cue (repeatable)")
    p_mb.add_argument("--negative-prompt", help="elements or artifacts to avoid")
    p_mb.add_argument("--workspace", help="workspace root (writes brief under <workspace>/.use-them-all/media/)")
    p_mb.add_argument("--output", help="explicit output Markdown path")
    p_mb.add_argument("--ledger", default=DEFAULT_LEDGER, help="perks ledger path (default: %(default)s)")
    p_mb.add_argument("--json", action="store_true", help="emit JSON metadata output")
    p_mb.set_defaults(func=_cmd_render_media_brief)

    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
