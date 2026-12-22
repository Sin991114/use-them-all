# Gemini App <-> Google Drive <-> Antigravity / Gemini CLI Bridge Protocol

## 1. Real Google Drive & Gemini App Behavior

- **Separate quota pools**: The Gemini web/mobile app (chat, Deep Research, Skills / legacy Gems) and local coding agents (Antigravity / Gemini CLI) have independent usage limits, and both can read from the user's Google Drive when signed into the same Google account.
- **Gemini App Skills (personal accounts) vs legacy/Workspace Gems**:
  - Personal Gemini app accounts support open-standard **Skills** (**Menu -> Customize -> Skills -> Add skill -> Upload skill**), accepting either a standalone `SKILL.md` file or a single-skill `.zip` archive with `SKILL.md` directly at the archive root plus optional `references/` documentation (no `.DS_Store`, `__MACOSX`, `__pycache__`, nested `.zip`, or unsupported code files). Once uploaded, invoke the skill in any chat via `/` or `@` (or let Gemini activate it automatically).
  - Because the Gemini web/mobile app cannot access local files or run local desktop tools directly, a Gemini app Skill handles architecture, Deep Research, perk-aware planning, and code/status reviews while Google Drive remains the handoff channel to Antigravity / Gemini CLI.
  - Legacy / Google Workspace **Gems** are still supported for accounts that use Gems instead of Skills (`drive_bridge.py render-gemini-prompt`).
- **How "Export to Docs" actually works**:
  - Clicking **Share & export -> Export to Docs** in the Gemini app creates a **new native Google Doc** (`application/vnd.google-apps.document`) in the **top-level "My Drive" root**, not in a custom subfolder.
  - Its title defaults to the Gemini chat title or the top heading of the exported response (which is why our Gemini Skill and prompt ask Gemini to start plans with `# [UTA] <Project> — Plan`).
  - The Gemini app cannot edit an existing Drive file in place.
- **Local `.gdoc` files are pointers, not text**:
  - Google Drive for desktop syncs native Google Docs as `.gdoc` pointer files (either small JSON pointers containing `doc_id` / `url`, or 0-byte cloud stubs on macOS FileProvider). They never contain the document body. Always export native Google Docs via `gdrive readonly export <FILE_ID> <out.md> --format md` (or ask the user to download/paste as Markdown if `gdrive` is unavailable).
- **How the Gemini app (Skills / legacy Gems) reads build status back**:
  - Any Gemini app conversation (including chats using an uploaded Skill) can read a Markdown (`.md`) or text (`.txt`) file stored in Drive via **+ (Add from Drive)** or the `@Google Drive` Workspace integration.
  - **Legacy Gems live-sync caveat**: A Gemini **Gem** automatically picks up live revisions only for **native Google Docs and Google Sheets** linked from Google Drive (up to 10 knowledge files; start a fresh chat with the Gem after major updates so active-chat context caching does not serve stale text). Uploaded static files (`.md`, `.txt`, `.pdf`) attached to a Gem do **not** live-sync automatically.
  - **`gdrive` CLI boundary**: The `gdrive` plugin CLI uploads and updates regular files (`gdrive mutate upload` / `gdrive mutate update`) in place while preserving their Drive `FILE_ID` and URL, and exports native Google Docs to Markdown (`gdrive readonly export --format md`), but must **not** be used to edit native Google Docs in place.

## 2. Single-Writer Ownership (No Overwrite Races)

| Artifact | Sole Writer | Format in Drive | How the Other Side Reads It |
|---|---|---|---|
| Project plan / spec / Deep Research (`[UTA] <Project> — Plan`) | **Gemini app** (via *Export to Docs*) or user | Native Google Doc (usually in My Drive root) or `.md` | Antigravity / Gemini CLI searches via `gdrive readonly search` / `recent`, then exports read-only via `gdrive readonly export <ID> plan.md --format md` (or `readonly download` for `.md`/`.txt`). Local agents **never** modify or delete the user's plan Doc. (Legacy `[AIP]` plans are still discovered via `recent` or `--query "[AIP]"`.) |
| Build status, test log & review handoff (`[UTA] <Project> - Status.md`) | **Antigravity / Gemini CLI** | Uploaded `.md` file (uploaded once via `gdrive mutate upload`, then updated in place via `gdrive mutate update <STATUS_FILE_ID>`) | Gemini app reads via **+ / Add from Drive** or `@Google Drive` (in any chat or Skill-assisted chat). (If the user maintains a legacy persistent Gem and wants automatic Gem knowledge live-sync, they can open the file once in Google Docs -> *Save as Google Docs* and link that Doc to the Gem, or attach the latest `[UTA] <Project> - Status.md` in chat.) |

## 3. Account Alignment Across Multiple Google Accounts

Many machines have different Google accounts signed into Chrome profiles, Drive for desktop, `gcloud`, and the `gdrive` plugin.

1. Read `~/.gemini/use-them-all/perks-ledger.md` (or legacy `~/.gemini/google-ai-pilot/perks-ledger.md`) if it exists:
   - Check the `- Gemini app ...:` line first; if `unknown` or absent, fall back to `subscription_account`.
2. Check connected accounts with `list_plugin_accounts` (when available). When multiple accounts are connected in the `gdrive` plugin, target the matching account identifier (`<account>` from `list_plugin_accounts`, whether an email or an account slug) explicitly:
   - **macOS / Linux**: `AGY_ACCOUNT=<account> gdrive ...`
   - **Windows (PowerShell)**: `$env:AGY_ACCOUNT = "<account>"; gdrive ...`
3. Distinguish rate limits from sign-in errors: an `Error 403: Quota exceeded ... RATE_LIMIT_EXCEEDED` (`rateLimitExceeded` / `userRateLimitExceeded`) response is a transient Drive API rate limit on the shared OAuth project, **not** an authentication failure. Never tell the user `gdrive` needs re-auth on a rate-limit 403; retry after a short backoff (or pass `--no-recent` / export directly by Doc ID). If `find-plans` succeeds cleanly with zero matches, check account mismatch first before assuming the export failed.

## 4. Local Bridge Workspace Layout

Store local bridge working files under `<workspace>/.use-them-all/bridge/<project-slug>/` (and keep `.use-them-all/` out of version control or in `.gitignore` if inside a git repo unless the user wants it tracked):

- `plan.md` — latest exported plan from the Gemini app (read-only snapshot).
- `[UTA] <Project> - Status.md` — secret-checked single-writer status & review handoff rendered by `drive_bridge.py render-handoff`.
- `gemini-prompt.md` — optional zero-placeholder prompt rendered from `perks-ledger.md` by `drive_bridge.py render-gemini-prompt` (for one-off chats or legacy Gems).
- `bridge-state.json` — tracks `account`, `bridge_folder_id`, `plan_file_id`, `plan_title`, `status_file_id`, and `last_status` so subsequent syncs update the same Drive file ID in place instead of creating duplicates.

Exported Gemini app **Skill** packages (`drive_bridge.py export-gemini-skill --workspace <workspace>`) default to `<workspace>/.use-them-all/gemini-skill/<skill-name>.zip` (or `<workspace>/.use-them-all/gemini-skill/<skill-name>/SKILL.md` with `--format md`).
