# Use Them All (v0.4)

An Antigravity plugin and **Gemini CLI extension** (plus a **Gemini app Skill**
exporter) that remembers which Google AI subscription perks you already pay for
(Google AI Plus, Pro, or Ultra: Colab GPUs, Gemini API & Vertex credits, Flow &
Flow Music, Drive storage, YouTube Premium, and more), routes AI
video/audio/image and batch API workloads to your credits instead of burning
local laptop CPU/RAM, offloads heavy compute jobs to Google Colab, and bridges
plans and build status between the Gemini app and Antigravity / Gemini CLI
through Google Drive.

## What it contains

| Part | What it does |
|---|---|
| `plugin.json` / `gemini-extension.json` | Manifests for **Antigravity** (`plugin.json`) and **Gemini CLI** (`gemini-extension.json`, pointing `contextFileName` to `rules/AGENTS.md` and exposing all four skills under `skills/`). |
| `rules/AGENTS.md` | An always-on rule (~38 lines). It tells the agent to read the perks ledger before heavy compute, media generation, bulk API calls, or paid provisioning, runs onboarding when the ledger is missing or stale, and routes API/media jobs, Colab jobs, and Gemini app <-> Drive handoffs to their dedicated skills. |
| `skills/use-them-all-perks-onboarding/` | Collects local signals with `scripts/detect_signals.py` (Python 3.8+ stdlib only), checks your Google One plan in the browser when available (or falls back to read-only `gmail` plugin search for Google One / Play receipts and family notices when browser inspection is unavailable), refreshes current perk hints, writes `~/.gemini/use-them-all/perks-ledger.md`, and asks you to confirm one line. Never prints secrets. |
| `skills/use-them-all-credits-and-media/` | Routes AI video, music, speech, batch image, and scripted/bulk LLM or embedding jobs to Flow (`flow.google.com` / `flowmusic.app`), AI Studio Developer Program Gemini API credits (`GEMINI_API_KEY`), GCP/Vertex AI credits (`vertexai=True` + ADC), or Colab GPUs via `scripts/credits_and_media.py` (Python 3.8+ stdlib only) — with live `models.list` discovery (no hardcoded model IDs) and secret-checked production briefs. |
| `skills/use-them-all-colab-offload/` | Checks paid Colab eligibility (`tier` and `family_role` in the ledger), runs jobs directly via `colab-mcp` when configured, or uses `scripts/build_colab_notebook.py` (Python 3.8+ stdlib only) to package secret-checked, crash-safe `.ipynb` notebooks (`drive.flush_and_unmount()` before `runtime.unassign()` in `finally:`) and upload them to Drive via `gdrive` as `application/vnd.google.colaboratory` with a direct `https://colab.research.google.com/drive/<ID>` launch link. |
| `skills/use-them-all-drive-bridge/` | Connects the Gemini app and Antigravity / Gemini CLI across separate quota pools via Google Drive. Uses `scripts/drive_bridge.py` (Python 3.8+ stdlib only) to discover and export native Google Docs created by Gemini's **Export to Docs** (read-only), publish secret-checked single-writer `[UTA] <Project> - Status.md` updates back to Drive, export upload-ready **Gemini app Skill** packages (`.zip` / `SKILL.md`), and render zero-placeholder Gemini app / legacy Gem setup prompts pre-filled from your perks ledger. |
| `gemini-app-skill/` | Ready-to-use Gemini web/mobile app Skill files that require no local Python setup: [`SKILL.md`](gemini-app-skill/SKILL.md) (upload directly; reverse-checks `@Google Drive` & `@Gmail` first and confirms in one line) and [`CREATE_WITH_GEMINI.md`](gemini-app-skill/CREATE_WITH_GEMINI.md) (locked prompt for **Customize -> Skills -> Create with Gemini** so Gemini does not drift on the `[UTA]` Drive bridge protocol or safety rules). |

The ledger is stored at `~/.gemini/use-them-all/perks-ledger.md`, outside the
plugin, so it survives reinstalls (existing
`~/.gemini/google-ai-pilot/perks-ledger.md` ledgers are also read automatically
as a fallback until migrated). Per-project local bridge, media, and Colab
working files default to `<workspace>/.use-them-all/`.

## Install

Requires **Python 3.8+** (`python3` on macOS/Linux; `python` or `py -3` on Windows).

Easiest: paste this into a new Antigravity conversation and let the agent do it:

