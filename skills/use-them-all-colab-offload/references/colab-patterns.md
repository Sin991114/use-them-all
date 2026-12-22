# Google Colab Compute Offloading Reference

## 1. Eligibility & Tier Calibration

Always run `build_colab_notebook.py check-eligibility` (which reads
`~/.gemini/use-them-all/perks-ledger.md` read-only, with fallback to legacy
`~/.gemini/google-ai-pilot/perks-ledger.md`) before selecting GPUs or
promising paid compute units:

| Ledger State | Paid Compute Units? | Recommended Policy |
|---|---|---|
| `family_role: member` | **No** (plan-manager / individual only) | Do **not** assume paid Colab compute units, A100/H100 access, or 24h background execution. Offer free-tier Colab (`T4`, shorter idle/session limits) or local execution unless the user holds a separate Colab subscription. |
| `tier: pro` + `family_role: manager` or `none` | **Yes** (smaller rolling compute-unit pool) | **Frugal mode**: run a tiny local dry-run / 1-batch smoke test first when possible so trivial bugs do not waste GPU startup units; default to `--gpu T4` (or `L4`); keep auto-disconnect enabled. |
| `tier: ultra` + `family_role: manager` or `none` | **Yes** (larger rolling pool + background execution) | **Full offload mode**: use `--gpu L4` / `A100` / `H100` (add `--high-ram` when needed), stream checkpoints and outputs to `--drive-output-dir`, and keep auto-disconnect enabled so finished or crashed jobs never idle on high-burn GPUs. |
| `tier: free` or `tier: plus` (without separate active Colab Pro in ledger) | **No** | Offer free-tier Colab (`T4`, shorter idle/session limits, no 24h background execution) or local execution. Do **not** re-prompt for confirmation if the ledger is already confirmed. |
| `tier: unknown` / `family_role: unknown` / `ledger_stale: true` | **Unverified / Stale** | Refresh via `use-them-all-perks-onboarding` if `ledger_stale` is `true`, or confirm unverified `subscription_account` / `tier` / `family_role` in one line (per `rules/AGENTS.md`) before burning paid compute units. |

## 2. Three Execution Paths (From Most Automated to Zero-Tool Fallback)

### Path A: Direct Remote Execution via `colab-mcp` (when configured)

- Check whether Colab MCP tools are active in the session (or
  `detect_signals.py` reports `mcp.colab_mcp_configured: true`).
- When active, execute cells, inspect outputs, and iterate directly against the
  user's open Colab session without manual file handoffs.
- **Optional setup (only if the user asks to connect Colab MCP)**:
  - Official server: `googlecolab/colab-mcp`
  - Prerequisites: `python`, `git`, Astral `uv` (`uvx`), an open Google Colab
    browser session signed into `subscription_account`, and an MCP client that
    supports `notifications/tools/list_changed`.
  - MCP entry (never edit `mcp_config.json` or Gemini CLI's `~/.gemini/settings.json` without explicit user permission):

    ```json
    {
      "mcpServers": {
        "colab-mcp": {
          "command": "uvx",
          "args": ["git+https://github.com/googlecolab/colab-mcp"],
          "timeout": 30000
        }
      }
    }
    ```

### Path B: Automated Drive Notebook Upload + Result Pull via `gdrive` CLI

When `colab-mcp` is not configured, use `build_colab_notebook.py build` + the
`gdrive` plugin CLI so the user only clicks **one link** (and **Run all**):

1. Build and validate the `.ipynb` locally with `--drive-output-dir "use-them-all-artifacts/<project>/<run>"`.
2. Upload as a native Colab notebook (the MIME type
   `application/vnd.google.colaboratory` is required for Drive and Colab links
   to recognize it as a Colab notebook):
   - **macOS / Linux** (check `list_plugin_accounts` when available and pass the
     matching `<account>` identifier when multiple accounts are connected):

     ```bash
     AGY_ACCOUNT=<account> gdrive mutate upload "<notebook.ipynb>" --mime-type "application/vnd.google.colaboratory" --parent <FOLDER_ID>
     ```

   - **Windows (PowerShell)**:

     ```powershell
     $env:AGY_ACCOUNT = "<account>"; gdrive mutate upload "<notebook.ipynb>" --mime-type "application/vnd.google.colaboratory" --parent <FOLDER_ID>
     ```

   - Updating an existing notebook in place (preserves its `FILE_ID` and URL):

     ```bash
     gdrive mutate update <FILE_ID> "<notebook.ipynb>" --mime-type "application/vnd.google.colaboratory"
     ```

3. Generate the direct launch URL (`build_colab_notebook.py colab-url <FILE_ID>`):
   `https://colab.research.google.com/drive/<FILE_ID>`
   Remind the user to open it in the browser profile signed into
   `subscription_account` (opening in a different Google profile lands on free
   Colab or hits Drive permission errors).
4. Once finished, inspect `run-manifest.json`, `colab-run.log`, and output
   artifacts in `MyDrive/use-them-all-artifacts/<project>/<run>/` using
   `gdrive readonly search` / `gdrive readonly ls` and pull results back locally
   with `gdrive readonly download <ARTIFACT_ID> --out <local-path>`.

### Path C: Degraded Fallback (No `colab-mcp` and No `gdrive` CLI)

- **Drive for desktop mounted locally**: write `<notebook.ipynb>` into the
  synced Drive folder under `subscription_account` and read artifacts back from
  the synced output folder when the run completes.
- **No Drive integration (Linux / Windows / headless)**: build `<notebook.ipynb>`
  with `--no-mount-drive` (and, if needed, add a small `google.colab.files.download`
  snippet for archiving `/content/colab-outputs`) and ask the user to upload it
  at `https://colab.research.google.com/#create=true` (*File -> Upload notebook*).

## 3. Crash-Safe Cleanup & Secrets Hygiene

- **Why `drive.flush_and_unmount()` runs before `runtime.unassign()`**:
  Colab mounts `/content/drive` through a FUSE writeback cache. Calling
  `runtime.unassign()` immediately after writing large model checkpoints can
  terminate the VM before pending writes finish uploading to Google Drive.
  `build_colab_notebook.py` runs workloads inside a single `try ... finally:`
  harness (so even crashed runs execute cleanup, unlike a separate final cell
  that Jupyter skips on exception), writes `run-manifest.json` +
  `colab-run.log`, flushes and unmounts Drive, and then unassigns the runtime.
- **Background execution**:
  Colab does **not** have an official `.ipynb` JSON flag that forces 24-hour
  background execution. On eligible Pro+ / Google AI Ultra accounts, background
  execution is controlled by Colab's runtime UI (*Runtime -> Change runtime
  type*) and active compute-unit balance.
- **Secrets in Colab**:
  Never hardcode API keys or tokens in `.ipynb` cells (`build_colab_notebook.py`
  scans and rejects them). Pass `--colab-secret GEMINI_API_KEY` (only the secret
  **name**, never its value) and instruct the user to store the value once in
  Colab's left-sidebar **Secrets** panel (key icon) with notebook access toggled
  on.
