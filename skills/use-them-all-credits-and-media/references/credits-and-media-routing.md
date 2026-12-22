# API Credits & Media Generation Routing Reference

## 1. Two Separate Credit Pools (Never Mix Them Up)

Google AI subscribers commonly hold **one or both** of these credit pools, and credentials from one pool **never** draw from the other:

| Credit Pool | Where It Applies | Authentication | Eligibility Caveat |
|---|---|---|---|
| **Google Developer Program / AI Studio Gemini API credits** (e.g. monthly Pro/Ultra API credit allowance) | `generativelanguage.googleapis.com` (Google AI Studio billing-linked project) | `GEMINI_API_KEY` (or `GOOGLE_API_KEY` / `GOOGLE_GENAI_API_KEY`) via `genai.Client()` or `x-goog-api-key` header | Typically **plan manager or individual subscriber only** (`family_role: manager` or `none`), not family group members. |
| **GCP Free Trial / Google Cloud credits** | **Vertex AI** (`*-aiplatform.googleapis.com`), Cloud Run, GCS, etc. — **not valid** for AI Studio `GEMINI_API_KEY` calls | Application Default Credentials (`gcloud auth application-default login`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION`) with `genai.Client(vertexai=True, project=..., location=...)` | Scoped to the GCP billing account/project holding the credit grant. |

### Minimal-Input Key Setup States (`gemini_api.state` from `check-readiness`)

- **`ready`**: An API key env var (`GEMINI_API_KEY`, `GOOGLE_API_KEY`, or `GOOGLE_GENAI_API_KEY`) is already present locally. Discover live model IDs with `discover-models` and proceed immediately.
- **`credits_active_key_missing_locally`**: The ledger confirms Gemini API credits/billing are **already active** in AI Studio (or stored in an OS keychain), so **do not ask the user to link a billing card again**.
  - If stored in an OS secret store (macOS Keychain `security find-generic-password`, Windows Credential Manager, Linux `secret-tool`), load it into the process environment at runtime without printing the value.
  - Otherwise, if a browser automation tool (`cua-driver` / `chrome-devtools`) is available and the user wants you to fetch/create it, open `https://aistudio.google.com/apikey` in the Chrome profile matching `subscription_account` (`matching_chrome_profiles`); else give the user the one link `https://aistudio.google.com/apikey` to copy their key into `GEMINI_API_KEY` (or their OS keychain).
- **`needs_billing_or_claim`**: Ask the user for the **one** action only they can perform: claim their Developer Program benefit at `https://developers.google.com/profile/` and link billing at `https://aistudio.google.com/apikey` (never pay, bind cards, or accept terms on their behalf).
- **`ineligible_family_member`** / **`no_bundled_credits`**: Do not tell a family member or Free/Plus user to claim manager-only monthly Developer Program API credits; route instead to bundled Flow allowances, Vertex/GCP credits (if active), or Colab.

## 2. Five Media & Batch API Execution Targets

| Target | Best For | What It Spends | How to Execute |
|---|---|---|---|
| **`flow_browser`** (`https://flow.google.com/` & `https://flowmusic.app`) | Interactive AI video clips, multi-shot scenes, camera motion, B-roll, storyboards, and music tracks | Bundled monthly/daily **Flow** & **Flow Music** subscription credits (zero dollar API burn, zero laptop GPU/CPU burn) | Build a secret-checked brief with `credits_and_media.py render-media-brief`, target the Chrome profile matching `subscription_account`, and either drive Flow in the browser (stopping before any paid top-up) or give the user one clickable link + copy-paste shot prompts. |
| **`gemini_api`** (`generativelanguage.googleapis.com`) | Programmatic/scripted video (Veo), batch images (Imagen / Gemini image), TTS/audio, embeddings, and bulk structured LLM jobs | AI Studio / Developer Program **Gemini API credits** | Run `credits_and_media.py discover-models --capability <video\|image\|audio\|embedding\|text>` so you **never** hardcode stale model names; read the key from `os.environ["GEMINI_API_KEY"]`. |
| **`vertex_ai`** (`genai.Client(vertexai=True, ...)`) | Same programmatic workloads when spending **GCP Free Credits** or when AI Studio credits are unavailable/exhausted | **GCP / Google Cloud credits** | Verify `GOOGLE_CLOUD_PROJECT` and ADC (`gcloud auth application-default login`), then call Vertex AI via `google-genai` (`vertexai=True`). |
| **`colab_gpu`** (`use-them-all-colab-offload`) | Open-weights video/image/audio models (Diffusers, Flux, Wan, HunyuanVideo, CogVideoX, Faster-Whisper, Demucs) or heavy MoviePy/FFmpeg NVENC rendering | Colab GPU compute units (Pro/Ultra manager) or free-tier Colab T4 | Delegate to `use-them-all-colab-offload` (`build_colab_notebook.py`), passing `--colab-secret GEMINI_API_KEY` if combining Gemini API calls with GPU post-processing, and save artifacts to Google Drive. |
| **`antigravity_builtin`** (`generate_image` tool) | 1-3 quick static UI assets, icons, logos, or illustrations needed immediately inside the workspace | Included Antigravity plan quota | Call Antigravity's built-in `generate_image` tool directly with zero external setup (Antigravity only; in Gemini CLI fall back to `flow_browser`, `gemini_api`, or `vertex_ai`). |

## 3. Assumption-Free Programmatic Patterns (`google-genai` & Long-Running Video)

Never hardcode guessed model IDs from memory. Always run `discover-models` first and inspect each model's `id` and `methods`:

- **Text / multimodal / native image or audio output** (`"generateContent"` in `methods`):
  ```python
  import os
  from google import genai

  # AI Studio Gemini API credits (reads GEMINI_API_KEY from environment automatically):
  client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])

  # Or GCP / Vertex AI credits (uses ADC; do NOT pass an AI Studio API key):
  # client = genai.Client(
  #     vertexai=True,
  #     project=os.environ["GOOGLE_CLOUD_PROJECT"],
  #     location=os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1"),
  # )
  ```
- **Dedicated image generation** (`"predict"` in `methods`): use `client.models.generate_images(model="<discovered-id>", prompt=...)`.
- **Asynchronous video generation (Veo)** (`"predictLongRunning"` in `methods`): video generation returns a long-running operation that must be polled to completion before saving the video bytes to `<workspace>/.use-them-all/media/` (or uploading large `.mp4` outputs to Google Drive via `gdrive`):
  ```python
  import time
  from google import genai

  client = genai.Client()  # or genai.Client(vertexai=True, project=..., location=...)
  operation = client.models.generate_videos(model="<discovered-video-model-id>", prompt=prompt_text)
  while not operation.done:
      time.sleep(10)
      operation = client.operations.get(operation)
  ```

## 4. Secret & Disk Hygiene

- **Never** pass raw API keys on CLI arguments (`--api-key AIza...` exposes secrets in process tables and logs); `credits_and_media.py discover-models` accepts only `--api-key-env VAR_NAME`.
- **Never** write keys into source files, `.ipynb` cells, `perks-ledger.md`, or media briefs (`render-media-brief` exits with code `2` if a secret pattern is detected).
- Keep generated `.mp4` / `.wav` / batch `.png` outputs under `<workspace>/.use-them-all/media/` (ignored by git). When the user asks to upload large deliverables to their bundled Google Drive storage via `gdrive`, follow the `gdrive` skill's mutation permission rules, check `list_plugin_accounts` (prefixing `AGY_ACCOUNT=<account>` when multiple accounts are connected), and treat `Error 403 ... RATE_LIMIT_EXCEEDED` as a transient Drive API rate limit rather than a sign-in error.