> Install the Antigravity plugin from `https://github.com/Sin991114/use-them-all`
> into `~/.gemini/config/plugins/use-them-all` (symlink on macOS/Linux, or clone
> / `mklink /J` on Windows). Then check which Google AI subscription perks I have.

Or by hand:

**macOS / Linux:**

```bash
git clone https://github.com/Sin991114/use-them-all.git ~/src/use-them-all
mkdir -p ~/.gemini/config/plugins
ln -s ~/src/use-them-all ~/.gemini/config/plugins/use-them-all
```

Keep the cloned folder: the symlink breaks if you delete or move it.

**Windows (PowerShell or Command Prompt):**

Clone directly into the plugins folder:

```powershell
mkdir "$env:USERPROFILE\.gemini\config\plugins" -Force
git clone https://github.com/Sin991114/use-them-all.git "$env:USERPROFILE\.gemini\config\plugins\use-them-all"
```

Or clone elsewhere (for example `%USERPROFILE%\src\use-them-all`) and create a
directory junction in Command Prompt:

```bat
mkdir "%USERPROFILE%\.gemini\config\plugins"
mklink /J "%USERPROFILE%\.gemini\config\plugins\use-them-all" "%USERPROFILE%\src\use-them-all"
```

Start a new Antigravity conversation (restart Antigravity if the plugin is not
picked up immediately). Then try:

- `"Check which Google AI subscription perks I have."`
- `"Read the latest project plan I exported from the Gemini app to Google Drive."`
- `"Export a Gemini app Skill package from my perks ledger."`
- `"Generate a 3-shot intro video and background track using my Google AI perks instead of running locally."`
- `"Offload this training job to my Google Colab perk."`

### Gemini CLI

Install directly as a Gemini CLI extension (reads root `gemini-extension.json`,
loads `rules/AGENTS.md` via `contextFileName`, and discovers all four skills
under `skills/` automatically):

```bash
gemini extensions install https://github.com/Sin991114/use-them-all
```

Or validate and link a local clone during development:

```bash
gemini extensions validate ~/src/use-them-all
gemini extensions link ~/src/use-them-all
```

### Gemini app (Skills / legacy Gems)

Choose whichever Gemini app setup fits you best:

1. **Zero-setup direct upload (no Python required):**
   Download [`gemini-app-skill/SKILL.md`](gemini-app-skill/SKILL.md) and upload it in Gemini via **Menu -> Customize -> Skills -> Add skill -> Upload skill**. On first use it reverse-checks `@Google Drive` (for an existing `[UTA]` ledger or handoff) and `@Gmail` (read-only billing receipts & family notices), then asks for a single-word confirmation (falling back to one short question only when Workspace/Gmail is disabled or finds no matching emails).
2. **Guided creation inside Gemini app (Create with Gemini):**
   Open [`gemini-app-skill/CREATE_WITH_GEMINI.md`](gemini-app-skill/CREATE_WITH_GEMINI.md), go to **Menu -> Customize -> Skills -> Add skill -> Create with Gemini**, and paste the locked prompt. Gemini reverse-checks `@Google Drive` & `@Gmail`, confirms your plan in one line, and generates a personalized Skill without drifting on the `[UTA]` bridge protocol or security rules.
3. **Personalized local export from your perks ledger (`.zip` or `SKILL.md`, zero secrets):**

   ```bash
   python3 skills/use-them-all-drive-bridge/scripts/drive_bridge.py export-gemini-skill --workspace . --json
   ```

   This writes `.use-them-all/gemini-skill/use-them-all.zip` containing `SKILL.md`
   at the archive root plus `references/bridge-protocol.md` (pass `--format md
   --workspace .` to write `.use-them-all/gemini-skill/use-them-all/SKILL.md`,
   `--format md --output SKILL.md` for an explicit standalone `SKILL.md` file, or
   `--project "<Project>"` to scope `[UTA]` naming to one project). Upload it via
   **Menu -> Customize -> Skills -> Add skill -> Upload skill**.

Once added, invoke the Skill in any Gemini chat with `/use-them-all` or
`@use-them-all` (or let Gemini trigger it automatically).

If your account (for example a Google Workspace tier) still uses legacy **Gems**
instead of **Skills**, render a paste-ready instruction block with:

```bash
python3 skills/use-them-all-drive-bridge/scripts/drive_bridge.py render-gemini-prompt --project "<Project>"
```

## What you will be asked to do

- Confirm one detection line covering your plan tier, whether you are the family
  plan manager, and (when multiple accounts exist) which account holds the
  subscription.
