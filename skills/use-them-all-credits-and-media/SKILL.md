---
name: use-them-all-credits-and-media
description: >-
  Routes AI video, music, speech, batch image, and scripted/bulk Gemini API or
  Vertex AI workloads to the user's Google AI subscription perks (Flow, Flow
  Music, Veo, AI Studio Developer Program Gemini API credits, GCP/Vertex AI
  credits, or Colab GPUs) instead of running heavy generators locally. Checks
  perks-ledger.md, separates AI Studio GEMINI_API_KEY credits from GCP/Vertex
  credits, discovers live model IDs, and renders secret-checked media briefs.
---

# Google AI API credits & media generation

Goal: when the user asks to generate AI video, music, speech, or batch images —
or to run bulk/scripted LLM, multimodal, or embedding jobs — use the credits and
media tools they already pay for instead of burning local laptop CPU/RAM or
leaving monthly credits unused, with minimal user input and zero secret leaks.

Read [credits-and-media-routing.md](references/credits-and-media-routing.md) for
the exact boundary between AI Studio `GEMINI_API_KEY` credits and GCP/Vertex AI
credits, plus `google-genai` async video/image/audio patterns. Use
[credits_and_media.py](scripts/credits_and_media.py) (`python3` on macOS/Linux;
`python` or `py -3` on Windows) for deterministic readiness checks, routing,
live model discovery, and secret-checked brief generation.

## 1. Check credit pools, media perks, and route first

Run:

```bash
python3 <this-skill-dir>/scripts/credits_and_media.py recommend-route \
  --modality <video|image|music|speech|batch_llm|embeddings> \
  --execution <auto|interactive|scripted|open_weights> \
  --count <N>
```

(Or run `credits_and_media.py check-readiness --check-api-key` directly for full
local credential and Chrome profile details; pass `--ledger PATH` only when
testing with a custom ledger path.)

Follow `rules/AGENTS.md` on ledger state:

- If `ledger_exists` is `false` or `ledger_stale` is `true`, run
  `use-them-all-perks-onboarding` first.
- If `confirmed_by_user` is `false` and an unconfirmed item
  (`subscription_account`, `tier`, or `family_role`) decides whether paid API
  or Flow credits apply, ask that one confirmation question first.
- Respect `family_role: member`: monthly Developer Program / AI Studio Gemini
  API credits typically belong to the individual subscriber or family plan
  `manager`, not family members.

## 2. Wire up API or Vertex credentials with minimal user input

Never mix up the two Google credit pools:

