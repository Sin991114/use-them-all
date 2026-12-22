"""Tests for standalone gemini-app-skill/ artifacts and verified Gmail fallback docs.

Run: python3 -m unittest discover -s tests -v
"""

import importlib.util
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, ".."))
DRIVE_BRIDGE_SCRIPT = os.path.join(
    REPO_ROOT, "skills", "use-them-all-drive-bridge", "scripts", "drive_bridge.py"
)
DETECT_SIGNALS_SCRIPT = os.path.join(
    REPO_ROOT, "skills", "use-them-all-perks-onboarding", "scripts", "detect_signals.py"
)
spec = importlib.util.spec_from_file_location("drive_bridge_for_skill_tests", DRIVE_BRIDGE_SCRIPT)
db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db)
ds_spec = importlib.util.spec_from_file_location("detect_signals_for_skill_tests", DETECT_SIGNALS_SCRIPT)
ds = importlib.util.module_from_spec(ds_spec)
ds_spec.loader.exec_module(ds)


class GeminiAppSkillTests(unittest.TestCase):
    def _read_clean_utf8_lf(self, path):
        self.assertTrue(os.path.isfile(path), f"Missing expected file: {path}")
        with open(path, "rb") as f:
            raw = f.read()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"{path} should not have UTF-8 BOM")
        self.assertNotIn(b"\r", raw, f"{path} should use LF line endings")
        self.assertTrue(raw.endswith(b"\n"), f"{path} should end with a trailing newline")
        text = raw.decode("utf-8")
        self.assertEqual(db.scan_for_secrets(text), [], f"Secret pattern found in {path}")
        return raw, text

    def test_standalone_gemini_app_skill_md_meets_spec_and_protocol(self):
        skill_path = os.path.join(REPO_ROOT, "gemini-app-skill", "SKILL.md")
        raw, text = self._read_clean_utf8_lf(skill_path)

        # Gemini App Skills size & frontmatter spec
        self.assertLess(len(raw), db.MAX_SKILL_MD_BYTES)
        self.assertTrue(text.startswith("---\n"), "gemini-app-skill/SKILL.md must start with YAML frontmatter")
        fm, body_start = db._parse_frontmatter(text.splitlines())
        self.assertGreater(body_start, 0, "gemini-app-skill/SKILL.md frontmatter must close with ---")
        self.assertEqual(db.validate_skill_name(fm.get("name")), "use-them-all")
        desc = fm.get("description", "")
        self.assertTrue(desc.strip(), "description must not be empty")
        self.assertLessEqual(len(desc), db.MAX_SKILL_DESCRIPTION_LEN)
        body = "\n".join(text.splitlines()[body_start:]).lstrip("\n")
        self.assertLessEqual(len(body), db.MAX_SKILL_BODY_CHARS)

        # Standalone SKILL.md must have no local relative file links (breaks standalone upload)
        link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
        for target in link_re.findall(body):
            self.assertTrue(
                "://" in target or target.startswith("#"),
                f"Standalone gemini-app-skill/SKILL.md must not depend on relative file link {target!r}",
            )

        # No placeholder user emails
        for placeholder in ("someone@gmail.com", "you@gmail.com", "user@example.com", "me@example.com"):
            self.assertNotIn(placeholder, text)

        # Reverse-check workflow (@Google Drive & @Gmail) + blind spots + fallback + single-line confirm
        for token in (
            "@Google Drive",
            "@Gmail",
            "payments-noreply@google.com",
            "googleplay-noreply@google.com",
            "googleone-noreply@google.com",
            "family-noreply@google.com",
            "Gemini Advanced",
            "no-reply@youtube.com",
            "Apple App Store",
            "deleted emails",
            "cancellation",
            "read-only",
        ):
            self.assertIn(token, body, f"Missing expected reverse-check guidance {token!r}")

        # Locked [UTA] bridge protocol, eligibility boundaries, and separate credit pools
        for token in (
            "# [UTA] <Active Project Name> — Plan",
            "Export to Docs",
            "## Goal & Constraints",
            "## Checklist",
            "## Verification Criteria",
            "## Open Risks",
            "[UTA] <Active Project Name> - Status.md",
            "GEMINI_API_KEY",
            "generativelanguage.googleapis.com",
            "vertexai=True",
            "Family Group Member",
        ):
            self.assertIn(token, body, f"Missing locked protocol/rule {token!r}")

    def test_create_with_gemini_guide_locks_protocol_and_reverse_check(self):
        guide_dir = os.path.join(REPO_ROOT, "gemini-app-skill")
        guide_path = os.path.join(guide_dir, "CREATE_WITH_GEMINI.md")
        _, text = self._read_clean_utf8_lf(guide_path)

        # Every relative file link in CREATE_WITH_GEMINI.md resolves to an existing non-empty file
        link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
        rel_targets = []
        for target in link_re.findall(text):
            if "://" in target or target.startswith("#"):
                continue
            rel = target.split("#", 1)[0]
            rel_targets.append(rel)
            full = os.path.normpath(os.path.join(guide_dir, rel))
            self.assertTrue(os.path.isfile(full), f"Broken relative link {target!r} in CREATE_WITH_GEMINI.md")
            self.assertGreater(os.path.getsize(full), 0)
        self.assertIn("SKILL.md", rel_targets)

        for token in (
            "Customize -> Skills",
            "Create with Gemini",
            "@Google Drive",
            "@Gmail",
            "payments-noreply@google.com",
            "family-noreply@google.com",
            "Gemini Advanced",
            "no-reply@youtube.com",
            "Apple App Store",
            "reverse-check `@Google Drive` and `@Gmail` in regular chats",
            "# [UTA] <Active Project Name> — Plan",
            "[UTA] <Active Project Name> - Status.md",
            "## Goal & Constraints",
            "## Checklist",
            "## Verification Criteria",
            "## Open Risks",
            "GEMINI_API_KEY",
            "vertexai=True",
            "Pre-Save Sanity Check",
        ):
            self.assertIn(token, text, f"Missing expected content {token!r} in CREATE_WITH_GEMINI.md")

    def test_readme_and_onboarding_align_with_gemini_app_skill_and_verified_gmail_cli(self):
        readme_path = os.path.join(REPO_ROOT, "README.md")
        _, readme = self._read_clean_utf8_lf(readme_path)
        for rel in ("gemini-app-skill/SKILL.md", "gemini-app-skill/CREATE_WITH_GEMINI.md"):
            self.assertIn(rel, readme, f"README.md must link to {rel}")
            self.assertTrue(os.path.isfile(os.path.join(REPO_ROOT, rel)))
        self.assertIn("Create with Gemini", readme)
        self.assertIn("Apple App Store", readme)

        onboarding_path = os.path.join(REPO_ROOT, "skills", "use-them-all-perks-onboarding", "SKILL.md")
        _, onboarding = self._read_clean_utf8_lf(onboarding_path)
        for token in (
            "gmail --version",
            "gmail readonly search",
            "gmail readonly read",
            "--max 5",
            "list_plugin_accounts",
            "AGY_ACCOUNT",
            "--check-gmail",
            "--gmail-account",
            "rate_limited",
            "auth_required",
            "scope_error",
            "tier_source: gmail_inferred",
            "Apple App Store",
        ):
            self.assertIn(token, onboarding, f"Onboarding SKILL.md missing verified Gmail fallback detail {token!r}")

        # Ensure onboarding SKILL.md documented gmail queries stay verbatim in sync with detect_signals.py,
        # cover YouTube Premium (@youtube.com) and legacy Gemini Advanced, and have zero Windows cmd hazards.
        cmd_hazards = set('"%&|<>^!')
        qmap = dict(ds.GMAIL_FALLBACK_QUERIES)
        self.assertIn("youtube.com", qmap["perks_activation"])
        self.assertIn("Gemini Advanced", qmap["plan_billing"])
        for qname, query in ds.GMAIL_FALLBACK_QUERIES:
            self.assertFalse(query.startswith("-"), f"{qname} starts with hyphen")
            self.assertFalse(any(ch in cmd_hazards for ch in query), f"Windows cmd hazard in {qname}: {query!r}")
            self.assertIn(
                f'gmail readonly search "{query}" --max 5',
                onboarding,
                f"Onboarding SKILL.md out of sync with detect_signals.GMAIL_FALLBACK_QUERIES[{qname!r}]",
            )

        # Ensure no fenced bash example in onboarding SKILL.md invokes banned flags or gmail auth login/status
        for block in re.findall(r"```bash\n(.*?)```", onboarding, re.S):
            for banned in ("--max_results", "--limit", " -n ", " -l ", "gmail auth login", "gmail auth status"):
                self.assertNotIn(banned, block, f"Banned gmail CLI usage {banned!r} in bash block:\n{block}")
            if "gmail " in block:
                self.assertNotIn("mutate", block, f"Onboarding fallback must stay read-only:\n{block}")
                self.assertNotIn("| grep", block)
                self.assertNotIn("| awk", block)


if __name__ == "__main__":
    unittest.main()
