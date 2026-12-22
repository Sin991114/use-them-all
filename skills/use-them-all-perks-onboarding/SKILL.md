---
name: use-them-all-perks-onboarding
description: >-
  Detects which Google AI subscription (Plus, Pro, or Ultra) and which perks the
  user has (Colab, Gemini API or Developer Program credits, Flow, Drive storage,
  YouTube Premium, and others), then writes them to the perks ledger at
  ~/.gemini/use-them-all/perks-ledger.md. Use when the ledger is missing or
  stale, when the user asks what perks or benefits their Gemini or Google AI
  plan includes, or after they change plans.
---

# Google AI perks onboarding

Goal: find out which perks the user has while asking them as little as possible,
and write the results to the ledger. The user should only have to confirm one
line and do the few things only they can do, such as signing in or adding a
card.

## 1. Collect local signals (no user input)

Run [detect_signals.py](scripts/detect_signals.py) (`python3` on macOS/Linux; `python` or `py -3` on Windows):

```bash
python3 <this-skill-dir>/scripts/detect_signals.py --check-api-key
```

The script prints JSON and never prints secrets. To use a different ledger path
(for example in a test), add `--ledger PATH`, and use that path everywhere below.
If `ledger.exists` is true (a 30-day refresh or user-requested re-check), read
the existing ledger **before** updating it so you preserve previously
user-confirmed facts (`subscription_account`, `tier`, `family_role`, Gemini app
account, and non-env-var secret locations such as macOS Keychain, Windows
Credential Manager, or Linux Secret Service / `secret-tool`) unless newer
verified checks or the user contradict them.

Key fields:

- `drive_desktop.accounts`, `chrome_profiles`, `gcloud`: Google accounts found
  on this machine.
- `drive_quota`: storage usage and `limit_gb` from the `gdrive` plugin CLI. This
  is a **weak tier hint only**: family members see the shared family pool,
  non-AI Google One plans use the same storage sizes, and the `gdrive` plugin
  may be signed in to a different account. Never base the tier or subscription
  account on Drive quota alone.
- `gemini_api_key`, `mcp.colab_mcp_configured`, `plugins`, `gmail_cli`: which
  perks and integrations are already set up locally (`plugins.gmail_plugin` can
  be `true` while `gmail_cli.available` is `false` until initialized via the
  `gmail` skill).
- `ledger`: whether the perks ledger exists (checking `~/.gemini/use-them-all/perks-ledger.md` first, with automatic read fallback to legacy `~/.gemini/google-ai-pilot/perks-ledger.md` if present) and whether `next_check` is stale. When refreshing a legacy fallback ledger, write the updated ledger to `~/.gemini/use-them-all/perks-ledger.md`.

## 2. Work out the account, tier, and family role

1. **Check the user's browser session (if available, read-only)**:
   - If you have a browser tool/skill that can read the user's signed-in browser
     session without signing in for them, check:
     - `https://one.google.com/` (or `https://one.google.com/benefits`) for the
       active Google AI / Google One plan (`plus`, `pro`, `ultra`, or `free`)
       and which Google account holds it.
     - `https://myaccount.google.com/family/details` to see whether the account
       is the family plan `manager`, a `member`, or `none`.
     - Optionally, `https://aistudio.google.com/apikey` (read-only) to see if
       billing or API keys are already set up.
   - Record which Google account was signed in on the page you inspected. If
     multiple Chrome profiles exist and the checked profile shows no paid plan,
     note that other profiles were not checked instead of assuming no paid plan
     exists, and confirm in step 5.
   - Do **not** sign in on the user's behalf, accept terms, change account
     settings, or pay for anything. If no logged-in browser session is
     accessible, proceed to the read-only Gmail fallback in step 2 below (or
     carry forward previously confirmed ledger values / ask once in step 5).
