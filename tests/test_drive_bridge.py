"""Tests for skills/use-them-all-drive-bridge/scripts/drive_bridge.py.

All tests use isolated temporary directories and never touch ~/.gemini.
"""

import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, ".."))
SCRIPT = os.path.join(
    REPO_ROOT, "skills", "use-them-all-drive-bridge", "scripts", "drive_bridge.py"
)
spec = importlib.util.spec_from_file_location("drive_bridge", SCRIPT)
db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(db)


class ParseRefTests(unittest.TestCase):
    def test_google_urls_and_bare_ids(self):
        doc_id = "1lttmHl3CGsG1Gf20OSKFf8my1hTGOGu1"
        cases = [
            (
                f"https://docs.google.com/document/d/{doc_id}/edit?usp=sharing#heading=h.abc",
                doc_id,
                "document",
                "export_md",
            ),
            (
                f"https://docs.google.com/document/u/2/d/{doc_id}/view",
                doc_id,
                "document",
                "export_md",
            ),
            (
                f"https://docs.google.com/spreadsheets/d/{doc_id}/edit",
                doc_id,
                "spreadsheet",
                "export",
            ),
            (
                f"https://docs.google.com/presentation/d/{doc_id}/edit",
                doc_id,
                "presentation",
                "export",
            ),
            (
                f"https://drive.google.com/file/d/{doc_id}/view?usp=drive_link",
                doc_id,
                "file",
                "download",
            ),
            (
                f"https://drive.google.com/drive/u/1/file/d/{doc_id}/view",
                doc_id,
                "file",
                "download",
            ),
            (
                f"https://drive.google.com/drive/folders/{doc_id}?usp=sharing",
                doc_id,
                "folder",
                "ls",
            ),
            (
                f"https://drive.google.com/drive/u/0/folders/{doc_id}",
                doc_id,
                "folder",
                "ls",
            ),
            (
                f"https://drive.google.com/open?id={doc_id}",
                doc_id,
                "file",
                "download",
            ),
            (
                f"https://colab.research.google.com/drive/{doc_id}#scrollTo=xyz",
                doc_id,
                "colab",
                "download",
            ),
            (
                doc_id,
                doc_id,
                "unknown",
                "info_then_export_or_download",
            ),
        ]
        for raw, expected_id, expected_kind, expected_action in cases:
            res = db.parse_drive_ref(raw)
            self.assertTrue(res["ok"], f"Failed on {raw!r}: {res}")
            self.assertEqual(res["id"], expected_id)
            self.assertEqual(res["kind"], expected_kind)
            self.assertEqual(res["recommended_gdrive_action"], expected_action)

    def test_rejects_non_google_hosts_flag_injection_and_malformed_inputs(self):
        bad_inputs = [
            "",
            "   ",
            "short",
            "-flag-injection-12345",
            "--quota_project_id=evil12345",
            "https://evil.example.com/document/d/1lttmHl3CGsG1Gf20OSKFf8my1hTGOGu1/edit",
            "https://github.com/org/repo/blob/d/1lttmHl3CGsG1Gf20OSKFf8my1hTGOGu1",
            "file:///etc/passwd",
            "javascript:alert(1)",
            "https://docs.google.com/document/d/bad$id/edit",
            "https://drive.google.com/drive/my-drive",
            "1234567890/../../etc/passwd",
        ]
        for bad in bad_inputs:
            res = db.parse_drive_ref(bad)
            self.assertFalse(res["ok"], f"Should have rejected {bad!r}: {res}")

    def test_gdoc_pointer_files_bom_url_empty_stub_and_evil_url(self):
        doc_id = "1AbCdEfGhIjKlMnOpQrStUvWxYz012345"
        with tempfile.TemporaryDirectory() as d:
            # 1) BOM-prefixed .gdoc with doc_id
            p_bom = os.path.join(d, "Plan.gdoc")
            with open(p_bom, "wb") as f:
                f.write(b"\xef\xbb\xbf" + json.dumps({"doc_id": doc_id, "email": "u@gmail.com"}).encode("utf-8"))
            r1 = db.parse_drive_ref(p_bom)
            self.assertTrue(r1["ok"])
            self.assertEqual(r1["id"], doc_id)
            self.assertEqual(r1["kind"], "document")
            self.assertEqual(r1["source"], "pointer_file")

            # 2) .gdoc containing only Google Docs URL
            p_url = os.path.join(d, "UrlOnly.gdoc")
            with open(p_url, "w", encoding="utf-8") as f:
                json.dump({"url": f"https://docs.google.com/document/d/{doc_id}/edit"}, f)
            r2 = db.parse_drive_ref(p_url)
            self.assertTrue(r2["ok"])
            self.assertEqual(r2["id"], doc_id)
            self.assertEqual(r2["source"], "pointer_file")

            # 3) .gdoc with non-Google URL is rejected
            p_evil = os.path.join(d, "Evil.gdoc")
            with open(p_evil, "w", encoding="utf-8") as f:
                json.dump({"url": f"https://evil.example.com/document/d/{doc_id}/edit"}, f)
            self.assertFalse(db.parse_drive_ref(p_evil)["ok"])

            # 4) 0-byte macOS FileProvider cloud stub
            p_empty = os.path.join(d, "Stub.gdoc")
            with open(p_empty, "wb"):
                pass
            r_empty = db.parse_drive_ref(p_empty)
            self.assertFalse(r_empty["ok"])
            self.assertIn("empty", r_empty["error"].lower())

            # 5) Corrupt non-JSON .gsheet
            p_bad = os.path.join(d, "Broken.gsheet")
            with open(p_bad, "w", encoding="utf-8") as f:
                f.write("{not-json")
            self.assertFalse(db.parse_drive_ref(p_bad)["ok"])

            # 6) Missing .gdoc
            self.assertFalse(db.parse_drive_ref(os.path.join(d, "Missing.gdoc"))["ok"])

            # 7) Colab #fileId=<ID>, drive.usercontent.google.com, and local .md plan via CLI
            self.assertEqual(
                db.parse_drive_ref(f"https://colab.research.google.com/notebook#fileId={doc_id}")["id"],
                doc_id,
            )
            self.assertEqual(
                db.parse_drive_ref(f"https://drive.usercontent.google.com/download?id={doc_id}&export=download")["id"],
                doc_id,
            )
            local_md = os.path.join(d, "plan.md")
            with open(local_md, "w", encoding="utf-8") as f:
                f.write("# Local Plan\n")
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(db.main(["parse-ref", local_md]), 0)
            parsed_local = json.loads(buf.getvalue())
            self.assertEqual(parsed_local["kind"], "local_file")
            self.assertEqual(parsed_local["recommended_gdrive_action"], "inspect_local")


class SlugAndPathSafetyTests(unittest.TestCase):
    def test_slug_collision_resistance_and_windows_reserved_names(self):
        self.assertEqual(db.slugify_project("My Cool App!"), "my-cool-app")
        s_cn1 = db.slugify_project("星光播客")
        s_cn2 = db.slugify_project("谷歌订阅助手")
        self.assertNotEqual(s_cn1, s_cn2)
        self.assertRegex(s_cn1, r"^[a-z0-9][a-z0-9-]*$")
        self.assertRegex(s_cn2, r"^[a-z0-9][a-z0-9-]*$")

        for reserved in ("CON", "aux", "NUL", "com1", "LPT9"):
            slug = db.slugify_project(reserved)
            self.assertNotIn(slug.lower(), db.WINDOWS_RESERVED_NAMES)

        with self.assertRaises(ValueError):
            db.slugify_project("   ")

        with tempfile.TemporaryDirectory() as ws:
            state_dir = db.resolve_state_dir(workspace=ws, project="../../etc/passwd")
            self.assertEqual(os.path.commonpath([ws, state_dir]), os.path.abspath(ws))


