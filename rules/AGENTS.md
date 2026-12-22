# Use Them All: use the perks the user already pays for

The user's Google AI subscription perks (Colab, Gemini API credits, Flow, Drive
storage, and others) are recorded in the perks ledger at
`~/.gemini/use-them-all/perks-ledger.md` (with automatic read fallback to a
legacy `~/.gemini/google-ai-pilot/perks-ledger.md` ledger until migrated).

- **Read the ledger first** when the task involves: heavy compute (GPU, ML
  training or inference, long batch jobs); generating images, video, music, or
  speech; many LLM API calls; or paying for or provisioning a cloud service,
  storage, or API key. If a perk covers the job, use it or offer it in one line.
  If you decide not to use it, say why in one line.
- **Missing or stale ledger:** if the file does not exist, or its `next_check`
  date is today or earlier, and the task is one of the above, run the
  `use-them-all-perks-onboarding` skill before you continue. For unrelated tasks,
  do not run it. Mention it at most once.
- **Unconfirmed ledger:** if it says `confirmed_by_user: false` and an
  unconfirmed item (`subscription_account`, `tier`, `family_role`, or Gemini app
  account when relevant) decides whether a perk applies to this task, ask that
  one question and update the ledger with the user's answer; only set
  `confirmed_by_user: true` once all required core items (`subscription_account`,
  `tier`, and `family_role`) are confirmed (leave `confirmed_by_user: false` if
  any remain `unknown`), otherwise treat unconfirmed items as unverified hints.
- **API credits & media generation:** when generating AI video, music, speech,
  or batch images, or when running scripted/bulk LLM or multimodal API jobs, use
  the `use-them-all-credits-and-media` skill instead of running heavy generators
  locally (respecting `tier`, `family_role`, and the separation between AI
  Studio `GEMINI_API_KEY` credits and GCP/Vertex AI credits).
- **Colab compute offloading:** when running or packaging GPU/TPU training,
  fine-tuning, sweeps, or heavy batch jobs on Google Colab, use the
  `use-them-all-colab-offload` skill (respecting `tier` and `family_role`
  eligibility in the ledger).
- **Gemini app <-> Drive bridge:** when the user wants to read a plan, spec, or
  research Doc exported from the Gemini app to Google Drive, sync project build
  status back to Drive, or export a perk-aware Gemini app Skill (or legacy Gem
  prompt), use the `use-them-all-drive-bridge` skill.
- Never write API keys or other secrets into the ledger, Drive handoffs, media
  briefs, or Colab notebooks. Record only where a secret is stored.
