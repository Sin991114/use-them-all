---
name: use-them-all-drive-bridge
description: >-
  Bridges plans, specs, Deep Research, and build status between the Gemini app
  and Antigravity / Gemini CLI through Google Drive so both apps share context
  while using separate quota pools. Use when the user wants to read a plan or
  Google Doc exported from the Gemini app ("Export to Docs"), sync a
  single-writer build log or review handoff back to Google Drive for the Gemini
  app, export an upload-ready Gemini app Skill package (.zip or SKILL.md), or
  generate a Gemini app / legacy Gem setup prompt pre-filled from their perks
  ledger.
---

# Gemini app <-> Google Drive <-> Antigravity / Gemini CLI bridge

Goal: let the user brainstorm, research, and write plans in the Gemini web or
mobile app, then execute in Antigravity or Gemini CLI (and optionally publish
build progress back to Drive) with minimal user input and zero overwrite races.

Read [bridge-protocol.md](references/bridge-protocol.md) for how Gemini's
**Export to Docs**, Gemini app **Skills** (`Customize -> Skills -> Upload`),
legacy Gems live-sync, local `.gdoc` pointer files, and single-writer ownership
work. Use [drive_bridge.py](scripts/drive_bridge.py) (`python3` on macOS/Linux;
`python` or `py -3` on Windows) for deterministic URL/ID parsing, read-only plan
discovery, Markdown plan inspection, secret-checked handoff generation, Gemini
app Skill packaging, and zero-placeholder prompt generation.

## 1. Check account alignment (best-effort, non-blocking)

1. If `~/.gemini/use-them-all/perks-ledger.md` (or legacy
   `~/.gemini/google-ai-pilot/perks-ledger.md`) exists, inspect the Gemini app
   account (if recorded) or `subscription_account`. Reading an inbound plan from
   Drive does **not** require running full onboarding first if the ledger is
   missing.
2. If the `gdrive` plugin is installed, follow the `gdrive` skill's setup and
   authentication rules (`gdrive --version`, bare `gdrive` commands). Use
   `list_plugin_accounts` (when available) to check which accounts are
   connected to `gdrive`. When multiple accounts are connected and the target
   account is known, pass that account identifier (email or non-email account
   slug from `list_plugin_accounts`) via `--account <account>` to
   `drive_bridge.py find-plans` and prefix direct `gdrive` commands with
   `AGY_ACCOUNT=<account>` (or `$env:AGY_ACCOUNT = "<account>"; gdrive ...` in
   Windows PowerShell).

## 2. Import a plan from the Gemini app (read-only)

### A. User gave a URL, file ID, or local `.gdoc` / `.md` path

1. Parse and validate the reference first:

   ```bash
   python3 <this-skill-dir>/scripts/drive_bridge.py parse-ref "<url-or-id-or-gdoc>"
   ```

   - If the user pointed to a local `.md` or `.txt` file directly, `parse-ref`
     returns `kind: "local_file"` (`recommended_gdrive_action: "inspect_local"`)
     so you can skip straight to `inspect-plan`.
   - If the user pointed to a `.gdoc` file on Drive for desktop, `parse-ref`
     extracts the `id` when JSON metadata is present (or explains if it is a
     0-byte cloud stub so you can search by title instead). Never read a `.gdoc`
     file as if it contained Markdown text.

2. Fetch the plan read-only into `<workspace>/.use-them-all/bridge/<slug>/plan.md`
   (or a temporary working directory if there is no active project folder):
   - Native Google Doc (`kind: "document"`, or `mimeType: application/vnd.google-apps.document`):

     ```bash
     gdrive readonly export <FILE_ID> "<local-plan.md>" --format md
     ```

   - Regular uploaded Markdown/text file (`kind: "file"`):

     ```bash
     gdrive readonly download <FILE_ID> --out "<local-plan.md>"
     ```

   - Unknown bare ID (`kind: "unknown"`): check `gdrive readonly info <FILE_ID> --json`
     first to decide between `readonly export --format md` and `readonly download`.

### B. User did not give a link ("read the plan I just exported from Gemini")