class LedgerAndPromptTests(unittest.TestCase):
    def test_missing_and_template_ledgers_produce_safe_prompts(self):
        with tempfile.TemporaryDirectory() as d:
            missing = os.path.join(d, "no-such-ledger.md")
            prompt = db.render_gemini_prompt(ledger_path=missing, project="Demo App")
            self.assertIn("Unverified Google AI Plan", prompt)
            self.assertIn("# [UTA] Demo App — Plan", prompt)
            self.assertNotIn("someone@gmail.com", prompt)

            template_path = os.path.join(
                REPO_ROOT,
                "skills",
                "use-them-all-perks-onboarding",
                "references",
                "ledger-template.md",
            )
            tpl_ledger = db.parse_ledger(template_path)
            self.assertIsNone(tpl_ledger["subscription_account"])
            tpl_prompt = db.render_gemini_prompt(ledger_path=template_path, project="Alpha")
            self.assertNotIn("someone@gmail.com", tpl_prompt)

    def test_ultra_manager_and_pro_member_ledgers_and_secret_column_omission(self):
        with tempfile.TemporaryDirectory() as d:
            p_ultra = os.path.join(d, "ultra.md")
            with open(p_ultra, "wb") as f:
                f.write(
                    b"\xef\xbb\xbf\r\n---\r\n"
                    b"subscription_account: owner@gmail.com\r\n"
                    b'tier: "ultra" # comment\r\n'
                    b"family_role: manager\r\n"
                    b"confirmed_by_user: true\r\n"
                    b"---\r\n\r\n"
                    b"## Accounts on this machine\r\n"
                    b"- Gemini app (optional): bridge_acct@gmail.com\r\n\r\n"
                    b"## Use these instead of local or paid resources\r\n"
                    b"| Perk | Status | Use it for | How |\r\n"
                    b"|---|---|---|---|\r\n"
                    b"| Colab paid tier | active (1000 CU) | GPU, ML | internal-profile-secret-note |\r\n"
                    b"| Gemini API credits | active | batch LLM | key lives in: macOS Keychain item XYZ |\r\n"
                )
            parsed = db.parse_ledger(p_ultra)
            self.assertEqual(parsed["tier"], "ultra")
            self.assertEqual(parsed["family_role"], "manager")
            self.assertTrue(parsed["confirmed_by_user"])
            self.assertEqual(parsed["subscription_account"], "owner@gmail.com")
            self.assertEqual(parsed["gemini_app_account"], "bridge_acct@gmail.com")
            self.assertEqual(len(parsed["perks"]), 2)
            self.assertNotIn("Keychain", json.dumps(parsed))

            prompt_ultra = db.render_gemini_prompt(ledger_path=p_ultra, project="Chronos")
            self.assertIn("Google AI Ultra", prompt_ultra)
            self.assertNotIn("not yet fully confirmed", prompt_ultra)
            self.assertIn("bridge_acct@gmail.com", prompt_ultra)
            self.assertNotIn("Keychain", prompt_ultra)
            self.assertNotIn("internal-profile-secret-note", prompt_ultra)
            self.assertIn("# [UTA] Chronos — Plan", prompt_ultra)

            p_member = os.path.join(d, "member.md")
            with open(p_member, "w", encoding="utf-8") as f:
                f.write(
                    "---\n"
                    "subscription_account: member@gmail.com\n"
                    "tier: pro\n"
                    "family_role: member\n"
                    "confirmed_by_user: true\n"
                    "---\n"
                )
            prompt_member = db.render_gemini_prompt(ledger_path=p_member, project="SharedProj")
            self.assertIn("Family Group Member", prompt_member)
            self.assertIn("Do NOT assume paid Colab compute units", prompt_member)

            # Confirmed Plus and Free ledgers must not claim plan/role is unverified,
            # unclosed frontmatter must not poison fields, and parenthetical 'unknown' must not drop valid email.
            p_plus = os.path.join(d, "plus.md")
            with open(p_plus, "w", encoding="utf-8") as f:
                f.write(
                    "---\n"
                    "subscription_account: plus_owner@gmail.com\n"
                    "tier: plus\n"
                    "family_role: none\n"
                    "confirmed_by_user: true\n"
                    "---\n\n"
                    "- Gemini app: gemini_plus@gmail.com (was unknown earlier)\n"
                )
            parsed_plus = db.parse_ledger(p_plus)
            self.assertEqual(parsed_plus["gemini_app_account"], "gemini_plus@gmail.com")
            prompt_plus = db.render_gemini_prompt(ledger_path=p_plus, project="PlusApp")
            self.assertIn("Google AI Plus", prompt_plus)
            self.assertNotIn("Unverified perks:", prompt_plus)
            self.assertIn("gemini_plus@gmail.com", prompt_plus)

            p_free = os.path.join(d, "free.md")
            with open(p_free, "w", encoding="utf-8") as f:
                f.write("---\ntier: free\nfamily_role: none\nconfirmed_by_user: true\n---\n")
            prompt_free = db.render_gemini_prompt(ledger_path=p_free, project="FreeApp")
            self.assertIn("Free-tier boundaries:", prompt_free)
            self.assertNotIn("Unverified perks:", prompt_free)

            p_unclosed = os.path.join(d, "unclosed_ledger.md")
            with open(p_unclosed, "w", encoding="utf-8") as f:
                f.write("---\nchecked: 2026-12-20\n# missing closing delimiter\ntier: ultra\nfamily_role: manager\n")
            self.assertEqual(db.parse_ledger(p_unclosed)["tier"], "unknown")

            # Accidental secret in ledger Status cell is redacted in both parse_ledger and render_gemini_prompt
            leaked_tok = "AIzaSyD-1234567890abcdefghijklmnopqrstuv"
            p_dirty = os.path.join(d, "dirty_ledger.md")
            with open(p_dirty, "w", encoding="utf-8") as f:
                f.write(
                    "---\ntier: ultra\nfamily_role: none\nconfirmed_by_user: true\n---\n\n"
                    f"| Perk | Status | Use it for | How |\n|---|---|---|---|\n| Gemini API credits | active {leaked_tok} | LLM | AI Studio |\n"
                )
            self.assertNotIn(leaked_tok, json.dumps(db.parse_ledger(p_dirty)))
            prompt_dirty = db.render_gemini_prompt(ledger_path=p_dirty, project="CleanPrompt")
            self.assertNotIn(leaked_tok, prompt_dirty)
            self.assertIn("<redacted>", prompt_dirty)

    def test_legacy_ledger_fallback_for_drive_bridge(self):
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}, clear=True):
            legacy = os.path.join(home, ".gemini", "google-ai-pilot", "perks-ledger.md")
            canonical = os.path.join(home, ".gemini", "use-them-all", "perks-ledger.md")
            os.makedirs(os.path.dirname(legacy))
            with open(legacy, "w", encoding="utf-8") as f:
                f.write(
                    "---\nsubscription_account: old_bridge@gmail.com\n"
                    "tier: ultra\nfamily_role: none\nconfirmed_by_user: true\n---\n"
                )
            parsed = db.parse_ledger(db.DEFAULT_LEDGER)
            self.assertTrue(parsed["exists"])
            self.assertTrue(parsed["legacy_fallback"])
            self.assertEqual(os.path.normpath(parsed["canonical_path"]), os.path.normpath(canonical))
            self.assertEqual(parsed["tier"], "ultra")
            self.assertEqual(parsed["subscription_account"], "old_bridge@gmail.com")
            # Symlink-resolved canonical path also falls back to legacy ledger.
            parsed_real = db.parse_ledger(os.path.realpath(canonical))
            self.assertTrue(parsed_real["exists"])
            self.assertTrue(parsed_real["legacy_fallback"])
            # Explicit custom path does not fall back to legacy ledger.
            parsed_custom = db.parse_ledger(os.path.join(home, "absent.md"))
            self.assertFalse(parsed_custom["exists"])
            self.assertNotIn("legacy_fallback", parsed_custom)
            # Canonical ledger takes precedence when both exist.
            os.makedirs(os.path.dirname(canonical))
            with open(canonical, "w", encoding="utf-8") as f:
                f.write(
                    "---\nsubscription_account: new_bridge@gmail.com\n"
                    "tier: pro\nfamily_role: manager\nconfirmed_by_user: true\n---\n"
                )
            parsed_primary = db.parse_ledger(db.DEFAULT_LEDGER)
            self.assertTrue(parsed_primary["exists"])
            self.assertEqual(parsed_primary["tier"], "pro")
            self.assertEqual(parsed_primary["subscription_account"], "new_bridge@gmail.com")
            self.assertNotIn("legacy_fallback", parsed_primary)
            # Legacy bridge folder and new bridge folder both normalize cleanly.
            fid1 = "1UtaFolderId000000000000000001"
            fid2 = "1AipFolderId000000000000000002"
            self.assertIsNotNone(db._normalize_drive_item(
                {"id": fid1, "name": "use-them-all-bridge", "mimeType": "application/vnd.google-apps.folder"}, "search"
            ))
            self.assertIsNotNone(db._normalize_drive_item(
                {"id": fid2, "name": "ai-pilot-bridge", "mimeType": "application/vnd.google-apps.folder"}, "search"
            ))


