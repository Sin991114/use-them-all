---
schema: use-them-all/ledger/v1
checked: YYYY-MM-DD
next_check: YYYY-MM-DD        # checked + 30 days
subscription_account: someone@gmail.com  # or unknown until confirmed
tier: ultra                   # free | plus | pro | ultra | unknown
tier_source: one.google.com   # one.google.com | gmail_inferred | user_confirmed | unverified
family_role: unknown          # manager | member | none | unknown
confirmed_by_user: false
---

# Google AI perks ledger

<!-- Keep this file short. Agents read it before heavy jobs. No secrets here. -->

## Accounts on this machine
- Subscription account: someone@gmail.com (verified via one.google.com, or unconfirmed)
- Drive for desktop: ...
- Chrome profiles: ...
- gcloud: ...
- Gemini app (optional; used by `use-them-all-drive-bridge`): unknown (carry forward if already known; only ask if relevant)

## Use these instead of local or paid resources
| Perk | Status | Use it for | How |
|---|---|---|---|
| Colab paid tier | active / not set up / unknown | GPU, ML, long jobs | `use-them-all-colab-offload` (Colab MCP or Drive `.ipynb` upload) |
| Gemini API credits | active / needs user: link billing / unknown | batch or scripted LLM, image, video, or audio calls | `use-them-all-credits-and-media`; key lives in: ... (never paste it here) |
| Flow | available | video, image, and music generation | `use-them-all-credits-and-media` (browser: https://flow.google.com/ & https://flowmusic.app) |
| Drive storage (N TB) | active / not set up / unknown | large outputs, datasets | gdrive plugin / Drive for desktop |

## Other benefits (FYI)
- YouTube Premium ..., Google Home Premium ..., ...

## Waiting on the user (one action each)
- [ ] ... (link)

## Notes
- Sources checked: ...