- Optionally, do the steps only you can do: claiming Developer Program credits
  or linking billing in AI Studio, clicking one direct Colab notebook link (or
  approving `colab-mcp` OAuth once), and clicking **Export to Docs** in the
  Gemini app when handing a plan to Antigravity / Gemini CLI.

## Tests

Requires Python 3.8+ (`python` or `py -3` on Windows):

```bash
python3 -m unittest discover -s tests -v
```

## Known limits

- Subscription tier and family role (manager or member) cannot be determined
  reliably from local files alone. Drive quota is only a weak hint (family
  members see the shared pool, and non-AI Google One plans use the same sizes),
  so the agent checks `https://one.google.com/` in your browser when a browser
  tool is available, falls back to read-only `gmail` plugin search (or `@Gmail`
  in the Gemini app) for recent Google One / Play billing receipts and family
  notices when connected, or asks you to confirm once. Gmail inference is still
  a hint requiring one-line confirmation because it can miss Apple App Store,
  carrier, or partner billing, deleted emails, subscriptions under another
  Google account, Workspace/student plans, or recent upgrades/downgrades.
- Paid Colab compute units and monthly Developer Program / Gemini API credits
  typically apply only to the individual subscriber or family plan manager, not
  family group members; `use-them-all-credits-and-media`,
  `use-them-all-colab-offload`, and `use-them-all-drive-bridge` enforce this
  boundary based on your confirmed ledger. AI Studio Developer Program credits
  (`GEMINI_API_KEY` on `generativelanguage.googleapis.com`) and GCP / Vertex AI
  credits (`vertexai=True` with Application Default Credentials) are separate
  pools and are never interchangeable.
- Drive for desktop email extraction only works on macOS
  (`~/Library/CloudStorage`). On Windows, `DriveFS` mount drive letters do not
  expose account emails; on Linux, Drive for desktop is unavailable. Local
  `.gdoc` files synced by Drive for desktop are pointer stubs without document
  text and must be exported to Markdown via `gdrive readonly export --format md`.
- Local browser account probing reads Chrome and Chromium `Local State` files
  only; other browsers are not probed.
- `detect_signals.py` only detects Gemini API keys present in standard
  environment variables (`GEMINI_API_KEY`, `GOOGLE_API_KEY`,
  `GOOGLE_GENAI_API_KEY`), and only validates them online when
  `--check-api-key` is passed. Keys stored in OS keychains (macOS Keychain,
  Windows Credential Manager, Linux Secret Service) are preserved by location
  name in the ledger.
- Automated Drive plan search, Markdown export, status sync, and Colab `.ipynb`
  upload require the `gdrive` plugin CLI on `PATH`, authenticated to the same
  Google account used in the Gemini app / Colab (`AGY_ACCOUNT=<account>` from
  `list_plugin_accounts` when multiple accounts are connected), and within Drive
  API rate limits (transient `Error 403 ... RATE_LIMIT_EXCEEDED` responses on
  shared OAuth quotas are retried/flagged separately from sign-in errors).
  Without `gdrive`, the skills degrade cleanly to local `.use-them-all/` files.
- Gemini's **Export to Docs** saves native Google Docs to the top-level **My
  Drive** root (not a subfolder). Uploaded **Gemini app Skills**
  (**Customize -> Skills -> Upload**) accept a standalone `SKILL.md` or a
  single-skill `.zip` with `SKILL.md` at the archive root, and cannot execute
  local desktop tools or read your local filesystem directly — Google Drive
  remains the handoff channel to Antigravity / Gemini CLI. For accounts still on
  legacy / Workspace **Gems**, Gems live-sync native Google Docs/Sheets from
  Drive (best refreshed in a new chat) whereas uploaded `.md` files attached to
  a Gem are static snapshots unless attached in chat via **+ / Add from Drive**.
- When running inside **Gemini CLI** instead of Antigravity, Antigravity-only
  built-ins (`generate_image`, `list_plugin_accounts`, and the Antigravity
  `gdrive` / `gmail` plugin CLIs) are unavailable unless configured separately;
  image, Gmail fallback, and Drive workflows fall back cleanly to API/Flow/Colab,
  one-line confirmation, and local `.use-them-all/` files.
- Direct agent execution inside Colab via `colab-mcp`
  (`googlecolab/colab-mcp`) is optional and requires `python`, `git`, `uv`
  (`uvx`), an open Colab browser session, and client support for MCP dynamic
  tool notifications. Colab 24-hour background execution on eligible paid tiers
  is controlled in Colab's runtime UI (*Runtime -> Change runtime type*), not by
  an `.ipynb` JSON flag.