class FindPlansTests(unittest.TestCase):
    def _fake_gdrive(self, d, py_script):
        py_path = os.path.join(d, "fake_gdrive.py")
        with open(py_path, "w", encoding="utf-8") as f:
            f.write(py_script)
        if os.name == "nt":
            exe = os.path.join(d, "gdrive.cmd")
            with open(exe, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(f'@echo off\r\n"{sys.executable}" "{py_path}" %*\r\n')
            return exe
        exe = os.path.join(d, "gdrive")
        with open(exe, "w", encoding="utf-8") as f:
            f.write(f'#!/bin/sh\nexec "{sys.executable}" "{py_path}" "$@"\n')
        os.chmod(exe, os.stat(exe).st_mode | stat.S_IEXEC)
        return exe

    def test_no_drive_and_missing_cli(self):
        self.assertFalse(db.find_plans(no_drive=True)["available"])
        with mock.patch.object(db.shutil, "which", return_value=None):
            res = db.find_plans()
        self.assertFalse(res["available"])
        self.assertEqual(res["plans"], [])

    def test_rejects_newline_account_injection(self):
        secret_tok = "AIzaSyD-1234567890abcdefghijklmnopqrstuv"
        with mock.patch.object(db.shutil, "which", return_value="/usr/bin/gdrive"):
            for bad_acct in (
                "bad@gmail.com\nEVIL=1",
                "bad@gmail.com\n",
                "x@y.com; rm -rf /",
                "-leading-dash",
                "--flag",
                "has space",
                "acct$var",
                "acct`whoami`",
                'acct"quote',
                "acct'quote",
                r"acct\slash",
                "acct|pipe",
                "acct&bg",
                "acct>out",
                "acct<in",
                secret_tok,
            ):
                res = db.find_plans(account=bad_acct)
                self.assertFalse(res["available"], f"Should reject {bad_acct!r}")
                self.assertIn("invalid account", res["reason"])
                self.assertNotIn(secret_tok, json.dumps(res))

    def test_accepts_non_email_account_slugs_from_list_plugin_accounts(self):
        doc_id = "1SlugAccountPlanId0000000000001"
        for slug in ("work-drive", "acct_01", "org:team-1", "primary.google", "user+tag@sub.example.co.uk"):
            with mock.patch.object(db.shutil, "which", return_value="/usr/bin/gdrive"), \
                    mock.patch.object(db.subprocess, "run", return_value=mock.Mock(
                        returncode=0,
                        stdout=json.dumps([{"id": doc_id, "name": "[UTA] Slug Plan", "mimeType": "application/vnd.google-apps.document"}]),
                        stderr="",
                    )) as m_run:
                res = db.find_plans(query="[UTA]", account=slug, include_recent=False)
            self.assertTrue(res["available"], f"Failed for {slug!r}: {res}")
            self.assertEqual(res["account"], slug)
            self.assertEqual(m_run.call_args.kwargs["env"]["AGY_ACCOUNT"], slug)

    def test_find_plans_rate_limit_403_retry_and_distinction_from_auth(self):
        doc_id = "1RecoveredPlanId000000000000001"
        rate_err = (
            "googleapi: Error 403: Quota exceeded for quota metric 'Queries' and limit "
            "'Queries per minute' of service 'drive.googleapis.com', RATE_LIMIT_EXCEEDED"
        )
        # 1) Transient rate limit on `search` retries once and succeeds.
        with mock.patch.object(db.shutil, "which", return_value="/usr/bin/gdrive"), \
                mock.patch.object(db.time, "sleep") as m_sleep, \
                mock.patch.object(db.subprocess, "run", side_effect=[
                    mock.Mock(returncode=1, stdout="", stderr=rate_err),
                    mock.Mock(
                        returncode=0,
                        stdout=json.dumps([{"id": doc_id, "name": "[UTA] Recovered", "mimeType": "application/vnd.google-apps.document"}]),
                        stderr="",
                    ),
                ]) as m_run:
            res_ok = db.find_plans(query="[UTA]", include_recent=False, retry_delay=0.1)
        self.assertTrue(res_ok["available"])
        self.assertEqual(res_ok["plans"][0]["id"], doc_id)
        self.assertEqual(m_run.call_count, 2)
        m_sleep.assert_called_once_with(0.1)

        # 2) Persistent rate limit sets rate_limited=True, auth_required=False, and warns against re-auth.
        with mock.patch.object(db.shutil, "which", return_value="/usr/bin/gdrive"), \
                mock.patch.object(db.subprocess, "run", return_value=mock.Mock(
                    returncode=1, stdout="", stderr=rate_err,
                )):
            res_rl = db.find_plans(query="[UTA]", include_recent=False, retry_delay=0)
        self.assertFalse(res_rl["available"])
        self.assertTrue(res_rl["rate_limited"])
        self.assertFalse(res_rl["auth_required"])
        self.assertIn("not a sign-in failure", res_rl["reason"])

        # 3) Partial rate limit (`search` succeeds, `recent` fails with rateLimitExceeded after retry) preserves plans and flags rate_limited.
        with mock.patch.object(db.shutil, "which", return_value="/usr/bin/gdrive"), \
                mock.patch.object(db.subprocess, "run", side_effect=[
                    mock.Mock(
                        returncode=0,
                        stdout=json.dumps([{"id": doc_id, "name": "[UTA] Partial", "mimeType": "application/vnd.google-apps.document"}]),
                        stderr="",
                    ),
                    mock.Mock(returncode=1, stdout="", stderr="Error 403: Rate Limit Exceeded, rateLimitExceeded"),
                    mock.Mock(returncode=1, stdout="", stderr="Error 403: Rate Limit Exceeded, rateLimitExceeded"),
                ]):
            res_partial = db.find_plans(query="[UTA]", include_recent=True, retry_delay=0)
        self.assertTrue(res_partial["available"])
        self.assertTrue(res_partial.get("rate_limited"))
        self.assertEqual(len(res_partial["plans"]), 1)
        self.assertTrue(res_partial.get("warnings"))

    def test_go_nil_slice_in_wrapper_pascalcase_ndjson_and_status_deprioritization(self):
        # 1) Go struct with nil slice `{"files": null}` must return [] instead of ValueError
        self.assertEqual(db._extract_items_from_gdrive_json('{"files": null}'), [])
        self.assertEqual(db._extract_items_from_gdrive_json('{"Files": null, "NextPageToken": ""}'), [])

        # 2) NDJSON and PascalCase Go struct fields normalize cleanly, and Status handoff sorts after real plans
        status_id = "1StatusHandoffId00000000000001"
        plan_id = "1RealGeminiPlanId0000000000002"
        ndjson = (
            json.dumps({"ID": status_id, "Name": "[UTA] Demo - Status.md", "MimeType": "text/markdown"})
            + "\n"
            + json.dumps({"ID": plan_id, "Name": "[UTA] Demo — Plan", "MimeType": "application/vnd.google-apps.document"})
            + "\n"
        )
        fake_code = f"import sys\nprint({ndjson!r})\n"
        with tempfile.TemporaryDirectory() as d:
            exe = self._fake_gdrive(d, fake_code)
            with mock.patch.object(db.shutil, "which", return_value=exe):
                res = db.find_plans(query="[UTA]", include_recent=False)
        self.assertTrue(res["available"], res)
        self.assertEqual([p["id"] for p in res["plans"]], [plan_id, status_id])
        self.assertFalse(res["plans"][0]["is_status_handoff"])
        self.assertTrue(res["plans"][1]["is_status_handoff"])

    def test_find_plans_handles_go_null_wrapped_files_dedup_and_account_env(self):
        doc_id = "1DocPlanId000000000000000000001"
        md_id = "1MdPlanId0000000000000000000002"
        img_id = "1PngNoiseId00000000000000000003"
        trash_id = "1TrashedDocId000000000000000004"
        fake_code = f"""import json, os, sys
acct = os.environ.get("AGY_ACCOUNT", "")
if acct != "target@gmail.com":
    sys.stderr.write("wrong account: " + acct + "\\n")
    sys.exit(1)
args = sys.argv[1:]
if "search" in args:
    # Go nil slice JSON output!
    print("null")
elif "recent" in args:
    print(json.dumps({{"files": [
        {{"id": "{doc_id}", "name": "[UTA] Video App — Plan", "mimeType": "application/vnd.google-apps.document", "modifiedTime": "2026-12-20T10:00:00Z"}},
        {{"id": "{doc_id}", "name": "Duplicate entry", "mimeType": "application/vnd.google-apps.document"}},
        {{"id": "{md_id}", "name": "notes.md", "mimeType": "text/markdown"}},
        {{"id": "{img_id}", "name": "photo.png", "mimeType": "image/png"}},
        {{"id": "{trash_id}", "name": "[UTA] Old", "mimeType": "application/vnd.google-apps.document", "trashed": True}}
    ]}}))
"""
        with tempfile.TemporaryDirectory() as d:
            exe = self._fake_gdrive(d, fake_code)
            with mock.patch.object(db.shutil, "which", return_value=exe):
                res = db.find_plans(query="[UTA]", account="target@gmail.com", max_results=10)
        self.assertTrue(res["available"], res)
        self.assertEqual(res["account"], "target@gmail.com")
        self.assertEqual([p["id"] for p in res["plans"]], [doc_id, md_id])
        self.assertTrue(res["plans"][0]["is_google_doc"])
        self.assertIn("export", res["plans"][0]["fetch_hint"])
        self.assertFalse(res["plans"][1]["is_google_doc"])
        self.assertIn("download", res["plans"][1]["fetch_hint"])

    def test_windows_cmd_wrapping_and_auth_failure(self):
        with mock.patch.object(db.platform, "system", return_value="Windows"), \
                mock.patch.dict(os.environ, {"COMSPEC": "cmd.exe"}, clear=True), \
                mock.patch.object(db.shutil, "which", return_value="C:\\bin\\gdrive.cmd"), \
                mock.patch.object(
                    db.subprocess,
                    "run",
                    return_value=mock.Mock(returncode=1, stdout="", stderr="needs authentication"),
                ) as m_run:
            res = db.find_plans(query="[UTA]", include_recent=False)
        self.assertFalse(res["available"])
        self.assertTrue(res["auth_required"])
        self.assertFalse(res["rate_limited"])
        self.assertIn("needs authentication", res["reason"])
        self.assertEqual(m_run.call_count, 1)
        self.assertEqual(m_run.call_args.args[0][:4], ["cmd.exe", "/d", "/c", "C:\\bin\\gdrive.cmd"])
        self.assertIs(m_run.call_args.kwargs.get("stdin"), subprocess.DEVNULL)


class InspectPlanTests(unittest.TestCase):
    def test_parses_gdocs_escaped_markdown_fences_and_setext(self):
        content = (
            "\ufeff---\r\n"
            "project: Podcast Studio\r\n"
            "status: ready-for-build\r\n"
            "---\r\n\r\n"
            "\\# \\[UTA\\] Podcast Studio — Plan\r\n\r\n"
            "Architecture Overview\r\n"
            "---------------------\r\n\r\n"
            "\\- \\[ \\] Build audio pipeline\r\n"
            "1\\. \\[x\\] Research TTS options\r\n\r\n"
            "```markdown\r\n"
            "# Not a real heading\r\n"
            "- [ ] Not a real checklist item\r\n"
            "```\r\n"
        )
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "exported.md")
            with open(p, "wb") as f:
                f.write(content.encode("utf-8"))
            out = db.inspect_plan(p)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["title"], "Podcast Studio")
        self.assertEqual(out["frontmatter"]["status"], "ready-for-build")
        self.assertEqual(
            out["headings"],
            [
                {"level": 1, "text": "[UTA] Podcast Studio — Plan"},
                {"level": 2, "text": "Architecture Overview"},
            ],
        )
        self.assertEqual(
            out["checklist"],
            [
                {"done": False, "text": "Build audio pipeline"},
                {"done": True, "text": "Research TTS options"},
            ],
        )
        self.assertEqual(out["checklist_total"], 2)
        self.assertEqual(out["checklist_remaining"], 1)

    def test_rejects_gdoc_stub_and_binary_files(self):
        doc_id = "1GdocPointerFileId00000000000099"
        with tempfile.TemporaryDirectory() as d:
            p_stub = os.path.join(d, "wrong.md")
            with open(p_stub, "w", encoding="utf-8") as f:
                json.dump({"doc_id": doc_id}, f)
            r_stub = db.inspect_plan(p_stub)
            self.assertFalse(r_stub["ok"])
            self.assertEqual(r_stub.get("doc_id"), doc_id)

            p_bin = os.path.join(d, "binary.pdf")
            with open(p_bin, "wb") as f:
                f.write(b"\xff\xfe\x00\x81not-utf8")
            r_bin = db.inspect_plan(p_bin)
            self.assertFalse(r_bin["ok"])
            self.assertIn("UTF-8", r_bin["error"])

    def test_top_hr_unclosed_fm_nested_fences_inline_backticks_setext_and_gdocs_escapes(self):
        with tempfile.TemporaryDirectory() as d:
            # 1) Plan starting with Markdown horizontal rule `---` must not swallow top headings
            p_hr = os.path.join(d, "hr.md")
            with open(p_hr, "w", encoding="utf-8") as f:
                f.write(
                    "---\n"
                    "# \\[UTA\\] C\\+\\+ Engine — Plan\\!\n\n"
                    "## Goal\n"
                    "Build engine.\n"
                    "Note: latency < 10ms\n\n"
                    "---\n"
                    "## Checklist\n"
                    "\\+ \\[ \\] Escaped plus task\n"
                    "2) [x] Paren numbered task\n"
                    "- ☑ Unicode checked task\n\n"
                    "2. Numbered line before HR\n"
                    "---\n"
                    "> Quote before HR\n"
                    "---\n"
                    "````markdown\n"
                    "```python\n"
                    "# Fake Heading Inside Nested Fence\n"
                    "- [ ] Fake Task Inside Nested Fence\n"
                    "```\n"
                    "````\n\n"
                    "```inline triple backticks``` in a sentence.\n\n"
                    "## Final Section\n"
                    "- [ ] Final Real Task\n"
                )
            out_hr = db.inspect_plan(p_hr)
            self.assertTrue(out_hr["ok"], out_hr)
            self.assertEqual(out_hr["frontmatter"], {})
            self.assertEqual(out_hr["title"], "[UTA] C++ Engine — Plan!")
            self.assertEqual(
                [h["text"] for h in out_hr["headings"]],
                ["[UTA] C++ Engine — Plan!", "Goal", "Checklist", "Final Section"],
            )
            self.assertEqual(
                out_hr["checklist"],
                [
                    {"done": False, "text": "Escaped plus task"},
                    {"done": True, "text": "Paren numbered task"},
                    {"done": True, "text": "Unicode checked task"},
                    {"done": False, "text": "Final Real Task"},
                ],
            )

            # 2) Unclosed `---` at line 0 must not poison title from `Project: ...` in body
            p_unc = os.path.join(d, "unclosed.md")
            with open(p_unc, "w", encoding="utf-8") as f:
                f.write("---\n# [UTA] True Title — Plan\n\nProject: Not Frontmatter\n")
            out_unc = db.inspect_plan(p_unc)
            self.assertEqual(out_unc["frontmatter"], {})
            self.assertEqual(out_unc["title"], "[UTA] True Title — Plan")


