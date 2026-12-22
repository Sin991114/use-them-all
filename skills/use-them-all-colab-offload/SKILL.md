---
name: use-them-all-colab-offload
description: >-
  Offloads heavy compute jobs (GPU/TPU ML training, fine-tuning, batch
  inference, embeddings, hyperparameter sweeps, or large data processing) to
  Google Colab instead of burning local laptop CPU/RAM. Checks paid Colab
  eligibility in perks-ledger.md, uses Colab MCP directly when configured, or
  builds a secret-checked, crash-safe .ipynb with build_colab_notebook.py and
  uploads it to Google Drive via gdrive for one-click execution and result
  retrieval.
---

# Google Colab compute offloading

Goal: execute heavy GPU/ML/batch workloads on the user's Google Colab perk with
minimal user input, zero hardcoded secrets, and automatic GPU teardown so idle
runtimes never waste paid compute units.

Read [colab-patterns.md](references/colab-patterns.md) for tier rules, `colab-mcp`
setup notes, and Drive FUSE flush details. Use
[build_colab_notebook.py](scripts/build_colab_notebook.py) (`python3` on
macOS/Linux; `python` or `py -3` on Windows) instead of hand-writing `.ipynb`
JSON.

## 1. Check eligibility and account alignment first

Run:

```bash
python3 <this-skill-dir>/scripts/build_colab_notebook.py check-eligibility
```

(Pass `--ledger PATH` only when testing with a custom ledger path.)

- **`paid_colab_eligible: false` (`family_role: member`, `tier: free`, or `tier: plus` without a separate paid Colab plan)**:
  Do **not** promise paid Colab compute units, A100/H100 GPUs, or 24-hour
  background execution. State this in one line and only proceed with free-tier
  Colab (`--gpu T4`) if the user still wants to run on Colab.
- **`paid_colab_eligible: null` or `ledger_stale: true` or `confirmed_by_user: false`**:
  Follow `rules/AGENTS.md`: run `use-them-all-perks-onboarding` if the ledger is
  missing or `ledger_stale` is `true`, or ask the one confirmation question
  covering unverified core items (`subscription_account`, `tier`, `family_role`)
  before burning paid compute units.
- **`mode: "frugal_pro"`**:
  Run a fast local dry-run (for example 1 step / tiny sample on CPU if dependencies
  allow) before consuming GPU units, default to `--gpu T4` (or `L4`), and keep
  auto-disconnect enabled.
- **`mode: "full_ultra"`**:
  Select `--gpu L4`, `A100`, or `H100` (plus `--high-ram` when needed), stream
  checkpoints to `UTA_OUTPUT_DIR` on Google Drive, and keep auto-disconnect
  enabled.
- Note `subscription_account`: both `gdrive` uploads and the browser profile
  opening Colab must use this Google account.

## 2. Choose the highest-automation execution path available

### Path A: `colab-mcp` is already active

If Colab MCP tools are available in this session (or `detect_signals.py` shows
`mcp.colab_mcp_configured: true`), run and monitor the workload directly in the
remote Colab session via MCP. Still write checkpoints/artifacts to Drive if the
job is long-running, and release/unassign the runtime when finished. (Do not edit
`mcp_config.json` or Gemini CLI's `~/.gemini/settings.json` to install
`colab-mcp` unless the user explicitly asks; see
[colab-patterns.md](references/colab-patterns.md) for the verified `uvx` config.)

### Path B: Build `.ipynb` + upload via `gdrive` CLI (one-click user launch)

1. Write clean Python workload script(s) that read output paths from
   `os.environ["UTA_OUTPUT_DIR"]` and read any API keys from environment
   variables (populated via `--colab-secret NAME`, never hardcoded).
2. Package and validate the notebook:

   ```bash
   python3 <this-skill-dir>/scripts/build_colab_notebook.py build \
     --title "<Project — Job Name>" \
     --script "<path/to/job.py>" \
     --bundle-file "<optional_local_module.py>" \
     --gpu T4 \
     --pip "<pkg1>" --pip "<pkg2>" \
     --drive-output-dir "use-them-all-artifacts/<project>/<run-id>" \
     --colab-secret GEMINI_API_KEY \
     --output "<workspace>/.use-them-all/colab/<job>.ipynb"
   ```

   - Leave `--colab-secret` out when the job needs no secrets.
   - Pass `--keep-alive` **only** when the user explicitly asks to keep the
     Colab kernel open for interactive inspection afterward.
   - If `build` exits with code `2`, a secret pattern was detected — remove the
     hardcoded secret and use `--colab-secret` instead.
   - Optionally double-check with `build_colab_notebook.py validate "<job>.ipynb"`.

3. Upload to Google Drive as a native Colab notebook (only when the user wants
   to run/stage the job on Colab; follow the `gdrive` skill's auth and
   permission rules, checking `list_plugin_accounts` when available and
   targeting `subscription_account` with `AGY_ACCOUNT=<account>` when multiple
   accounts are connected; note that `Error 403 ... RATE_LIMIT_EXCEEDED` is a
   transient Drive API quota limit to retry briefly, not a sign-in failure):

   ```bash
   gdrive mutate upload "<job>.ipynb" --mime-type "application/vnd.google.colaboratory" --parent <FOLDER_ID>
   ```

   (To update an existing notebook without changing its link, use
   `gdrive mutate update <FILE_ID> "<job>.ipynb" --mime-type "application/vnd.google.colaboratory"`.)

4. Print the direct launch link from `build_colab_notebook.py colab-url <FILE_ID>`:
   `https://colab.research.google.com/drive/<FILE_ID>`
   Tell the user:
   - which Google account (`subscription_account`) to open it with;
   - any Colab Secret names they need to enable once in the left-sidebar
     **Secrets** panel;
   - to click **Run all** (and, on Ultra/Pro+ multi-hour runs, enable background
     execution in *Runtime -> Change runtime type* if desired).

5. After the run finishes, check `MyDrive/use-them-all-artifacts/<project>/<run-id>/`
   via `gdrive readonly search` / `gdrive readonly ls`, download
   `run-manifest.json`, `colab-run.log`, and output artifacts with
   `gdrive readonly download`, and verify `status == "succeeded"`.

### Path C: Degraded environment (no `colab-mcp` and no `gdrive` CLI)

- **Drive for desktop available**: write `<job>.ipynb` to the synced Drive
  folder for `subscription_account` and read `run-manifest.json` + outputs back
  once synced.
- **No Drive tools at all**: build `<job>.ipynb` with `--no-mount-drive` and
  give the user the local path plus `https://colab.research.google.com/#create=true`
  (*File -> Upload notebook*).