1. **AI Studio / Google Developer Program Gemini API credits**
   (`generativelanguage.googleapis.com` via `GEMINI_API_KEY`):
   - `gemini_api_state == "ready"`: key env var is set locally — proceed directly
     to Step 3.
   - `gemini_api_state == "credits_active_key_missing_locally"`: billing/credits
     are **already active** in AI Studio (or noted in an OS keychain). Do **not**
     ask the user to bind a card again:
     - If the ledger notes an OS keychain / Credential Manager / Secret Service
       entry, load it into `GEMINI_API_KEY` at runtime without printing it.
     - Otherwise, if browser tools (`cua-driver` / `chrome-devtools`) are
       available and the user wants automated retrieval, open
       `https://aistudio.google.com/apikey` in the Chrome profile matching
       `subscription_account` (`matching_chrome_profiles` in `check-readiness`);
       else give the user `https://aistudio.google.com/apikey` in one line so
       they can export `GEMINI_API_KEY` (or save it in their OS secret store).
   - `gemini_api_state == "needs_billing_or_claim"`: ask only for the one step
     the user must do personally — claim Developer Program credits at
     `https://developers.google.com/profile/` and link billing at
     `https://aistudio.google.com/apikey` (never pay, add payment cards, or
     accept terms on the user's behalf).
2. **GCP Free Trial / Google Cloud credits** (Vertex AI only — **never** valid
   for AI Studio `GEMINI_API_KEY` calls):
   - When spending GCP credits, authenticate via Application Default Credentials
     (`gcloud auth application-default login` + `GOOGLE_CLOUD_PROJECT`) and call
     Vertex AI (`genai.Client(vertexai=True, project=..., location=...)`).

## 3. Execute on the recommended target

### A. `flow_browser` — Flow (`https://flow.google.com/`) & Flow Music (`https://flowmusic.app`)

Best for interactive AI video clips, multi-shot scenes, B-roll, camera control,
and music tracks using bundled Flow / Flow Music subscription credits:

1. Render a secret-checked production brief and copy-paste shot list:

   ```bash
   python3 <this-skill-dir>/scripts/credits_and_media.py render-media-brief \
     --workspace "<workspace>" \
     --title "<Project / Scene Title>" \
     --modality <video|image|music> \
     --aspect-ratio 16:9 \
     --duration 8s \
     --style "<visual or sonic direction>" \
     --prompt "<Shot 1 prompt>" \
     --prompt "<Shot 2 prompt>" \
     --audio-cue "<ambient / music cue>" \
     --json
   ```

   If `render-media-brief` exits with code `2`, remove any secret before retrying.
2. Check `matching_chrome_profiles` so the user (or browser automation) opens
   `https://flow.google.com/` (or `https://flowmusic.app` for music) in the
   browser profile signed into `subscription_account`.
3. If browser automation (`cua-driver` / `chrome-devtools`) is available and the
   user asked you to run the generation for them, drive Flow in that signed-in
   profile (stopping before any paid credit top-up or purchase); otherwise give
   the user the clickable URL, matching profile name, and ready-to-paste prompts.

### B. `gemini_api` — Scripted / batch Gemini API (`GEMINI_API_KEY`)

1. Discover live model IDs enabled on the user's key (never hardcode guessed
   model names, and never pass raw API keys on CLI arguments):

   ```bash
   python3 <this-skill-dir>/scripts/credits_and_media.py discover-models \
     --capability <video|image|audio|embedding|text>
   ```

2. Write clean scripts that read `os.environ["GEMINI_API_KEY"]` (or the detected
   `recommended_env_var` from `check-readiness`), use the discovered model `id`
   and method (`generateContent`, `predict`, `predictLongRunning`, or
   `embedContent`), and save media artifacts under `<workspace>/.use-them-all/media/`.
   When the user asks to store large final deliverables in Google Drive, upload
   via `gdrive` following its permission rules (check `list_plugin_accounts` when
   available and prefix `AGY_ACCOUNT=<account>` when multiple accounts are
   connected; note that `Error 403 ... RATE_LIMIT_EXCEEDED` is a transient Drive
   API quota limit to retry briefly, not a sign-in failure).

### C. `vertex_ai` — Scripted / batch Vertex AI (`GCP Free / Cloud credits`)

Configure `genai.Client(vertexai=True, project=..., location=...)` (or Vertex
REST endpoints with ADC) so usage draws from the user's GCP credit grant rather
than AI Studio billing.

### D. `colab_gpu` — Open-weights video/image/audio models & GPU FFmpeg rendering

When the user wants open-weights diffusion/video/audio models (Flux, Diffusers,
Wan, HunyuanVideo, CogVideoX, Faster-Whisper, Demucs) or heavy GPU video
encoding, **do not run them on local laptop CPU/RAM** — delegate directly to
`use-them-all-colab-offload` (passing `--colab-secret GEMINI_API_KEY` when hybrid
API + GPU execution is needed).

### E. `antigravity_builtin` — Quick static images inside the workspace

For 1-3 static UI mockups, logos, or illustrations needed immediately during
coding, call Antigravity's built-in `generate_image` tool directly (Antigravity
only; when running in Gemini CLI without `generate_image`, use the first
available fallback such as `flow_browser`, `gemini_api`, or `vertex_ai`).