class HandoffStateAndSecretSafetyTests(unittest.TestCase):
    def test_state_lifecycle_and_platform_sync_commands(self):
        plan_id = "1PlanFileId00000000000000000001"
        folder_id = "1BridgeFolderId0000000000000002"
        status_id = "1StatusFileId000000000000000003"

        with tempfile.TemporaryDirectory() as ws:
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = db.main([
                    "render-handoff",
                    "--workspace", ws,
                    "--project", "星光播客",
                    "--status", "in-progress",
                    "--plan-ref", f"https://docs.google.com/document/d/{plan_id}/edit",
                    "--plan-title", "[UTA] 星光播客 — Plan",
                    "--summary", "Implemented episode script generator.",
                    "--completed", " TTS config verified ",
                    "--question", "Should chapter transitions include ambient rain?",
                    "--json",
                ])
            self.assertEqual(rc, 0)
            first = json.loads(buf.getvalue())
            self.assertTrue(os.path.isfile(first["output"]))
            self.assertIn("gdrive mutate upload", first["recommended_gdrive_sync"])

            # Record folder + status file ID + account
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = db.main([
                    "record-state",
                    "--workspace", ws,
                    "--project", "星光播客",
                    "--account", "alex@example.com",
                    "--bridge-folder", folder_id,
                    "--status-file", status_id,
                    "--status", "ready-for-review",
                ])
            self.assertEqual(rc2, 0)

            # POSIX vs Windows PowerShell sync command hint
            with mock.patch.object(db.platform, "system", return_value="Darwin"):
                buf_mac = io.StringIO()
                with redirect_stdout(buf_mac):
                    self.assertEqual(db.main(["show-state", "--workspace", ws, "--project", "星光播客"]), 0)
                mac_cmd = json.loads(buf_mac.getvalue())["recommended_gdrive_sync"]
            self.assertTrue(mac_cmd.startswith(f"AGY_ACCOUNT=alex@example.com gdrive mutate update {status_id} "))

            with mock.patch.object(db.platform, "system", return_value="Windows"):
                buf_win = io.StringIO()
                with redirect_stdout(buf_win):
                    self.assertEqual(db.main(["show-state", "--workspace", ws, "--project", "星光播客"]), 0)
                win_cmd = json.loads(buf_win.getvalue())["recommended_gdrive_sync"]
            self.assertTrue(win_cmd.startswith(f'$env:AGY_ACCOUNT = "alex@example.com"; gdrive mutate update {status_id} '))

            # Non-email account identifier from list_plugin_accounts works identically across record-state & show-state
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    db.main([
                        "record-state",
                        "--workspace", ws,
                        "--project", "星光播客",
                        "--account", "work-drive_01",
                    ]),
                    0,
                )
            with mock.patch.object(db.platform, "system", return_value="Darwin"):
                buf_slug_mac = io.StringIO()
                with redirect_stdout(buf_slug_mac):
                    self.assertEqual(db.main(["show-state", "--workspace", ws, "--project", "星光播客"]), 0)
                self.assertTrue(
                    json.loads(buf_slug_mac.getvalue())["recommended_gdrive_sync"].startswith(
                        f"AGY_ACCOUNT=work-drive_01 gdrive mutate update {status_id} "
                    )
                )

            # Passing a secret token (including JWT) in --account exits with code 2 and never echoes;
            # invalid non-secret --account exits with code 1 and also never echoes the raw argument!
            jwt_tok = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
            for sec_acct in ("AIzaSyD-1234567890abcdefghijklmnopqrstuv", f"Bearer {jwt_tok}"):
                err_sec = io.StringIO()
                with redirect_stdout(io.StringIO()), redirect_stderr(err_sec):
                    self.assertEqual(
                        db.main(["record-state", "--workspace", ws, "--project", "星光播客", "--account", sec_acct]),
                        2,
                    )
                self.assertNotIn("AIzaSyD", err_sec.getvalue())
                self.assertNotIn("eyJhbGci", err_sec.getvalue())

            err_invalid = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err_invalid):
                self.assertEqual(
                    db.main(["record-state", "--workspace", ws, "--project", "星光播客", "--account", "bad!custom_opaque_val"]),
                    1,
                )
            self.assertNotIn("custom_opaque_val", err_invalid.getvalue())

    def test_handoff_blocks_secrets_and_never_echoes_them(self):
        env_secret = "CustomEnvApiSecretValue987654"
        secret_samples = [
            "AIzaSyD-1234567890abcdefghijklmnopqrstuv",
            "ya29.a0AfH6SMBx1234567890abcdef",
            "GOCSPX-1234567890abcdefghij",
            "ghp_1234567890abcdefghijklmnopqrstuvwx",
            "sk-proj-1234567890abcdefghijklmnop",
            "-----BEGIN RSA PRIVATE KEY-----",
            "https://alice:supersecretpass@github.com/org/repo.git",
            env_secret,
        ]
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": env_secret}, clear=False):
            for idx, secret_val in enumerate(secret_samples):
                out_file = os.path.join(d, f"handoff-{idx}.md")
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    rc = db.main([
                        "render-handoff",
                        "--project", "SecTest",
                        "--summary", f"Debug output had {secret_val} inside",
                        "--output", out_file,
                    ])
                self.assertEqual(rc, 2, f"Did not block secret #{idx}")
                self.assertFalse(os.path.exists(out_file), f"Must not write file on secret #{idx}")
                self.assertNotIn(secret_val, out_buf.getvalue())
                self.assertNotIn(secret_val, err_buf.getvalue())

    def test_non_utf8_cp1252_stdout_never_crashes(self):
        class _StrictCp1252:
            encoding = "cp1252"

            def __init__(self):
                self.parts = []

            def write(self, s):
                s.encode("cp1252", errors="strict")
                self.parts.append(s)
                return len(s)

            def flush(self):
                pass

            def getvalue(self):
                return "".join(self.parts)

        s_json = _StrictCp1252()
        with redirect_stdout(s_json):
            rc = db.main([
                "render-handoff",
                "--project", "中文项目 🚀",
                "--summary", "完成了第一阶段测试",
                "--json",
            ])
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(s_json.getvalue())["project"], "中文项目 🚀")

        s_txt = _StrictCp1252()
        with redirect_stdout(s_txt):
            rc2 = db.main([
                "render-handoff",
                "--project", "中文项目 🚀",
                "--summary", "完成了第一阶段测试",
            ])
        self.assertEqual(rc2, 0)
        self.assertIn("[UTA]", s_txt.getvalue())

    def test_quoted_hash_frontmatter_roundtrip_and_multiline_bullets(self):
        with tempfile.TemporaryDirectory() as d:
            out_md = os.path.join(d, "status.md")
            with redirect_stdout(io.StringIO()):
                rc = db.main([
                    "render-handoff",
                    "--project", "C# Project #1",
                    "--status", "ready-for-review",
                    "--summary", "All modules compiled.",
                    "--completed", "Step 1 done\nVerified on macOS & Linux",
                    "--output", out_md,
                    "--json",
                ])
            self.assertEqual(rc, 0)
            inspected = db.inspect_plan(out_md)
            self.assertTrue(inspected["ok"], inspected)
            self.assertEqual(inspected["frontmatter"]["project"], "C# Project #1")
            self.assertEqual(inspected["title"], "C# Project #1")
            with open(out_md, "r", encoding="utf-8") as f:
                body = f.read()
            self.assertIn("- Step 1 done\n  Verified on macOS & Linux", body)

    def test_state_inheritance_long_cjk_filename_account_validation_and_new_secret_tokens(self):
        plan_id = "1InheritedPlanId00000000000001"
        long_cjk = "超长中文项目名称测试" * 15  # 150 CJK chars (450 UTF-8 bytes if untruncated)
        with tempfile.TemporaryDirectory() as ws:
            # 1) Reject shell-injection account & whitespace-only --project cleanly without traceback
            err = io.StringIO()
            with redirect_stderr(err):
                self.assertEqual(
                    db.main(["record-state", "--workspace", ws, "--project", "Demo", "--account", "x@y.com; whoami"]),
                    1,
                )
                self.assertEqual(
                    db.main(["record-state", "--state-dir", os.path.join(ws, "st"), "--project", "   "]),
                    1,
                )

            # 2) Record plan_ref + plan_title once, then render-handoff inherits them & truncates 450-byte CJK filename
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    db.main([
                        "record-state",
                        "--workspace", ws,
                        "--project", long_cjk,
                        "--plan-ref", plan_id,
                        "--plan-title", "[UTA] Inherited Plan Title",
                    ]),
                    0,
                )
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.assertEqual(
                    db.main([
                        "render-handoff",
                        "--workspace", ws,
                        "--project", long_cjk,
                        "--summary", "Inherited plan metadata cleanly.",
                        "--json",
                    ]),
                    0,
                )
            res = json.loads(buf.getvalue())
            self.assertLess(len(os.path.basename(res["output"]).encode("utf-8")), 200)
            with open(res["output"], "r", encoding="utf-8") as f:
                md_text = f.read()
            self.assertIn(f"source_plan_id: {plan_id}", md_text)
            self.assertIn('source_plan_title: "[UTA] Inherited Plan Title"', md_text)

            # 3) `--json` without `--output`/`--workspace` returns `"markdown"` in payload,
            # and placeholder env var `GEMINI_API_KEY=disabled` does not cause false-positive exit 2
            buf_mem = io.StringIO()
            with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "disabled"}, clear=False), \
                    redirect_stdout(buf_mem):
                self.assertEqual(
                    db.main(["render-handoff", "--project", "MemProj", "--summary", "feature disabled cleanly", "--json"]),
                    0,
                )
            self.assertIn("# [UTA] MemProj", json.loads(buf_mem.getvalue())["markdown"])

            # 4) Newly covered tokens (Hugging Face, Google OAuth refresh token, AWS AKIA) are blocked
            for tok in (
                "hf_" + "aB3" * 12,
                "1//0" + "xYz9_-" * 7,
                "AKIAIOSFODNN7EXAMPLE",
            ):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(
                        db.main(["render-handoff", "--project", "Sec2", "--summary", f"leak {tok}"]),
                        2,
                    )