2. **Read-only Gmail plugin fallback (only if browser inspection was unavailable
   or inconclusive)**:
   - Use this fallback only when step 1 could not verify `one.google.com` or
     `myaccount.google.com/family/details`, and the `gmail` plugin is already
     installed (`plugins.gmail_plugin: true` or `gmail_cli.available: true`).
   - **Follow the `gmail` skill's exact CLI and auth rules**:
     - Verify readiness with bare `gmail --version` (if `plugins.gmail_plugin`
       is `true` but `gmail` is not yet on `PATH`, follow the `gmail` skill's
       one-time Setup step first, or skip Gmail fallback if unavailable; once
       ready, always run bare `gmail`, never the script by path). Never run
       `gmail auth login` or `gmail auth status` inside Antigravity. Never pipe
       `gmail` output to `grep`, `egrep`, or `awk`. Use `--max N` (never
       `--max_results`, `--limit`, `-n`, or `-l`). Place `--` before any query
       starting with `-`. On Windows `.cmd` shims, avoid literal `"` inside
       inline search queries.
     - **Account alignment (`list_plugin_accounts` & `AGY_ACCOUNT`)**: Call
       `list_plugin_accounts` (when available) to inspect which Google accounts
       are connected to the `gmail` plugin. When multiple accounts are connected
       and a target account is known (or when checking candidate accounts),
       target it explicitly with `AGY_ACCOUNT=<account> gmail ...` (PowerShell:
       `$env:AGY_ACCOUNT = "<account>"; gmail ...`) or pass
       `--gmail-account <account>` to `detect_signals.py --no-drive --check-gmail`.
       Record which Gmail account was actually inspected.
     - **Auth, rate-limit, and scope errors**:
       - If `gmail` reports `"needs authentication"` or `"no credentials found"`
         (`auth_required: true`), do **not** run `gmail auth login` and do
         **not** interrupt onboarding with an OAuth sign-in loop just to guess
         the tier — skip the Gmail fallback and ask the user once in step 5.
       - If `gmail` hits a transient rate limit (`rate_limited: true`, for
         example `Error 403 ... RATE_LIMIT_EXCEEDED` / `429`), this is **not** a
         sign-in failure — never tell the user to re-authenticate Gmail; retry
         once or skip the Gmail fallback and confirm in step 5.
       - If `gmail` reports a `403` about insufficient authentication scopes,
         missing permissions, or a local security policy block
         (`"violates the current security policy"`, `scope_error: true`),
         report/skip without asking for re-auth.
     - **Run strictly `readonly` searches (never `mutate`)**:
       - Either run `python3 <this-skill-dir>/scripts/detect_signals.py --no-drive --check-gmail`
         (adding `--gmail-account <account>` when selecting an account), or run
         bare `gmail readonly search` directly:

         ```bash
         gmail readonly search "from:(payments-noreply@google.com OR googleplay-noreply@google.com OR googleone-noreply@google.com) ((Google One) OR (Google AI) OR (Gemini Advanced))" --max 5
         gmail readonly search "from:(family-noreply@google.com OR families-noreply@google.com) OR (from:googleone-noreply@google.com family)" --max 5
         gmail readonly search "from:(google.com OR youtube.com) ((Google Developer Program) OR (AI Studio) OR (Google Cloud) OR (YouTube Premium))" --max 5
         ```

       - If candidate emails appear, inspect the most recent relevant messages
         with `gmail readonly read "<query>" --max 3` (avoid `--json` on
         `readonly read` so HTML boilerplate is stripped into plain text) to:
         - Separate **real billing receipts / renewals / upgrades /
           cancellations / downgrades** from **promotional marketing emails**
           ("Try Google AI Pro", "Upgrade to Ultra"), making sure a newer
           cancellation or downgrade overrides an older receipt.
         - Separate **family plan manager** signals (payer receipts + managing/sharing
           Google One with family) from **family group member** signals (joined
           someone else's family group or receiving shared Google One without
           payer receipts) and **individual (`none`)** signals.
     - **Security and blind spots**:
       - Never click links inside emails, and never copy raw card numbers,
         billing addresses, order IDs, receipt dumps, or secret tokens into the
         ledger or chat.
       - Treat Gmail inferences strictly as **unverified hints** until confirmed
         in step 5 (`tier_source: gmail_inferred`, `confirmed_by_user: false`).
         Explicitly note blind spots: Apple App Store / carrier / partner
         billing, deleted emails, subscriptions billed on another Google
         account, Workspace/student plans, and very recent tier changes.
