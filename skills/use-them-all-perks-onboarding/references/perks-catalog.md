# Perks catalog (hints only; refresh from live pages)

> Google changes these plans often, and they differ by country. Treat every
> line below as a **hint to verify**, not a fact. Last reviewed: 2026-12-20,
> from search summaries, not from official pages. Before you write the ledger,
> open the live pages listed at the end and correct anything that differs.

Legend: **M** = plan manager only (family members do not get it). Several items
are marked M on the basis of weak sources, so check them.

## Perks the agent can actually use while working

| Perk | Plus | Pro | Ultra | How the agent uses it | Activation the user must do |
|---|---|---|---|---|---|
| Colab paid tier (GPUs, more compute units) (M?) | ? | yes? | yes? | Offload notebooks or GPU jobs via `use-them-all-colab-offload` (Colab MCP, or build a crash-safe `.ipynb` and upload to Drive as `application/vnd.google.colaboratory` via `gdrive`) | Sign in to Colab with the subscribed account. Approve OAuth for Colab MCP once if using MCP |
| Gemini API / Google Cloud credits through Google Developer Program (M?) | no? | about $10/mo? | more? | Route batch/scripted LLM, image, video, or audio jobs via `use-them-all-credits-and-media` (keeping AI Studio `GEMINI_API_KEY` credits separate from GCP/Vertex AI credits) | Claim the credits in the Developer Program, link billing in AI Studio (may need a card), then set or create the key |
| Flow & Flow Music (Veo video, image, and music tools, monthly/daily credits) | some | yes | most | Route via `use-them-all-credits-and-media`: draft scene/music briefs and open `https://flow.google.com/` or `https://flowmusic.app` in the subscribed browser profile (or drive the browser) | None beyond signing in |
| Drive storage pool | 200-400 GB? | 2-5 TB? | 20-30 TB? (depends on Ultra plan tier) | Store large outputs and datasets in Drive, not on local disk | None |
| Higher Antigravity / Gemini CLI / Jules quota | - | yes | yes | Mostly automatic. Long agent jobs are fine | Sign in with the subscribed account |
| Gemini app (higher limits, Deep Research, Skills / legacy Gems) | yes | yes | yes | Use `use-them-all-drive-bridge` to export a Gemini app Skill package (`.zip` / `SKILL.md`), import plans exported via *Export to Docs*, and publish single-writer build status handoffs through Drive | Use the same Google account in both apps so Drive files are visible to both |
| NotebookLM higher limits | ? | yes | yes | Suggest it for large-document research | None |

## Perks that matter to the user but not to coding work

YouTube Premium (Lite on Pro in some regions, full or family on Ultra?), Google
Home Premium, Google Health / Fitbit premium features, Gemini in Gmail and Docs,
Google Photos editing tools. List these in the ledger so the user knows they have
them. The agent rarely acts on them.

## Live sources to check

- Plan comparison: `https://one.google.com/about/plans` and `https://gemini.google/subscriptions/`
- The user's own plan, family role, and benefit list (needs the user's browser
  session): `https://one.google.com/` (Benefits) and `https://myaccount.google.com/family/details`
- Colab paid tiers: `https://colab.research.google.com/signup`
- Developer Program benefits: `https://developers.google.com/profile/` (Benefits)
- AI Studio billing and keys: `https://aistudio.google.com/apikey`
- Antigravity plans and quota: `https://antigravity.google/docs/plans.md`
