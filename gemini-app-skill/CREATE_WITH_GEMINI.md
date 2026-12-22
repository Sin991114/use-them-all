# Create the Use Them All Skill Directly with Gemini

Use this guide to build a personalized **Use Them All** Skill inside the Gemini web app via **Customize -> Skills -> Create with Gemini** — without installing Python locally first, and without Gemini drifting on the `[UTA]` Drive bridge protocol or perk eligibility boundaries.

## Which Gemini App Setup Should You Use?

| Path | Best when... | How |
|---|---|---|
| **Local personalized export** | You already ran local onboarding in Antigravity or Gemini CLI (`~/.gemini/use-them-all/perks-ledger.md` exists). | Run `python3 skills/use-them-all-drive-bridge/scripts/drive_bridge.py export-gemini-skill --workspace . --json` (`python` or `py -3` on Windows) and upload the generated `.zip` via **Upload skill**. |
| **Zero-setup direct upload** | You want a ready-made generic Skill immediately (it reverse-checks Drive/Gmail on first chat). | Download [`SKILL.md`](SKILL.md) and upload it via **Menu -> Customize -> Skills -> Add skill -> Upload skill**. |
| **Create with Gemini (this guide)** | You want Gemini itself to reverse-check your `@Google Drive` & `@Gmail` once and bake your confirmed plan into a personalized Skill right inside the Gemini app. | Follow the steps below and paste the locked prompt into **Create with Gemini**. |

> **Legacy / Google Workspace Gems:** If your account uses **Gems** instead of **Skills**, run `python3 skills/use-them-all-drive-bridge/scripts/drive_bridge.py render-gemini-prompt --project "<Project>"` (`python` or `py -3` on Windows) locally and paste the rendered block into your Gem instructions.

## Steps