3. **Subscription account**:
   - Use the account verified at `https://one.google.com/` if available;
     otherwise carry forward a previously user-confirmed `subscription_account`
     from the existing ledger if present.
   - Else if the Gmail fallback found consistent billing receipts on a known
     connected Gmail account, record it as the inferred candidate to confirm in
     step 5 (keeping `confirmed_by_user: false` until the user replies).
   - Otherwise, list the Google accounts found locally (`drive_desktop.accounts`,
     `chrome_profiles`, `gcloud`). If only one account appears, note it as the
     candidate; if multiple appear, record `subscription_account: unknown` and
     ask which account holds the subscription in step 5.
   - **Gemini app account (optional)**: Used by `use-them-all-drive-bridge` so
     Antigravity / Gemini CLI and the Gemini app point to the same Google Drive
     account.
     Carry forward a previously known Gemini app account from the existing
     ledger if present; otherwise record `unknown`. Only ask which account the
     Gemini app uses when multiple Google accounts exist and Drive bridge
     workflows are directly relevant to the user's task (optional otherwise).
4. **Tier**:
   - If verified at `https://one.google.com/`, record `free`, `plus`, `pro`, or
     `ultra` and set `tier_source: one.google.com`.
   - Else if the existing ledger has a previously confirmed tier
     (`confirmed_by_user: true` and `tier != unknown`), carry it forward with
     `tier_source: user_confirmed` (unless the user asked to change plans).
   - Else if the Gmail fallback found consistent, non-promotional billing
     receipts not superseded by a newer cancellation/downgrade, record the
     inferred tier with `tier_source: gmail_inferred` and keep
     `confirmed_by_user: false` so step 5 asks for a single-word confirmation.
   - Otherwise, set `tier: unknown` and record any Drive storage hint in
     `tier_source` (for example, `unverified (gdrive quota 20480.0 GB)`). Do not
     claim an unverified storage size as a confirmed Google AI plan; ask the
     user to confirm their plan in step 5.
5. **Family role** (`manager`, `member`, `none`, or `unknown`):
   - Record what you verified at `https://myaccount.google.com/family/details`,
     else carry forward a previously confirmed role from the existing ledger,
     else record a Gmail-inferred role (with `confirmed_by_user: false` to
     confirm in step 5), or leave it `unknown` and include it in step 5. It
     matters because some perks (such as Colab paid tiers and Developer Program
     credits) may be plan-manager-only.

## 3. Get the current perk list for that tier

Read [perks-catalog.md](references/perks-catalog.md). It contains hints, not
facts. Then check the live pages it lists (use `search_web` or the browser) and
use what you find there for the user's tier (or likely tier if still unconfirmed)
and country. If you cannot check a perk, mark it `unknown`. Do not present
unverified hints as fact.

## 4. Check activation where you can (no user input)

- **Gemini API key**: inspect `gemini_api_key` and never record the key itself:
  - `gemini_api_key.check.valid` is `true`: mark active and record **which env
    var** (`gemini_api_key.check.env_var`) holds the key.
  - `gemini_api_key.check.valid` is `null` (offline/unreachable or transient
    HTTP `429`/`5xx` while `gemini_api_key.env_vars_present` is non-empty):
    record the env var (`check.env_var` or `env_vars_present`) as present with
    verification indeterminate/offline — do **not** tell the user to claim
    credits or link billing.
  - `gemini_api_key.check.valid` is `false` (`gemini_api_key.env_vars_present`
    is non-empty, but the key failed format check or was rejected with an HTTP
    status such as `400`/`403`): record which env var is set, note the invalid
    status (`http_status` or `error`), and offer to verify or recreate the key
    in AI Studio.
  - `gemini_api_key.env_vars_present` is empty: check whether the existing
    ledger already records a non-env-var key location (for example macOS
    Keychain, Windows Credential Manager, Linux Secret Service / `secret-tool`,
    or a shell profile) and preserve it. Only if no key is found and none was
    previously recorded, mark `"needs user: claim credits / link billing in AI
    Studio"`. Once the user has done that, if a browser automation tool
    (`chrome-devtools-plugin` / `cua-driver`) is available you can offer to
    create the key in AI Studio through the browser; otherwise guide the user to
    create the key at `https://aistudio.google.com/apikey` and set the env var
    or store it where they choose (such as macOS Keychain, Windows Credential
    Manager, Linux Secret Service / `secret-tool`, or a shell profile).