class GeminiSkillExportTests(unittest.TestCase):
    def _write_ledger(self, path, content):
        mode = "wb" if isinstance(content, bytes) else "w"
        kwargs = {} if isinstance(content, bytes) else {"encoding": "utf-8", "newline": "\n"}
        with open(path, mode, **kwargs) as f:
            f.write(content)

    def test_export_zip_via_workspace_and_explicit_output_structure_and_frontmatter(self):
        with tempfile.TemporaryDirectory() as ws:
            ledger_path = os.path.join(ws, "ultra.md")
            self._write_ledger(
                ledger_path,
                b"\xef\xbb\xbf\r\n---\r\n"
                b"subscription_account: owner@gmail.com\r\n"
                b"tier: ultra\r\n"
                b"family_role: manager\r\n"
                b"confirmed_by_user: true\r\n"
                b"---\r\n\r\n"
                b"## Accounts on this machine\r\n"
                b"- Gemini app (optional): bridge_acct@gmail.com\r\n\r\n"
                b"## Use these instead of local or paid resources\r\n"
                b"| Perk | Status | Use it for | How |\r\n"
                b"|---|---|---|---|\r\n"
                b"| Colab paid tier | active (1000 CU) | GPU, ML | internal-profile-secret |\r\n"
                b"| Gemini API credits | active | batch LLM | key lives in: macOS Keychain |\r\n",
            )
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = db.main([
                    "export-gemini-skill",
                    "--ledger", ledger_path,
                    "--workspace", ws,
                    "--json",
                ])
            self.assertEqual(rc, 0)
            res = json.loads(buf.getvalue())
            self.assertTrue(res["ok"])
            self.assertEqual(res["format"], "zip")
            self.assertEqual(res["skill_name"], "use-them-all")
            self.assertIsNone(res["project"])
            self.assertEqual(res["entries"], ["SKILL.md", "references/bridge-protocol.md"])
            expected_zip = os.path.join(ws, ".use-them-all", "gemini-skill", "use-them-all.zip")
            self.assertEqual(res["output"], os.path.abspath(expected_zip))
            self.assertTrue(os.path.isfile(expected_zip))
            self.assertEqual(res["size_bytes"], os.path.getsize(expected_zip))
            self.assertEqual(res["ledger_summary"]["tier"], "ultra")
            self.assertEqual(res["ledger_summary"]["family_role"], "manager")
            self.assertTrue(res["ledger_summary"]["confirmed_by_user"])
            self.assertEqual(res["ledger_summary"]["bridge_account"], "bridge_acct@gmail.com")
            self.assertTrue(any("Customize -> Skills" in s for s in res["upload_steps"]))
            self.assertTrue(any("/use-them-all" in s for s in res["upload_steps"]))

            with zipfile.ZipFile(expected_zip, "r") as zf:
                names = zf.namelist()
                self.assertEqual(names, ["SKILL.md", "references/bridge-protocol.md"])
                for zi in zf.infolist():
                    self.assertNotIn("\\", zi.filename)
                    self.assertFalse(zi.filename.startswith("/"))
                    self.assertNotIn("..", zi.filename.split("/"))
                    self.assertNotIn(".DS_Store", zi.filename)
                    self.assertNotIn("__MACOSX", zi.filename)
                    self.assertNotIn("__pycache__", zi.filename)
                    self.assertEqual((zi.external_attr >> 16) & 0o777, 0o644)
                raw_skill = zf.read("SKILL.md")
                raw_ref = zf.read("references/bridge-protocol.md")

            self.assertFalse(raw_skill.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"\r", raw_skill)
            self.assertNotIn(b"\r", raw_ref)
            skill_text = raw_skill.decode("utf-8")
            self.assertTrue(skill_text.startswith("---\n"))
            fm, body_start = db._parse_frontmatter(skill_text.splitlines())
            self.assertEqual(fm["name"], "use-them-all")
            self.assertTrue(fm["description"])
            self.assertLessEqual(len(fm["description"]), 1024)
            self.assertGreater(body_start, 2)
            self.assertIn("Google AI Ultra", skill_text)
            self.assertNotIn("not yet fully confirmed", skill_text)
            self.assertIn("bridge_acct@gmail.com", skill_text)
            self.assertIn("GEMINI_API_KEY", skill_text)
            self.assertIn("vertexai=True", skill_text)
            self.assertIn("[references/bridge-protocol.md](references/bridge-protocol.md)", skill_text)
            self.assertNotIn("Keychain", skill_text)
            self.assertNotIn("internal-profile-secret", skill_text)
            self.assertIn("Customize -> Skills", raw_ref.decode("utf-8"))

            # Explicit --output .zip path infers zip format automatically and supports custom --skill-name
            explicit_zip = os.path.join(ws, "out", "custom-uta.zip")
            buf2 = io.StringIO()
            with redirect_stdout(buf2):
                rc2 = db.main([
                    "export-gemini-skill",
                    "--ledger", ledger_path,
                    "--skill-name", "my-uta-2",
                    "--output", explicit_zip,
                ])
            self.assertEqual(rc2, 0)
            res2 = json.loads(buf2.getvalue())
            self.assertEqual(res2["format"], "zip")
            self.assertEqual(res2["skill_name"], "my-uta-2")
            self.assertTrue(os.path.isfile(explicit_zip))

    def test_export_md_standalone_stdout_file_no_references_and_missing_ref_degradation(self):
        with tempfile.TemporaryDirectory() as d:
            missing_ledger = os.path.join(d, "missing.md")

            # 1) Neither --output nor --workspace defaults to standalone SKILL.md on stdout without writing files
            buf_txt = io.StringIO()
            with redirect_stdout(buf_txt):
                rc = db.main(["export-gemini-skill", "--ledger", missing_ledger])
            self.assertEqual(rc, 0)
            md_stdout = buf_txt.getvalue()
            self.assertTrue(md_stdout.startswith("---\nname: use-them-all\n"))
            self.assertNotIn("references/bridge-protocol.md", md_stdout)
            self.assertEqual(os.listdir(d), [])

            # 2) --format md --json without output returns skill_md in payload
            buf_json = io.StringIO()
            with redirect_stdout(buf_json):
                rc_j = db.main(["export-gemini-skill", "--ledger", missing_ledger, "--format", "md", "--json"])
            self.assertEqual(rc_j, 0)
            payload = json.loads(buf_json.getvalue())
            self.assertEqual(payload["format"], "md")
            self.assertIsNone(payload["output"])
            self.assertIn("Unverified Google AI Plan", payload["skill_md"])
            self.assertNotIn("references/bridge-protocol.md", payload["skill_md"])

            # 3) --output .../SKILL.md infers md format
            out_md = os.path.join(d, "sub", "SKILL.md")
            buf_md = io.StringIO()
            with redirect_stdout(buf_md):
                rc_m = db.main(["export-gemini-skill", "--ledger", missing_ledger, "--output", out_md])
            self.assertEqual(rc_m, 0)
            self.assertEqual(json.loads(buf_md.getvalue())["format"], "md")
            self.assertTrue(os.path.isfile(out_md))
            with open(out_md, "rb") as f:
                raw_md = f.read()
            self.assertNotIn(b"\r", raw_md)
            self.assertNotIn("references/bridge-protocol.md", raw_md.decode("utf-8"))

            # 4) --no-references zip bundles SKILL.md only and omits relative link
            out_noref = os.path.join(d, "minimal.zip")
            buf_nr = io.StringIO()
            with redirect_stdout(buf_nr):
                rc_nr = db.main([
                    "export-gemini-skill",
                    "--ledger", missing_ledger,
                    "--output", out_noref,
                    "--no-references",
                ])
            self.assertEqual(rc_nr, 0)
            self.assertEqual(json.loads(buf_nr.getvalue())["entries"], ["SKILL.md"])
            with zipfile.ZipFile(out_noref, "r") as zf:
                self.assertEqual(zf.namelist(), ["SKILL.md"])
                self.assertNotIn("references/bridge-protocol.md", zf.read("SKILL.md").decode("utf-8"))

            # 5) Missing sibling reference file degrades cleanly with warning and no broken link
            out_missing_ref = os.path.join(d, "missing-ref.zip")
            res_mr = db.export_gemini_skill_package(
                ledger_path=missing_ledger,
                output=out_missing_ref,
                reference_path=os.path.join(d, "does-not-exist.md"),
            )
            self.assertTrue(res_mr["ok"])
            self.assertEqual(res_mr["entries"], ["SKILL.md"])
            self.assertTrue(res_mr.get("warnings"))
            with zipfile.ZipFile(out_missing_ref, "r") as zf:
                self.assertNotIn("references/bridge-protocol.md", zf.read("SKILL.md").decode("utf-8"))

            # 6) --format zip without --output or --workspace exits with code 1 cleanly
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                self.assertEqual(
                    db.main(["export-gemini-skill", "--ledger", missing_ledger, "--format", "zip"]),
                    1,
                )
            self.assertIn("--output", err.getvalue())

    def test_export_all_ledger_tiers_roles_template_corrupt_and_ledger_secret_redaction(self):
        with tempfile.TemporaryDirectory() as d:
            # Template ledger never leaks placeholder email and treats unconfirmed template as unverified
            template_path = os.path.join(
                REPO_ROOT, "skills", "use-them-all-perks-onboarding", "references", "ledger-template.md"
            )
            md_tpl, _ = db.render_gemini_skill_markdown(ledger_path=template_path)
            self.assertNotIn("someone@gmail.com", md_tpl)
            self.assertIn("not yet fully confirmed", md_tpl)
            self.assertIn("Unverified perks:", md_tpl)

            # Pro family member enforces manager-only boundaries
            p_member = os.path.join(d, "member.md")
            self._write_ledger(p_member, "---\ntier: pro\nfamily_role: member\nconfirmed_by_user: true\n---\n")
            md_member, _ = db.render_gemini_skill_markdown(ledger_path=p_member)
            self.assertIn("Family Group Member", md_member)
            self.assertIn("Do NOT assume paid Colab compute units", md_member)

            # Unconfirmed Pro manager reminds to confirm before burning paid compute units
            p_unconf = os.path.join(d, "unconf.md")
            self._write_ledger(p_unconf, "---\ntier: pro\nfamily_role: manager\nconfirmed_by_user: false\n---\n")
            md_unconf, _ = db.render_gemini_skill_markdown(ledger_path=p_unconf)
            self.assertIn("not yet fully confirmed", md_unconf)
            self.assertIn("confirm my ledger", md_unconf)

            # Plus and Free individual plans
            p_plus = os.path.join(d, "plus.md")
            self._write_ledger(p_plus, "---\ntier: plus\nfamily_role: none\nconfirmed_by_user: true\n---\n")
            md_plus, _ = db.render_gemini_skill_markdown(ledger_path=p_plus)
            self.assertIn("Google AI Plus", md_plus)
            self.assertNotIn("Unverified perks:", md_plus)

            p_free = os.path.join(d, "free.md")
            self._write_ledger(p_free, "---\ntier: free\nfamily_role: none\nconfirmed_by_user: true\n---\n")
            md_free, _ = db.render_gemini_skill_markdown(ledger_path=p_free)
            self.assertIn("Free-tier boundaries:", md_free)

            # Corrupt non-UTF-8 ledger degrades cleanly with warning
            p_corrupt = os.path.join(d, "corrupt.md")
            self._write_ledger(p_corrupt, b"\xff\xfe\x80not-utf8")
            res_corrupt = db.export_gemini_skill_package(ledger_path=p_corrupt, fmt="md")
            self.assertTrue(res_corrupt["ok"])
            self.assertTrue(res_corrupt.get("warnings"))
            self.assertIn("Unverified Google AI Plan", res_corrupt["skill_md"])

            # Accidental token in ledger row is redacted
            leaked_tok = "AIzaSyD-1234567890abcdefghijklmnopqrstuv"
            p_dirty = os.path.join(d, "dirty.md")
            self._write_ledger(
                p_dirty,
                "---\ntier: ultra\nfamily_role: none\nconfirmed_by_user: true\n---\n\n"
                f"| Perk | Status | Use it for | How |\n|---|---|---|---|\n| Gemini API credits | active {leaked_tok} | LLM | AI Studio |\n",
            )
            md_dirty, _ = db.render_gemini_skill_markdown(ledger_path=p_dirty)
            self.assertNotIn(leaked_tok, md_dirty)
            self.assertIn("<redacted>", md_dirty)

    def test_export_project_scoped_long_cjk_quotes_and_validation(self):
        with tempfile.TemporaryDirectory() as d:
            missing_ledger = os.path.join(d, "missing.md")
            tricky_proj = 'C# "Alpha": ' + ("超长中文项目测试" * 20)
            md_proj, _ = db.render_gemini_skill_markdown(ledger_path=missing_ledger, project=tricky_proj)
            fm, _ = db._parse_frontmatter(md_proj.splitlines())
            self.assertEqual(fm["name"], "use-them-all")
            self.assertLessEqual(len(fm["description"]), 1024)
            self.assertIn('C# "Alpha":', fm["description"])
            self.assertIn(f"# [UTA] {tricky_proj} — Plan", md_proj)
            self.assertIn(f"[UTA] {tricky_proj} - Status.md", md_proj)

            # Empty / control-char project (including C1 ANSI CSI) rejected cleanly with exit 1
            for bad_proj in ("   ", "Bad\x00Project", "Ansi\x1b[31mProj", "C1\x9b31mProj"):
                err = io.StringIO()
                with redirect_stdout(io.StringIO()), redirect_stderr(err):
                    self.assertEqual(
                        db.main(["export-gemini-skill", "--ledger", missing_ledger, "--project", bad_proj]),
                        1,
                    )

    def test_export_invalid_skill_names_secret_blocking_and_io_error_exit_codes(self):
        env_secret = "custom-env-secret-token-98765"
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": env_secret}, clear=False):
            missing_ledger = os.path.join(d, "missing.md")

            # 1) Invalid skill names exit 1 and write nothing
            bad_names = [
                "",
                "   ",
                "UpperCase",
                "has space",
                "under_score",
                "-leading",
                "trailing-",
                "double--hyphen",
                "../escape",
                "a" * 65,
                "con",
                "nul",
                "com1",
                "bad\nname",
            ]
            for idx, bad in enumerate(bad_names):
                target = os.path.join(d, f"bad-{idx}.zip")
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc = db.main([
                        "export-gemini-skill",
                        "--ledger", missing_ledger,
                        f"--skill-name={bad}",
                        "--output", target,
                    ])
                self.assertEqual(rc, 1, f"Should reject skill-name {bad!r} with exit 1")
                self.assertFalse(os.path.exists(target))

            # 2) Secrets in --project, --skill-name (env value), or reference file exit 2 with zero echo & no file written
            for idx, sec in enumerate((
                "AIzaSyD-1234567890abcdefghijklmnopqrstuv",
                "ghp_1234567890abcdefghijklmnopqrstuvwx",
                env_secret,
            )):
                target = os.path.join(d, f"sec-proj-{idx}.zip")
                out_b, err_b = io.StringIO(), io.StringIO()
                with redirect_stdout(out_b), redirect_stderr(err_b):
                    rc = db.main([
                        "export-gemini-skill",
                        "--ledger", missing_ledger,
                        "--project", f"App {sec}",
                        "--output", target,
                    ])
                self.assertEqual(rc, 2)
                self.assertFalse(os.path.exists(target))
                self.assertNotIn(sec, out_b.getvalue())
                self.assertNotIn(sec, err_b.getvalue())

            target_env_name = os.path.join(d, "sec-name.zip")
            err_n = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err_n):
                rc_n = db.main([
                    "export-gemini-skill",
                    "--ledger", missing_ledger,
                    "--skill-name", env_secret,
                    "--output", target_env_name,
                ])
            self.assertEqual(rc_n, 2)
            self.assertFalse(os.path.exists(target_env_name))
            self.assertNotIn(env_secret, err_n.getvalue())

            dirty_ref = os.path.join(d, "dirty-ref.md")
            self._write_ledger(dirty_ref, "Ref with secret AIzaSyD-1234567890abcdefghijklmnopqrstuv\n")
            target_ref = os.path.join(d, "sec-ref.zip")
            with self.assertRaises(db.SecretDetectedError):
                db.export_gemini_skill_package(
                    ledger_path=missing_ledger,
                    output=target_ref,
                    reference_path=dirty_ref,
                )
            self.assertFalse(os.path.exists(target_ref))

            # 3) Filesystem PermissionError / directory target returns exit 1 (NOT secret exit 2)
            err_dir = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err_dir):
                rc_dir = db.main([
                    "export-gemini-skill",
                    "--ledger", missing_ledger,
                    "--format", "zip",
                    "--output", d,
                ])
            self.assertEqual(rc_dir, 1)

            with mock.patch("builtins.open", side_effect=PermissionError("read-only filesystem")):
                err_ro = io.StringIO()
                with redirect_stdout(io.StringIO()), redirect_stderr(err_ro):
                    rc_ro = db.main([
                        "export-gemini-skill",
                        "--ledger", missing_ledger,
                        "--output", os.path.join(d, "ro.zip"),
                        "--no-references",
                    ])
            self.assertEqual(rc_ro, 1)
            self.assertIn("could not write Gemini skill package", err_ro.getvalue())

    def test_export_non_utf8_cp1252_stdout_safety(self):
        class _StrictCp1252:
            encoding = "cp1252"

            def __init__(self):
                self.parts = []

            def write(self, s):
                s.encode("cp1252", errors="strict")
                self.parts.append(s)
                return len(s)

            def flush(self):
                pass

            def getvalue(self):
                return "".join(self.parts)

        with tempfile.TemporaryDirectory() as d:
            missing_ledger = os.path.join(d, "missing.md")
            s_json = _StrictCp1252()
            with redirect_stdout(s_json):
                rc = db.main([
                    "export-gemini-skill",
                    "--ledger", missing_ledger,
                    "--project", "中文助手 🚀",
                    "--format", "md",
                    "--json",
                ])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(s_json.getvalue())["project"], "中文助手 🚀")

            s_txt = _StrictCp1252()
            with redirect_stdout(s_txt):
                rc2 = db.main([
                    "export-gemini-skill",
                    "--ledger", missing_ledger,
                    "--project", "中文助手 🚀",
                    "--format", "md",
                ])
            self.assertEqual(rc2, 0)
            self.assertIn("name: use-them-all", s_txt.getvalue())

    def test_export_path_validation_extension_conflicts_workspace_md_and_size_guards(self):
        env_secret = "custom-path-secret-token-54321"
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": env_secret}, clear=False):
            missing_ledger = os.path.join(d, "missing.md")
            old_cwd = os.getcwd()
            os.chdir(d)
            try:
                # 1) Empty / whitespace / control-char --output and --workspace exit 1 and create nothing
                for args in (
                    ["export-gemini-skill", "--ledger", missing_ledger, "--output", ""],
                    ["export-gemini-skill", "--ledger", missing_ledger, "--output", "   "],
                    ["export-gemini-skill", "--ledger", missing_ledger, "--output", "bad\x9bpath.zip"],
                    ["export-gemini-skill", "--ledger", missing_ledger, "--workspace", ""],
                    ["export-gemini-skill", "--ledger", missing_ledger, "--workspace", "   "],
                    ["export-gemini-skill", "--ledger", missing_ledger, "--workspace", "bad\x00ws"],
                ):
                    with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                        rc = db.main(args)
                    self.assertEqual(rc, 1, f"Should reject {args!r}")
                self.assertEqual(os.listdir(d), [])

                # 2) Secrets in --output or --workspace exit 2 with zero echo & no files created
                for flag in ("--output", "--workspace"):
                    for sec in ("AIzaSyD-1234567890abcdefghijklmnopqrstuv", env_secret):
                        out_b, err_b = io.StringIO(), io.StringIO()
                        with redirect_stdout(out_b), redirect_stderr(err_b):
                            rc = db.main(["export-gemini-skill", "--ledger", missing_ledger, flag, f"dir-{sec}"])
                        self.assertEqual(rc, 2)
                        self.assertNotIn(sec, out_b.getvalue())
                        self.assertNotIn(sec, err_b.getvalue())
                self.assertEqual(os.listdir(d), [])
            finally:
                os.chdir(old_cwd)

            # 3) Explicit --format conflicting with --output extension exits 1 and writes nothing
            md_target = os.path.join(d, "SKILL.md")
            zip_target = os.path.join(d, "skill.zip")
            for args in (
                ["export-gemini-skill", "--ledger", missing_ledger, "--format", "zip", "--output", md_target],
                ["export-gemini-skill", "--ledger", missing_ledger, "--format", "md", "--output", zip_target],
            ):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(db.main(args), 1)
            self.assertFalse(os.path.exists(md_target))
            self.assertFalse(os.path.exists(zip_target))

            # 4) Non-SKILL.md filename for md and non-.zip filename for zip emit clear warnings
            nonstandard_md = os.path.join(d, "custom.md")
            res_md_warn = db.export_gemini_skill_package(ledger_path=missing_ledger, output=nonstandard_md)
            self.assertTrue(res_md_warn["ok"])
            self.assertEqual(res_md_warn["format"], "md")
            self.assertTrue(any("SKILL.md" in w for w in res_md_warn.get("warnings", [])))

            nonstandard_zip = os.path.join(d, "custom-archive")
            res_zip_warn = db.export_gemini_skill_package(
                ledger_path=missing_ledger, output=nonstandard_zip, include_references=False
            )
            self.assertTrue(res_zip_warn["ok"])
            self.assertEqual(res_zip_warn["format"], "zip")
            self.assertTrue(any(".zip" in w for w in res_zip_warn.get("warnings", [])))

            # 5) --workspace + --format md scopes into <workspace>/.use-them-all/gemini-skill/<skill-name>/SKILL.md
            ws = os.path.join(d, "ws")
            r_a = db.export_gemini_skill_package(ledger_path=missing_ledger, workspace=ws, fmt="md", skill_name="skill-a")
            r_b = db.export_gemini_skill_package(ledger_path=missing_ledger, workspace=ws, fmt="md", skill_name="skill-b")
            self.assertEqual(
                r_a["output"],
                os.path.abspath(os.path.join(ws, ".use-them-all", "gemini-skill", "skill-a", "SKILL.md")),
            )
            self.assertEqual(
                r_b["output"],
                os.path.abspath(os.path.join(ws, ".use-them-all", "gemini-skill", "skill-b", "SKILL.md")),
            )
            self.assertNotEqual(r_a["output"], r_b["output"])
            self.assertNotIn("warnings", r_a)
            self.assertTrue(os.path.isfile(r_a["output"]))
            self.assertTrue(os.path.isfile(r_b["output"]))

            # 6) Empty / whitespace-only reference degrades cleanly with warning and omits link
            empty_ref = os.path.join(d, "empty-ref.md")
            self._write_ledger(empty_ref, "   \r\n\t\n")
            out_empty_ref = os.path.join(d, "empty-ref.zip")
            res_er = db.export_gemini_skill_package(
                ledger_path=missing_ledger, output=out_empty_ref, reference_path=empty_ref
            )
            self.assertTrue(res_er["ok"])
            self.assertEqual(res_er["entries"], ["SKILL.md"])
            self.assertTrue(any("empty" in w for w in res_er.get("warnings", [])))
            with zipfile.ZipFile(out_empty_ref, "r") as zf:
                self.assertNotIn("references/bridge-protocol.md", zf.read("SKILL.md").decode("utf-8"))

            # 7) Oversized reference (>= 10 MB) and oversized SKILL.md body (> 500k chars) rejected cleanly
            big_ref = os.path.join(d, "big-ref.md")
            self._write_ledger(big_ref, "A" * (db.MAX_SKILL_MD_BYTES + 16))
            out_big_ref = os.path.join(d, "big-ref.zip")
            with self.assertRaisesRegex(ValueError, "10 MB"):
                db.export_gemini_skill_package(
                    ledger_path=missing_ledger, output=out_big_ref, reference_path=big_ref
                )
            self.assertFalse(os.path.exists(out_big_ref))

            big_ledger = os.path.join(d, "big-ledger.md")
            row = "| Perk | active | " + ("x" * 1000) + " | how |\n"
            self._write_ledger(
                big_ledger,
                "---\ntier: ultra\nfamily_role: manager\nconfirmed_by_user: true\n---\n"
                "| Perk | Status | Use it for | How |\n|---|---|---|---|\n" + (row * 520),
            )
            with self.assertRaisesRegex(ValueError, "500,000"):
                db.render_gemini_skill_markdown(ledger_path=big_ledger)


if __name__ == "__main__":
    unittest.main()