Remember that **Export to Docs** saves a Google Doc into **My Drive root** named
after the Gemini chat or top heading, not into a subfolder. Run:

```bash
python3 <this-skill-dir>/scripts/drive_bridge.py find-plans --query "<project or [UTA]>"
```

(Legacy `[AIP]` plans are also picked up automatically by `recent`, or pass
`--query "[AIP]"` explicitly.)

- If one clear match stands out, export it with `gdrive readonly export <ID> "<local-plan.md>" --format md`.
- If several recent Docs could match, show a short numbered list (title +
  modified time) and ask the user to pick one.
- If `find-plans` reports `rate_limited: true` (for example `Error 403: Quota
  exceeded ... RATE_LIMIT_EXCEEDED` / `rateLimitExceeded`), `gdrive` hit a
  transient Drive API rate limit on the shared OAuth project — **not** a sign-in
  failure. Do **not** ask the user to reconnect or re-authenticate `gdrive`.
  Check `list_plugin_accounts` (when available), retry after a brief pause (with
  `--no-recent` to halve query count), or ask the user for the Doc URL/ID so you
  can export directly with `gdrive readonly export <FILE_ID> ... --format md`.
- Else if `find-plans` reports `auth_required: true`, follow the `gdrive` skill's
  sign-in flow. If `find-plans` succeeds with zero matches, check whether
  `gdrive` is signed into a different Google account than the Gemini app; if
  `gdrive` is unavailable on this machine, use the degraded fallback in section 5.

### C. Parse and execute the plan

Inspect the exported Markdown plan and record its Drive ID locally:

```bash
python3 <this-skill-dir>/scripts/drive_bridge.py inspect-plan "<local-plan.md>"
python3 <this-skill-dir>/scripts/drive_bridge.py record-state --workspace "<workspace>" --project "<project>" --plan-ref "<FILE_ID>" --plan-title "<title>"
```

Read the full `plan.md`, confirm any high-impact ambiguities in one concise
question if needed, and execute the tasks. **Never** modify, overwrite, or trash
the user's Gemini-exported plan Doc in Drive.

## 3. Publish build status & review handoff back to Drive (single writer)

Only mutate Google Drive when the user asked to sync/bridge status back to Drive
(respecting the `gdrive` skill rule: never run `gdrive mutate` commands unasked).

1. Render the secret-checked handoff Markdown file locally:

   ```bash
   python3 <this-skill-dir>/scripts/drive_bridge.py render-handoff \
     --workspace "<workspace>" \
     --project "<project>" \
     --status ready-for-review \
     --plan-ref "<PLAN_FILE_ID>" \
     --plan-title "<plan title>" \
     --summary "<what was built and verified>" \
     --completed "<item 1>" \
     --deviation "<decision or deviation, if any>" \
     --question "<question for next planning turn in Gemini app>" \
     --json
   ```

   If `render-handoff` exits with code `2`, a secret pattern was detected — remove
   the secret before retrying. Never bypass secret scanning.

2. Upload or update in place using bare `gdrive` (follow the `gdrive` skill's
   permission flow if Antigravity prompts for `gdrive.write`):
   - **First sync** (no `status_file_id` in `bridge-state.json` yet):
     Optionally find or create a `use-them-all-bridge` folder (`gdrive readonly search --name-exact "use-them-all-bridge" --type folder --json`, or `gdrive mutate mkdir "use-them-all-bridge"`), upload the status file:

     ```bash
     gdrive mutate upload "<status-md-path>" --parent <FOLDER_ID>
     ```

     Then save the returned file ID (and folder ID) so all future updates reuse
     the exact same file and URL:

     ```bash
     python3 <this-skill-dir>/scripts/drive_bridge.py record-state \
       --workspace "<workspace>" \
       --project "<project>" \
       --bridge-folder "<FOLDER_ID>" \
       --status-file "<STATUS_FILE_ID>" \
       --status ready-for-review
     ```

   - **Subsequent syncs** (`status_file_id` already recorded):
     Update the existing file in place (never edit native Google Docs with
     `gdrive mutate update`; this status file is an uploaded `.md` file):

     ```bash
     gdrive mutate update <STATUS_FILE_ID> "<status-md-path>"
     ```