- **Colab**: if `mcp.colab_mcp_configured` is false, mark it "available, not
  connected" (or "unverified until tier/family role confirmed"). Do not install
  MCP servers during onboarding unless the user asks.
- **Drive**: distinguish the signals and error modes carefully:
  - `plugins.gdrive_plugin`: whether the `gdrive` plugin is installed.
  - `drive_quota.available`: whether the `gdrive` CLI is on `PATH` **and** the
    quota call succeeded (`plugins.gdrive_plugin` can be `true` while
    `drive_quota.available` is `false`).
  - `drive_quota.rate_limited` vs `drive_quota.auth_required`:
    - If `drive_quota.rate_limited` is `true` (for example `Error 403: Quota
      exceeded ... RATE_LIMIT_EXCEEDED` / `rateLimitExceeded`), `gdrive` hit a
      transient Drive API rate limit on the shared OAuth project — this is
      **not** a sign-in failure. Check `list_plugin_accounts` (when available) to
      confirm which account is connected, and **never** record `"gdrive plugin
      needs re-auth"` or ask the user to reconnect `gdrive`.
    - Only tell the user `gdrive` needs sign-in when `drive_quota.auth_required`
      is `true` (such as `"needs authentication"` or `"no credentials found"`).
  - `drive_desktop`: macOS local mount account detection (`~/Library/CloudStorage`);
    on Windows `DriveFS` mount letters do not expose account emails, and Linux
    has no Drive for desktop.

Do not pay for anything, accept terms, or change account settings on the
user's behalf.

## 5. Write the ledger, then confirm once

1. Create the parent directory, then write the ledger using
   [ledger-template.md](references/ledger-template.md). Set `checked` to today
   and `next_check` to today + 30 days (plain `YYYY-MM-DD`). Keep it under about
   60 lines.
   - If you are refreshing an already-confirmed ledger (`confirmed_by_user: true`)
     and `subscription_account`, `tier`, and `family_role` are still known and
     unchanged, keep `confirmed_by_user: true`, mention the refresh in one line,
     and continue directly with the user's task without re-asking already
     confirmed questions.
   - Otherwise, set `confirmed_by_user: false` and proceed to step 2 below.
2. Show the user **one** short message:
   - one detection summary line, for example:
     - when browser-verified: `Detected: Google AI Ultra on you@gmail.com ·
       family role: manager · Colab not connected · no Gemini API key`
     - when inferred from Gmail fallback: `Inferred from Gmail on you@gmail.com:
       Google AI Pro · family role: manager (unverified — Gmail can miss App
       Store/carrier billing, deleted emails, or recent plan changes) · Colab
       not connected · no Gemini API key`
     - when local-only: `Detected locally: 20 TB Drive storage, accounts
       [a@gmail.com, b@gmail.com] · plan & family role unverified · Colab not
       connected · no Gemini API key`
   - one short confirmation question covering only what could not be verified
     (a single-word confirmation like "yes" / correction when Gmail-inferred; or
     subscription account if multiple accounts exist, plan tier, family role,
     and the Gemini app account only if relevant to the user's task)
   - a list of "needs you" items, one link and one sentence each (for example
     linking billing in AI Studio). Leave out anything optional the user has not
     asked for.
3. After the user replies, apply their corrections (updating
   `subscription_account`, `tier` with `tier_source: user_confirmed` if
   confirmed by the user, `family_role`, and the perk table if the tier changed
   or was previously `unknown`). Set `confirmed_by_user: true` **only** when all
   required core items (`subscription_account`, `tier`, and `family_role`) are
   resolved (leave `confirmed_by_user: false` if any remain `unknown`), and
   continue with the task that started onboarding.

## Verify

Rerun `python3 <this-skill-dir>/scripts/detect_signals.py --no-drive` (use
`python` or `py -3` on Windows, adding `--ledger PATH` if you used a custom
ledger path) and check that `ledger.exists` is true and `ledger.stale` is
false.