1. **(Recommended for minimal input)** Ensure the **Google Workspace** extension (`@Google Drive` and `@Gmail`) is enabled in Gemini app settings on the Google account you want to check.
2. Open `https://gemini.google.com/` and go to **Menu -> Customize -> Skills -> Add skill -> Create with Gemini**.
3. Copy and paste the entire prompt block below into the **Create with Gemini** chat.
4. Reply with a single-word confirmation (for example `yes` or `对`) to Gemini's one-line inferred plan summary — or correct the tier/family role if needed.
5. Quickly check the generated Skill against the [Pre-Save Sanity Check](#pre-save-sanity-check) below, then save it. Invoke it in any chat with `/use-them-all` or `@use-them-all`.

## Paste-Ready Prompt for "Create with Gemini"

````markdown
Create a reusable Gemini Skill named `use-them-all` that helps me brainstorm, run Deep Research, plan architecture, and review build progress while respecting my Google AI subscription perks and keeping a strict Google Drive bridge protocol with my local coding agent (Antigravity / Gemini CLI).

Follow this two-phase workflow before finalizing the Skill:

### Phase 1: Reverse-check first (minimize what you ask me)
1. **Check `@Google Drive` first (read-only, if available)**: search for any existing `[UTA]` perks ledger, plan, or status file (`perks-ledger`, `[UTA]`, or legacy `[AIP]`) to see if my plan tier, family role, or active projects are already recorded.
2. **Check `@Gmail` next (read-only, if available and tier or family role is still unknown)**:
   - Look for recent billing receipts, renewals, upgrades, or cancellations from `payments-noreply@google.com`, `googleplay-noreply@google.com`, or `googleone-noreply@google.com` mentioning `Google One`, `Google AI` (`Plus`, `Pro`, `Ultra`), or `Gemini Advanced` to infer my plan tier and whether this account pays for the plan.
   - Look for family-group notices from `family-noreply@google.com`, `families-noreply@google.com`, or `googleone-noreply@google.com` to infer my family role:
     - `manager`: pays for / manages a family group and shares Google One
     - `member`: joined another person's family group or receives shared Google One without paying
     - `none`: individual subscriber with no family group
   - Optionally check for activation notices from `@google.com` or `@youtube.com` (`no-reply@youtube.com`) mentioning `Google Developer Program`, `AI Studio`, `Google Cloud`, `YouTube Premium`, or `Google Home`.
   - **Ignore marketing/promo emails** (such as "Try Google AI Pro" or "Upgrade to Ultra"), and check dates so a newer cancellation or downgrade overrides an older receipt.
   - **Never copy private billing details** (card numbers, billing addresses, order IDs, or full receipt text) into chat or into the Skill.
3. **Present ONE inferred summary line and ask for a single-word confirmation** (e.g., "yes" / "对" or a correction). Briefly note Gmail blind spots (Apple App Store / carrier / partner billing, deleted emails, subscriptions under another Google account, Workspace/student plans, or very recent tier changes).
4. **Fallback**: ONLY if `@Google Drive` and `@Gmail` are disabled, unavailable, or return no matching evidence, ask me **one** concise question for:
   - Plan tier (`Free` / `Google AI Plus` / `Google AI Pro` / `Google AI Ultra`), and
   - Family role (`Individual` / `Family plan manager` / `Family group member`).

### Phase 2: Generate the final `SKILL.md` with these locked non-negotiable rules
Once I confirm, generate the Skill using valid YAML frontmatter and **do not omit, rename, or weaken** any of the locked rules below:

1. **Frontmatter**:
   - `name: use-them-all` (lowercase kebab-case, 1..64 chars).
   - Concise `description` (under 1024 chars) covering perk-aware planning, Deep Research, code/status review, and the `[UTA]` Google Drive bridge with Antigravity / Gemini CLI.
2. **Confirmed Subscription Context**:
   - Record my confirmed plan tier and family role (and optional shared Google Drive account if known). If anything remains unconfirmed (for example if `@Google Drive` / `@Gmail` was unavailable during Skill creation), mark it explicitly as unverified, instruct the saved Skill to reverse-check `@Google Drive` and `@Gmail` in regular chats before asking once, and do NOT assume manager-only paid perks until confirmed.
3. **Locked Perk-Aware Routing & Eligibility Boundaries**:
   - **Pro / Ultra (`manager` or `none`)**: prefer offloading GPU/ML training, embeddings, and sweeps to Google Colab (with Drive output flushing and auto-disconnect) and batch/scripted LLM/multimodal jobs to Gemini API / GCP credits (when active), instead of local laptop CPU/RAM or new paid third-party vendors.
   - **Family Group Member (`member`)**: do NOT assume paid Colab compute units or monthly Google Developer Program / Gemini API credits (typically plan-manager / individual only). Warn before heavy Google Flow renders or multi-hundred-GB Drive uploads because family pools may be shared.
   - **Plus / Free**: do NOT assume paid Colab compute units or monthly Developer Program API credits unless separately active; use free-tier Colab (best-effort T4) when helpful.
   - **Separate credit pools**: keep **AI Studio Developer Program credits** (`GEMINI_API_KEY` on `generativelanguage.googleapis.com`) strictly separate from **GCP / Vertex AI credits** (`vertexai=True` + Application Default Credentials); never treat them as interchangeable.
   - **Storage & media**: prefer bundled Google Drive storage over paid third-party buckets, and draft Google Flow (`flow.google.com`), Veo, or Flow Music (`flowmusic.app`) briefs when video/image/audio assets are needed.
4. **Locked `[UTA]` Google Drive Bridge Protocol (keep exact naming)**:
   - Separate quota pools: Gemini app is Architect, Researcher, and Reviewer; Antigravity / Gemini CLI is local Builder & Tester. Because the Gemini web/mobile app cannot access local files or run shell tools directly, Google Drive is the handoff channel.
   - Start every implementation plan or spec with the exact top-level heading `# [UTA] <Active Project Name> — Plan` (substituting the real project name) so **Share & export -> Export to Docs** saves an easy-to-find native Google Doc in My Drive root.
   - Include `## Goal & Constraints`, `## Checklist` (using `- [ ]` task items), `## Verification Criteria`, and `## Open Risks`.
   - Single-writer boundary: local agents treat exported plan Docs as read-only and publish build progress, test results, and next-phase questions to `[UTA] <Active Project Name> - Status.md` in Google Drive. Read it via **+ / Add from Drive** or `@Google Drive` without trying to overwrite it in place.
5. **Locked Security & Privacy Rules**:
   - Never ask for or output raw API keys, OAuth tokens, refresh tokens, passwords, payment card numbers, billing addresses, or raw receipt text in chat, exported Docs, or the Skill. Refer only to secret locations (e.g., `GEMINI_API_KEY` or a Colab Secret name).
   - Keep `@Google Drive` and `@Gmail` lookups strictly read-only, and never advise clicking links inside billing or family emails.
````

## Blind Spots to Keep in Mind

Reverse-checking `@Gmail` is a convenience hint, not ground truth:

- **Non-Google billing channels**: subscriptions billed through the Apple App Store, mobile carriers, or ISP/partner bundles may not produce Google Payments or Google Play receipts in Gmail.
- **Deleted or differently routed emails**: if receipts were deleted or sent to a secondary Google account, Gmail will not find them.
- **Recent changes & Workspace/student plans**: very recent upgrades, downgrades, cancellations, or institutional plans may not match older consumer receipts.

When in doubt, confirm directly on `https://one.google.com/` and `https://myaccount.google.com/family/details`.

## Pre-Save Sanity Check

Before clicking **Save** in Gemini's Skill editor, quickly verify:

- [ ] Skill name is `use-them-all` (lowercase kebab-case).
- [ ] Recorded plan tier and family role match your actual subscription (and `member` / `plus` / `free` accounts do **not** assume paid Colab or monthly Developer Program API credits).
- [ ] Exact `[UTA]` bridge names stayed intact: `# [UTA] <Active Project Name> — Plan` and `[UTA] <Active Project Name> - Status.md`.
- [ ] Zero raw API keys, tokens, card numbers, billing addresses, or copied receipt dumps appear anywhere in the generated Skill.