3. Tell the user the Drive file name/link (`gdrive readonly url <STATUS_FILE_ID>`)
   so they can attach it via **+ / Add from Drive** or reference `@Google Drive`
   in their next Gemini app chat.

## 4. Export a Gemini app Skill package (or legacy Gem prompt)

### A. Gemini app Skills (recommended for personal accounts)

When the user wants to import Use Them All directly into the Gemini web/mobile
app as a reusable **Skill** pre-filled from `~/.gemini/use-them-all/perks-ledger.md`:

```bash
python3 <this-skill-dir>/scripts/drive_bridge.py export-gemini-skill --workspace "<workspace>" --json
```

- By default this exports a clean single-skill `.zip` archive at
  `<workspace>/.use-them-all/gemini-skill/use-them-all.zip` containing `SKILL.md`
  at the archive root plus `references/bridge-protocol.md` (strictly
  secret-checked; exits with code `2` if any secret is detected).
- Optional flags: `--project "<project>"` to scope `[UTA]` naming to one project,
  `--skill-name <kebab-case>` to customize the Skill name (1..64 chars),
  `--format md --workspace "<workspace>"` (writes
  `<workspace>/.use-them-all/gemini-skill/<skill-name>/SKILL.md`) or `--format md
  --output "<path>/SKILL.md"` for a standalone `SKILL.md` file (exact filename
  `SKILL.md` is required for standalone Gemini app uploads; omit `--output` /
  `--workspace` with `--format md` to print to stdout), `--no-references` for a
  `SKILL.md`-only `.zip`, and `--ledger PATH` when testing with a custom ledger
  path.
- Tell the user to upload the exported `.zip` (or `SKILL.md`) via
  **Gemini app -> Menu -> Customize -> Skills -> Add skill -> Upload skill**,
  then invoke it in any chat with `/use-them-all` or `@use-them-all` (or
  let Gemini activate it automatically).
- If the user has not run local onboarding yet and wants zero-setup Gemini app
  onboarding, point them to the repository's standalone `gemini-app-skill/SKILL.md`
  (direct upload) or `gemini-app-skill/CREATE_WITH_GEMINI.md` (guided **Create
  with Gemini** workflow with `@Google Drive` / `@Gmail` reverse-check).

### B. Legacy / Workspace Gems (or one-off chats)

For accounts that still use **Gems** instead of **Skills**, or for a one-off
chat setup without uploading a Skill:

```bash
python3 <this-skill-dir>/scripts/drive_bridge.py render-gemini-prompt --project "<project>"
```

(Add `--ledger PATH` only when testing with a custom ledger path.) Give the
rendered block to the user to paste into a Gemini chat or legacy Gem
instructions. Note that if they link files to a legacy **Gem**, native Google
Docs live-sync automatically (best picked up in a fresh Gem chat), whereas
uploaded `.md` files in a Gem are static snapshots unless re-attached in chat
via **+ / Add from Drive**.

## 5. Degraded environments (no `gdrive` CLI)

- **Drive for desktop mounted locally (no `gdrive`)**:
  - Plain `.md` / `.txt` files can be read from and written to the synced Drive
    folder directly.
  - Native Google Docs exported via **Export to Docs** appear locally only as
    `.gdoc` pointer stubs — ask the user to download the Doc as Markdown (`.md`)
    from Google Docs (*File -> Download -> Markdown (.md)*) or paste the plan
    text.
- **No `gdrive` and no Drive for desktop (Linux / Windows / headless / Gemini CLI)**:
  - Keep `plan.md`, `[UTA] <Project> - Status.md`, and `gemini-prompt.md` under
    `<workspace>/.use-them-all/bridge/<slug>/`, and exported Gemini app Skill
    packages under `<workspace>/.use-them-all/gemini-skill/`. The user pastes or
    drops the exported plan locally and attaches `[UTA] <Project> - Status.md`
    in the Gemini app.
