"""Tests for detect_signals.py and plugin bundle integrity.

Run: python3 -m unittest discover -s tests -v
"""

import datetime as dt
import http.client
import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, ".."))
SCRIPT = os.path.join(REPO_ROOT, "skills", "use-them-all-perks-onboarding",
                      "scripts", "detect_signals.py")
spec = importlib.util.spec_from_file_location("detect_signals", SCRIPT)
ds = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ds)

ALLOWED_PLUGIN_JSON_KEYS = {
    "name",
    "description",
    "logo",
    "suggestedPrompts",
    "displayName",
    "version",
    "author",
    "homepage",
    "repository",
    "disabled",
}

ALLOWED_GEMINI_EXTENSION_JSON_KEYS = {
    "name",
    "version",
    "description",
    "contextFileName",
    "mcpServers",
    "excludeTools",
    "settings",
    "migratedTo",
}


class LocalAccountTests(unittest.TestCase):
    def test_drive_desktop(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertFalse(ds.probe_drive_desktop(home)["available"])
            cs = os.path.join(home, "Library", "CloudStorage")
            os.makedirs(os.path.join(cs, "GoogleDrive-b@gmail.com"))
            os.makedirs(os.path.join(cs, "GoogleDrive-a@gmail.com"))
            os.makedirs(os.path.join(cs, "GoogleDrive-"))
            os.makedirs(os.path.join(cs, "GoogleDrive-   "))
            with open(os.path.join(cs, "GoogleDrive-not-a-dir.txt"), "w", encoding="utf-8") as f:
                f.write("ignore")
            os.makedirs(os.path.join(cs, "OneDrive-Personal"))
            out = ds.probe_drive_desktop(home)
        self.assertTrue(out["available"])
        self.assertEqual(out["accounts"], ["a@gmail.com", "b@gmail.com"])

    def test_drive_desktop_unreadable_dir(self):
        with tempfile.TemporaryDirectory() as home:
            cs = os.path.join(home, "Library", "CloudStorage")
            os.makedirs(cs)
            with mock.patch.object(ds.os, "listdir", side_effect=PermissionError("denied")):
                out = ds.probe_drive_desktop(home)
        self.assertFalse(out["available"])
        self.assertIn("denied", out["reason"])

    def test_chrome_profiles(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "Local State")
            with open(path, "w", encoding="utf-8") as f:
                json.dump({"profile": {"info_cache": {
                    "Default": {"name": "Me", "user_name": "me@gmail.com"},
                    "Profile 1": {"name": "Guest", "user_name": ""},
                    "Profile 2": "unexpected-non-dict",
                }}}, f)
            out = ds.probe_chrome_profiles(candidates=[path])
            self.assertTrue(out["available"])
            self.assertEqual(len(out["profiles"]), 2)
            self.assertEqual(out["profiles"][0]["account"], "me@gmail.com")
            self.assertIsNone(out["profiles"][1]["account"])

            with open(path, "w", encoding="utf-8") as f:
                f.write("{not json")
            self.assertFalse(ds.probe_chrome_profiles(candidates=[path])["available"])

            with open(path, "w", encoding="utf-8") as f:
                f.write("[]")
            self.assertFalse(ds.probe_chrome_profiles(candidates=[path])["available"])

            # Corrupt first candidate must fall through to subsequent valid candidate.
            good_path = os.path.join(d, "Local State Good")
            with open(good_path, "w", encoding="utf-8") as f:
                json.dump({"profile": {"info_cache": {
                    "Default": {"name": "Fallback", "user_name": "fb@gmail.com"},
                }}}, f)
            out = ds.probe_chrome_profiles(candidates=[path, good_path])
            self.assertTrue(out["available"])
            self.assertEqual(out["profiles"][0]["account"], "fb@gmail.com")

        self.assertFalse(ds.probe_chrome_profiles(candidates=["/nonexistent/x"])["available"])
        self.assertFalse(ds.probe_chrome_profiles(candidates=[])["available"])

    def test_chrome_candidates_windows_explicit_home(self):
        with mock.patch.object(ds.platform, "system", return_value="Windows"), \
                mock.patch.dict(os.environ, {"LOCALAPPDATA": "/real/localappdata"}, clear=True):
            cands_env = ds._chrome_local_state_candidates("/fake/home", use_env=True)
            cands_explicit = ds._chrome_local_state_candidates("/fake/home", use_env=False)
        self.assertTrue(cands_env[0].startswith("/real/localappdata"))
        self.assertTrue(cands_explicit[0].startswith("/fake/home"))

    def test_drive_desktop_cross_platform_unavailable_states(self):
        with tempfile.TemporaryDirectory() as home:
            local_drivefs = os.path.join(home, "AppData", "Local", "Google", "DriveFS")
            with mock.patch.object(ds.platform, "system", return_value="Windows"), \
                    mock.patch.dict(os.environ, {"LOCALAPPDATA": os.path.join(home, "EnvLocal")}, clear=True):
                out_absent = ds.probe_drive_desktop(home)
                os.makedirs(local_drivefs)
                out_present = ds.probe_drive_desktop(home)
                env_drivefs = os.path.join(home, "EnvLocal", "Google", "DriveFS")
                os.makedirs(env_drivefs)
                with mock.patch.dict(os.environ, {
                    "HOME": home,
                    "USERPROFILE": home,
                    "LOCALAPPDATA": os.path.join(home, "EnvLocal"),
                }, clear=True):
                    out_env = ds.probe_drive_desktop()
            self.assertFalse(out_absent["available"])
            self.assertIn("not found on Windows", out_absent["reason"])
            self.assertFalse(out_present["available"])
            self.assertIn(local_drivefs, out_present["reason"])
            self.assertIn("do not expose account emails", out_present["reason"])
            self.assertFalse(out_env["available"])
            self.assertIn(env_drivefs, out_env["reason"])

        with tempfile.TemporaryDirectory() as home:
            with mock.patch.object(ds.platform, "system", return_value="Linux"):
                out_linux = ds.probe_drive_desktop(home)
            self.assertFalse(out_linux["available"])
            self.assertIn("Linux", out_linux["reason"])
            with mock.patch.object(ds.platform, "system", return_value="Darwin"):
                out_mac = ds.probe_drive_desktop(home)
            self.assertFalse(out_mac["available"])
            self.assertIn("CloudStorage", out_mac["reason"])

    def test_chrome_profiles_multi_candidate_bom_and_sanitization(self):
        with tempfile.TemporaryDirectory() as d:
            empty_cand = os.path.join(d, "Local State Empty")
            with open(empty_cand, "w", encoding="utf-8") as f:
                json.dump({"profile": {"info_cache": {}}}, f)

            bom_cand = os.path.join(d, "Local State BOM")
            payload = json.dumps({"profile": {"info_cache": {
                "Default": {"name": 123, "user_name": "   "},
                "Profile 1": {"name": "Work", "user_name": "  work@gmail.com  "},
                "Profile 2": {"name": "NumUser", "user_name": 42},
            }}})
            with open(bom_cand, "wb") as f:
                f.write(b"\xef\xbb\xbf" + payload.encode("utf-8"))

            out = ds.probe_chrome_profiles(candidates=[empty_cand, bom_cand])
        self.assertTrue(out["available"])
        self.assertEqual(out["profiles"], [
            {"directory": "Default", "profile_name": None, "account": None},
            {"directory": "Profile 1", "profile_name": "Work", "account": "work@gmail.com"},
            {"directory": "Profile 2", "profile_name": "NumUser", "account": None},
        ])

    def test_command_argv_and_subprocess_portability(self):
        with mock.patch.object(ds.platform, "system", return_value="Windows"), \
                mock.patch.dict(os.environ, {"COMSPEC": "C:\\Windows\\System32\\cmd.exe"}, clear=True):
            self.assertEqual(
                ds._command_argv("C:\\tools\\gcloud.cmd", "auth", "list"),
                ["C:\\Windows\\System32\\cmd.exe", "/d", "/c", "C:\\tools\\gcloud.cmd", "auth", "list"],
            )
            self.assertEqual(
                ds._command_argv("C:\\tools\\SCRIPT.BAT", "arg"),
                ["C:\\Windows\\System32\\cmd.exe", "/d", "/c", "C:\\tools\\SCRIPT.BAT", "arg"],
            )
            self.assertEqual(
                ds._command_argv("C:\\tools\\tool.exe", "--flag"),
                ["C:\\tools\\tool.exe", "--flag"],
            )
        with mock.patch.object(ds.platform, "system", return_value="Windows"), \
                mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual(
                ds._command_argv("gdrive.cmd", "readonly", "quota"),
                ["cmd.exe", "/d", "/c", "gdrive.cmd", "readonly", "quota"],
            )
        with mock.patch.object(ds.platform, "system", return_value="Linux"):
            self.assertEqual(ds._command_argv("/usr/bin/gcloud.cmd", "auth"), ["/usr/bin/gcloud.cmd", "auth"])

        gcloud_out = json.dumps([
            "not-a-dict",
            {"account": 999, "status": "ACTIVE"},
            {"account": "   ", "status": "ACTIVE"},
            {"account": None, "status": "ACTIVE"},
            {"account": " real@example.com ", "status": "ACTIVE"},
        ])
        with mock.patch.object(ds.platform, "system", return_value="Windows"), \
                mock.patch.dict(os.environ, {"COMSPEC": "cmd.exe"}, clear=True), \
                mock.patch.object(ds.shutil, "which", return_value="C:\\sdk\\gcloud.cmd"), \
                mock.patch.object(ds.subprocess, "run", side_effect=[
                    mock.Mock(returncode=0, stdout=gcloud_out, stderr=""),
                    mock.Mock(returncode=0, stdout="proj-1\n", stderr=""),
                ]) as m_run:
            g_out = ds.probe_gcloud()
        self.assertTrue(g_out["available"])
        self.assertEqual(g_out["accounts"], ["real@example.com"])
        self.assertEqual(g_out["active_account"], "real@example.com")
        self.assertEqual(m_run.call_count, 2)
        for call in m_run.call_args_list:
            self.assertEqual(call.args[0][:3], ["cmd.exe", "/d", "/c"])
            self.assertIs(call.kwargs.get("stdin"), subprocess.DEVNULL)

        with mock.patch.object(ds.platform, "system", return_value="Windows"), \
                mock.patch.dict(os.environ, {"COMSPEC": "cmd.exe"}, clear=True), \
                mock.patch.object(ds.shutil, "which", return_value="C:\\bin\\gdrive.cmd"), \
                mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                    returncode=0, stdout="Used: 1 GB\nLimit: 100 GB\n", stderr="",
                )) as m_qrun:
            q_out = ds.probe_drive_quota()
        self.assertTrue(q_out["available"])
        self.assertEqual(m_qrun.call_args.args[0], ["cmd.exe", "/d", "/c", "C:\\bin\\gdrive.cmd", "readonly", "quota"])
        self.assertIs(m_qrun.call_args.kwargs.get("stdin"), subprocess.DEVNULL)

    def test_gcloud_absent(self):
        with mock.patch.object(ds.shutil, "which", return_value=None):
            self.assertFalse(ds.probe_gcloud()["available"])

    def test_gcloud_success_and_unset_project(self):
        auth_out = json.dumps([
            {"account": "a@example.com", "status": "ACTIVE"},
            {"account": "b@example.com", "status": ""},
        ])
        calls = [
            mock.Mock(returncode=0, stdout=auth_out, stderr=""),
            mock.Mock(returncode=0, stdout="my-gcp-project\n", stderr=""),
        ]
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gcloud"), \
                mock.patch.object(ds.subprocess, "run", side_effect=calls):
            out = ds.probe_gcloud()
        self.assertTrue(out["available"])
        self.assertEqual(out["accounts"], ["a@example.com", "b@example.com"])
        self.assertEqual(out["active_account"], "a@example.com")
        self.assertEqual(out["project"], "my-gcp-project")

        calls_unset = [
            mock.Mock(returncode=0, stdout="[]", stderr=""),
            mock.Mock(returncode=0, stdout="(unset)\n", stderr=""),
        ]
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gcloud"), \
                mock.patch.object(ds.subprocess, "run", side_effect=calls_unset):
            out = ds.probe_gcloud()
        self.assertTrue(out["available"])
        self.assertIsNone(out["active_account"])
        self.assertIsNone(out["project"])

    def test_gcloud_failure_and_bad_json(self):
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gcloud"), \
                mock.patch.object(ds.subprocess, "run",
                                  return_value=mock.Mock(returncode=1, stdout="", stderr="broken")):
            out = ds.probe_gcloud()
        self.assertFalse(out["available"])
        self.assertIn("broken", out["reason"])

        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gcloud"), \
                mock.patch.object(ds.subprocess, "run",
                                  return_value=mock.Mock(returncode=0, stdout="{}", stderr="")):
            out = ds.probe_gcloud()
        self.assertFalse(out["available"])

        # Timeout on secondary `config get-value project` preserves auth list accounts.
        auth_out = json.dumps([{"account": "a@example.com", "status": "ACTIVE"}])
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gcloud"), \
                mock.patch.object(
                    ds.subprocess, "run",
                    side_effect=[
                        mock.Mock(returncode=0, stdout=auth_out, stderr=""),
                        ds.subprocess.TimeoutExpired(["gcloud"], 15.0),
                    ],
                ):
            out = ds.probe_gcloud()
        self.assertTrue(out["available"])
        self.assertEqual(out["active_account"], "a@example.com")
        self.assertIsNone(out["project"])


class PerkSignalTests(unittest.TestCase):
    def test_api_key_never_leaks(self):
        secret = "AIzaSyTOTALLY-SECRET-VALUE"
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": secret}, clear=True), \
                mock.patch.object(ds, "_api_key_status",
                                  return_value={"http_status": 200, "valid": True}) as m:
            out = ds.probe_gemini_api_key(check=True)
        m.assert_called_once_with(secret, 10.0)
        self.assertEqual(out["env_vars_present"], ["GEMINI_API_KEY"])
        self.assertTrue(out["check"]["valid"])
        self.assertEqual(out["check"]["env_var"], "GEMINI_API_KEY")
        self.assertNotIn(secret, json.dumps(out))

    def test_api_key_whitespace_and_absent_no_network(self):
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "   "}, clear=True), \
                mock.patch.object(ds, "_api_key_status") as m:
            out = ds.probe_gemini_api_key(check=True)
        m.assert_not_called()
        self.assertEqual(out["env_vars_present"], [])

    def test_api_key_status_responses(self):
        fake_resp = mock.MagicMock()
        fake_resp.status = 200
        fake_resp.__enter__.return_value = fake_resp
        with mock.patch.object(ds.urllib.request, "urlopen", return_value=fake_resp):
            self.assertEqual(ds._api_key_status("k", 1.0), {"http_status": 200, "valid": True})

        http_err = urllib.error.HTTPError(ds.GEMINI_MODELS_URL, 403, "Forbidden", {}, None)
        with mock.patch.object(ds.urllib.request, "urlopen", side_effect=http_err):
            self.assertEqual(ds._api_key_status("k", 1.0), {"http_status": 403, "valid": False})

        with mock.patch.object(ds.urllib.request, "urlopen",
                               side_effect=urllib.error.URLError("dns failed")):
            out = ds._api_key_status("k", 1.0)
        self.assertIsNone(out["valid"])
        self.assertIn("dns failed", out["error"])

        with mock.patch.object(ds.urllib.request, "urlopen",
                               side_effect=http.client.RemoteDisconnected("closed")):
            out = ds._api_key_status("k", 1.0)
        self.assertIsNone(out["valid"])
        self.assertIn("unreachable", out["error"])

    def test_api_key_malformed_never_crashes_or_leaks(self):
        for bad_secret in ("AIzaSecret\nline2", "AIzaSecret\rX-Evil: 1", "“AIzaSmartQuotes”", "AIza with space"):
            with mock.patch.object(ds.urllib.request, "urlopen") as m_open:
                out = ds._api_key_status(bad_secret, 1.0)
            m_open.assert_not_called()
            self.assertFalse(out["valid"])
            self.assertIsNone(out["http_status"])
            self.assertNotIn("AIza", json.dumps(out))

    def test_api_key_multiple_env_vars_fallthrough_and_unreachable_stop(self):
        env = {
            "GOOGLE_API_KEY": "maps-only-key",
            "GOOGLE_GENAI_API_KEY": "good-gemini-key",
        }
        responses = [
            {"http_status": 403, "valid": False},
            {"http_status": 200, "valid": True},
        ]
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(ds, "_api_key_status", side_effect=responses) as m:
            out = ds.probe_gemini_api_key(check=True)
        self.assertEqual(m.call_count, 2)
        self.assertTrue(out["check"]["valid"])
        self.assertEqual(out["check"]["env_var"], "GOOGLE_GENAI_API_KEY")
        self.assertEqual(len(out["checks"]), 2)

        # Unreachable network stops early without retrying remaining env vars.
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(ds, "_api_key_status",
                                  return_value={"http_status": None, "valid": None, "error": "unreachable"}) as m:
            out = ds.probe_gemini_api_key(check=True)
        self.assertEqual(m.call_count, 1)
        self.assertIsNone(out["check"]["valid"])

    def test_parse_gdrive_quota(self):
        out = ds.parse_gdrive_quota("Used:  46.1 GB\nLimit: 20480.0 GB\nTrash: 49.1 KB\n")
        self.assertEqual(out["limit_gb"], 20480.0)
        self.assertEqual(out["used"], "46.1 GB")
        self.assertEqual(out["trash"], "49.1 KB")
        self.assertEqual(ds.parse_gdrive_quota("Limit: 2 TB")["limit_gb"], 2048.0)
        self.assertEqual(ds.parse_gdrive_quota("Limit: 2 GiB")["limit_gb"], 2.0)
        self.assertEqual(ds.parse_gdrive_quota("Limit: 2 GiB")["limit"], "2 GiB")
        self.assertEqual(ds.parse_gdrive_quota("Limit: 15 gb")["limit_gb"], 15.0)
        self.assertEqual(ds.parse_gdrive_quota("Limit: 20,480.0 GB")["limit_gb"], 20480.0)
        unlim = ds.parse_gdrive_quota("Used: 10 GB\nLimit: Unlimited\n")
        self.assertTrue(unlim.get("unlimited"))
        self.assertEqual(unlim.get("limit"), "Unlimited")
        self.assertNotIn("limit_gb", ds.parse_gdrive_quota("Limit: 10 iB"))
        self.assertNotIn("limit_gb", ds.parse_gdrive_quota("Limit: . GB"))
        self.assertNotIn("limit_gb", ds.parse_gdrive_quota("Not logged in"))
        self.assertNotIn("limit_gb", ds.parse_gdrive_quota(""))

    def _fake_exe(self, d, body, py_body=None):
        if os.name == "nt":
            py_path = os.path.join(d, "gdrive_fake.py")
            with open(py_path, "w", encoding="utf-8") as f:
                f.write(py_body)
            p = os.path.join(d, "gdrive.cmd")
            with open(p, "w", encoding="utf-8", newline="\r\n") as f:
                f.write(f'@echo off\r\n"{sys.executable}" "{py_path}" %*\r\n')
            return p
        p = os.path.join(d, "gdrive")
        with open(p, "w", encoding="utf-8") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
        return p

    def test_drive_quota_with_fake_cli(self):
        with tempfile.TemporaryDirectory() as d:
            exe = self._fake_exe(
                d,
                'echo "Used: 1 GB"; echo "Limit: 2048 GB"\n',
                'print("Used: 1 GB")\nprint("Limit: 2048 GB")\n',
            )
            with mock.patch.object(ds.shutil, "which", return_value=exe):
                out = ds.probe_drive_quota()
            self.assertTrue(out["available"])
            self.assertEqual(out["limit_gb"], 2048.0)

            exe = self._fake_exe(
                d,
                'echo "Used: 1 GB"; echo "Limit: Unlimited"\n',
                'print("Used: 1 GB")\nprint("Limit: Unlimited")\n',
            )
            with mock.patch.object(ds.shutil, "which", return_value=exe):
                out = ds.probe_drive_quota()
            self.assertTrue(out["available"])
            self.assertTrue(out["unlimited"])

            exe = self._fake_exe(
                d,
                'echo "needs authentication" >&2; exit 1\n',
                'import sys\nsys.stderr.write("needs authentication\\n")\nsys.exit(1)\n',
            )
            with mock.patch.object(ds.shutil, "which", return_value=exe):
                out = ds.probe_drive_quota()
            self.assertFalse(out["available"])
            self.assertTrue(out["auth_required"])
            self.assertFalse(out["rate_limited"])
            self.assertIn("needs authentication", out["reason"])

            exe = self._fake_exe(
                d,
                'printf "\\377\\376Limit: 2048 GB\\n"\n',
                'import sys\nsys.stdout.buffer.write(b"\\xff\\xfeLimit: 2048 GB\\n")\n',
            )
            with mock.patch.object(ds.shutil, "which", return_value=exe):
                out = ds.probe_drive_quota()
            self.assertFalse(out["available"])  # non-UTF-8 prefix breaks ^Limit line without crashing
        with mock.patch.object(ds.shutil, "which", return_value=None):
            self.assertFalse(ds.probe_drive_quota()["available"])

    def test_drive_quota_distinguishes_rate_limit_403_from_auth_and_retries_once(self):
        rate_err = (
            "googleapi: Error 403: Quota exceeded for quota metric 'Queries' and limit "
            "'Queries per minute' of service 'drive.googleapis.com', RATE_LIMIT_EXCEEDED"
        )
        # 1) Transient 403 RATE_LIMIT_EXCEEDED retries once and succeeds on second attempt.
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gdrive"), \
                mock.patch.object(ds.time, "sleep") as m_sleep, \
                mock.patch.object(ds.subprocess, "run", side_effect=[
                    mock.Mock(returncode=1, stdout="", stderr=rate_err),
                    mock.Mock(returncode=0, stdout="Used: 12.3 GB\nLimit: 20480.0 GB\n", stderr=""),
                ]) as m_run:
            out_recovered = ds.probe_drive_quota(retry_delay=0.25)
        self.assertTrue(out_recovered["available"])
        self.assertEqual(out_recovered["limit_gb"], 20480.0)
        self.assertEqual(m_run.call_count, 2)
        m_sleep.assert_called_once_with(0.25)

        # 2) Persistent 403 RATE_LIMIT_EXCEEDED marks rate_limited=True, auth_required=False, and warns against re-auth.
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gdrive"), \
                mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                    returncode=1, stdout="", stderr=rate_err,
                )) as m_run2:
            out_rl = ds.probe_drive_quota(retry_delay=0)
        self.assertFalse(out_rl["available"])
        self.assertTrue(out_rl["rate_limited"])
        self.assertFalse(out_rl["auth_required"])
        self.assertIn("not a sign-in failure", out_rl["reason"])
        self.assertEqual(m_run2.call_count, 2)

        # 3) Scope/permission 403 is neither rate_limited nor auth_required (and does not retry),
        # and accidental tokens in CLI stderr are redacted.
        leaked_tok = "ya29.a0AfH6SMBx1234567890abcdef"
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gdrive"), \
                mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                    returncode=1,
                    stdout="",
                    stderr=f"googleapi: Error 403: Insufficient Permission, insufficientPermissions ({leaked_tok})",
                )) as m_run3:
            out_perm = ds.probe_drive_quota(retry_delay=0)
        self.assertFalse(out_perm["available"])
        self.assertFalse(out_perm["rate_limited"])
        self.assertFalse(out_perm["auth_required"])
        self.assertEqual(m_run3.call_count, 1)
        self.assertNotIn(leaked_tok, json.dumps(out_perm))

    def test_gmail_cli_probe(self):
        with mock.patch.object(ds.shutil, "which", return_value="/usr/local/bin/gmail"):
            self.assertEqual(ds.probe_gmail_cli(), {"available": True})
        with mock.patch.object(ds.shutil, "which", return_value=None):
            out = ds.probe_gmail_cli()
        self.assertFalse(out["available"])
        self.assertIn("gmail CLI not on PATH", out["reason"])

    def test_gmail_signals_success_account_env_windows_cmd_truncation_and_redaction(self):
        env_secret = "custom-gmail-env-secret-987654"
        inline_secret = "AIzaSyD-1234567890abcdefghijklmnopqrstuv"
        gh_secret = "ghp_1234567890abcdefghijklmnopqrstuvwx"
        long_output = f"Receipt: Google AI Pro {inline_secret} {gh_secret} {env_secret} " + ("x" * 2500)

        with mock.patch.object(ds.platform, "system", return_value="Windows"), \
                mock.patch.dict(os.environ, {"COMSPEC": "cmd.exe", "GEMINI_API_KEY": env_secret}, clear=True), \
                mock.patch.object(ds.shutil, "which", return_value="C:\\bin\\gmail.cmd"), \
                mock.patch.object(ds.subprocess, "run", side_effect=[
                    mock.Mock(returncode=0, stdout=long_output, stderr=""),
                    mock.Mock(returncode=0, stdout="Family notice: sharing Google One", stderr=""),
                    mock.Mock(returncode=0, stdout="", stderr=""),
                ]) as m_run:
            out = ds.probe_gmail_signals(account="sub@gmail.com", retry_delay=0, max_results=99)
            self.assertNotIn("AGY_ACCOUNT", os.environ)

        self.assertTrue(out["available"])
        self.assertEqual(out["account"], "sub@gmail.com")
        self.assertFalse(out["rate_limited"])
        self.assertFalse(out["auth_required"])
        self.assertFalse(out["scope_error"])
        self.assertEqual(set(out["queries"].keys()), {"plan_billing", "family_group", "perks_activation"})
        self.assertTrue(out["queries"]["plan_billing"]["truncated"])
        self.assertIn("...[truncated]", out["queries"]["plan_billing"]["output"])
        self.assertEqual(out["queries"]["perks_activation"]["output"], "")

        dumped = json.dumps(out)
        self.assertNotIn(env_secret, dumped)
        self.assertNotIn(inline_secret, dumped)
        self.assertNotIn(gh_secret, dumped)
        self.assertIn("<redacted>", dumped)

        self.assertEqual(m_run.call_count, 3)
        banned_flags = {"--max_results", "--limit", "-n", "-l"}
        cmd_hazards = set('"%&|<>^!')
        for call in m_run.call_args_list:
            argv = call.args[0]
            self.assertEqual(argv[:6], ["cmd.exe", "/d", "/c", "C:\\bin\\gmail.cmd", "readonly", "search"])
            query = argv[6]
            self.assertFalse(query.startswith("-"))
            self.assertFalse(any(ch in cmd_hazards for ch in query), f"Windows cmd hazard in {query!r}")
            self.assertEqual(argv[7:9], ["--max", "10"])  # clamped max_results=99 -> 10
            self.assertTrue(banned_flags.isdisjoint(set(argv)))
            self.assertIs(call.kwargs.get("stdin"), subprocess.DEVNULL)
            self.assertEqual(call.kwargs["env"].get("AGY_ACCOUNT"), "sub@gmail.com")

    def test_gmail_signals_rate_limit_retry_partial_auth_and_scope_errors(self):
        rate_err = (
            "googleapi: Error 403: Quota exceeded for quota metric 'Queries' and limit "
            "'Queries per minute' of service 'gmail.googleapis.com', RATE_LIMIT_EXCEEDED"
        )
        # 1) Transient 403 RATE_LIMIT_EXCEEDED on query 1 retries once and succeeds across all 3 queries.
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                mock.patch.object(ds.time, "sleep") as m_sleep, \
                mock.patch.object(ds.subprocess, "run", side_effect=[
                    mock.Mock(returncode=1, stdout="", stderr=rate_err),
                    mock.Mock(returncode=0, stdout="Receipt 1", stderr=""),
                    mock.Mock(returncode=0, stdout="Family 1", stderr=""),
                    mock.Mock(returncode=0, stdout="Dev 1", stderr=""),
                ]) as m_run:
            out_ok = ds.probe_gmail_signals(retry_delay=0.2)
        self.assertTrue(out_ok["available"])
        self.assertFalse(out_ok["rate_limited"])
        self.assertEqual(m_run.call_count, 4)
        m_sleep.assert_called_once_with(0.2)

        # 2) Persistent 403 RATE_LIMIT_EXCEEDED on query 1 short-circuits without running remaining queries.
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                    returncode=1, stdout="", stderr=rate_err,
                )) as m_rl:
            out_rl = ds.probe_gmail_signals(retry_delay=0)
        self.assertFalse(out_rl["available"])
        self.assertTrue(out_rl["rate_limited"])
        self.assertFalse(out_rl["auth_required"])
        self.assertFalse(out_rl["scope_error"])
        self.assertIn("not a sign-in failure", out_rl["reason"])
        self.assertEqual(m_rl.call_count, 2)  # 1 initial + 1 retry

        # 3) Partial success: query 1 succeeds, query 2 hits persistent rate limit -> preserves query 1.
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                mock.patch.object(ds.subprocess, "run", side_effect=[
                    mock.Mock(returncode=0, stdout="Google AI Ultra receipt", stderr=""),
                    mock.Mock(returncode=1, stdout="", stderr=rate_err),
                    mock.Mock(returncode=1, stdout="", stderr=rate_err),
                ]) as m_part:
            out_part = ds.probe_gmail_signals(retry_delay=0)
        self.assertTrue(out_part["available"])
        self.assertTrue(out_part["partial"])
        self.assertTrue(out_part["rate_limited"])
        self.assertIn("plan_billing", out_part["queries"])
        self.assertNotIn("family_group", out_part["queries"])
        self.assertEqual(m_part.call_count, 3)

        # 4) Auth errors short-circuit without retrying and warn against running `gmail auth login`.
        for auth_msg in ("needs authentication", "no credentials found: run gmail auth login"):
            with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                    mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                        returncode=1, stdout="", stderr=auth_msg,
                    )) as m_auth:
                out_auth = ds.probe_gmail_signals(retry_delay=0)
            self.assertFalse(out_auth["available"])
            self.assertTrue(out_auth["auth_required"])
            self.assertFalse(out_auth["rate_limited"])
            self.assertFalse(out_auth["scope_error"])
            self.assertIn("do not run `gmail auth login`", out_auth["reason"])
            self.assertEqual(m_auth.call_count, 1)

        # 5) 403 insufficient authentication scopes is scope_error=True, auth_required=False, no retry, redacts tokens.
        leaked = "ya29.a0AfH6SMBx1234567890abcdef"
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                    returncode=1,
                    stdout="",
                    stderr=f"Error 403: Request had insufficient authentication scopes ({leaked})",
                )) as m_scope:
            out_scope = ds.probe_gmail_signals(retry_delay=0)
        self.assertFalse(out_scope["available"])
        self.assertTrue(out_scope["scope_error"])
        self.assertFalse(out_scope["auth_required"])
        self.assertFalse(out_scope["rate_limited"])
        self.assertEqual(m_scope.call_count, 1)
        self.assertNotIn(leaked, json.dumps(out_scope))

        # 6) Missing CLI and invalid account ID fail cleanly without invoking subprocess.
        with mock.patch.object(ds.shutil, "which", return_value=None):
            self.assertFalse(ds.probe_gmail_signals()["available"])
        with mock.patch.object(ds.subprocess, "run") as m_bad:
            out_bad = ds.probe_gmail_signals(account="bad\naccount")
        self.assertFalse(out_bad["available"])
        m_bad.assert_not_called()

        # 7) Subprocess timeout on query 2 preserves query 1 partial output; timeout on query 1 fails cleanly.
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                mock.patch.object(ds.subprocess, "run", side_effect=[
                    mock.Mock(returncode=0, stdout="Billing hit", stderr=""),
                    ds.subprocess.TimeoutExpired(["gmail"], 30.0),
                ]):
            out_to_part = ds.probe_gmail_signals(retry_delay=0, max_results="not-an-int")
        self.assertTrue(out_to_part["available"])
        self.assertTrue(out_to_part["partial"])
        self.assertIn("plan_billing", out_to_part["queries"])
        self.assertNotIn("family_group", out_to_part["queries"])

        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                mock.patch.object(ds.subprocess, "run", side_effect=ds.subprocess.TimeoutExpired(["gmail"], 30.0)):
            out_to_fail = ds.probe_gmail_signals(retry_delay=0)
        self.assertFalse(out_to_fail["available"])
        self.assertFalse(out_to_fail["auth_required"])
        self.assertFalse(out_to_fail["rate_limited"])

        # 8) End-to-end fake gmail CLI executable verifies real subprocess args, AGY_ACCOUNT, and stdin=DEVNULL.
        with tempfile.TemporaryDirectory() as d:
            fake_gmail = self._fake_exe(
                d,
                'echo "ACCT=$AGY_ACCOUNT ARGS=$*"\n',
                'import os, sys\nprint(f"ACCT={os.environ.get(\'AGY_ACCOUNT\', \'\')} ARGS={\' \'.join(sys.argv[1:])}")\n',
            )
            with mock.patch.object(ds.shutil, "which", return_value=fake_gmail):
                out_e2e = ds.probe_gmail_signals(account="acct-slug", retry_delay=0, max_results=3)
        self.assertTrue(out_e2e["available"])
        self.assertEqual(out_e2e["account"], "acct-slug")
        self.assertIn("ACCT=acct-slug", out_e2e["queries"]["plan_billing"]["output"])
        self.assertIn("--max 3", out_e2e["queries"]["plan_billing"]["output"])

    def test_error_snippets_redact_secrets_straddling_300_char_boundary(self):
        api_secret = "AIzaSyD-BoundaryLeakTest1234567890abcdef"
        env_secret = "custom-boundary-env-secret-987654321"
        oauth_secret = "ya29.a0BoundaryToken1234567890abcdef"
        pad = "x" * 280

        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": env_secret}, clear=True):
            # 1) probe_gmail_signals error snippet straddling 300-char boundary
            with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                    mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                        returncode=1, stdout="", stderr=f"{pad} {api_secret} {env_secret}",
                    )):
                out_gmail = ds.probe_gmail_signals(retry_delay=0)
            self.assertFalse(out_gmail["available"])
            self.assertNotIn("AIzaSyD", out_gmail["reason"])
            self.assertNotIn("custom-boundary", out_gmail["reason"])
            self.assertIn("<redacted>", out_gmail["reason"])

            # 2) probe_drive_quota error snippet straddling 300-char boundary
            with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gdrive"), \
                    mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                        returncode=1, stdout="", stderr=f"{pad} {oauth_secret}",
                    )):
                out_drive = ds.probe_drive_quota(retry_delay=0)
            self.assertFalse(out_drive["available"])
            self.assertNotIn("ya29.a0Boundary", out_drive["reason"])
            self.assertIn("<redacted>", out_drive["reason"])

            # 3) probe_gcloud error snippet straddling 300-char boundary
            with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gcloud"), \
                    mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                        returncode=1, stdout="", stderr=f"{pad} {api_secret}",
                    )):
                out_gcloud = ds.probe_gcloud()
            self.assertFalse(out_gcloud["available"])
            self.assertNotIn("AIzaSyD", out_gcloud["reason"])
            self.assertIn("<redacted>", out_gcloud["reason"])

    def test_gmail_signals_windows_spaced_cmd_path_inherited_agy_account_and_bool_max(self):
        spaced_cmd = "C:\\Users\\Jane Doe\\.gemini\\gmail.cmd"
        with mock.patch.object(ds.platform, "system", return_value="Windows"), \
                mock.patch.dict(os.environ, {"COMSPEC": "cmd.exe", "AGY_ACCOUNT": "inherited@gmail.com"}, clear=True), \
                mock.patch.object(ds.shutil, "which", return_value=spaced_cmd), \
                mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                    returncode=0, stdout="ok", stderr="",
                )) as m_run:
            out = ds.probe_gmail_signals(account=None, retry_delay=0, max_results=True)

        self.assertTrue(out["available"])
        self.assertEqual(out["account"], "inherited@gmail.com")
        self.assertEqual(m_run.call_count, 3)
        for call in m_run.call_args_list:
            argv = call.args[0]
            self.assertEqual(argv[:5], ["cmd.exe", "/d", "/c", "call", spaced_cmd])
            # cmd.exe /c remainder must start with `call` (not `"`) so quotes are preserved.
            cmdline = subprocess.list2cmdline(argv)
            after_c = cmdline.split("/c ", 1)[1]
            self.assertTrue(after_c.startswith("call "), cmdline)
            self.assertEqual(argv[-2:], ["--max", "5"])  # bool True falls back to default 5

        # Inherited AGY_ACCOUNT containing a secret must never be echoed into output["account"].
        secret_acct = "AIzaSyD-1234567890abcdefghijklmnopqrstuv"
        with mock.patch.dict(os.environ, {"AGY_ACCOUNT": secret_acct}, clear=True), \
                mock.patch.object(ds.shutil, "which", return_value=None):
            out_sec = ds.probe_gmail_signals(account=None, retry_delay=0)
        self.assertFalse(out_sec["available"])
        self.assertIsNone(out_sec["account"])
        self.assertNotIn(secret_acct, json.dumps(out_sec))

    def test_gmail_signals_rate_limit_variants_scope_precedence_policy_and_exit0_errors(self):
        # 1) Real Gmail API rate-limit wording variants trigger retry and rate_limited=True.
        for rl_msg in (
            "googleapi: Error 403: User-rate limit exceeded. Retry after 2026-12-22T05:00:00Z",
            "googleapi: Error 403: Quota exceeded for quota group 'default' of service 'gmail.googleapis.com'",
            "RESOURCE_EXHAUSTED: Rate limit exceeded",
        ):
            with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                    mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                        returncode=1, stdout="", stderr=rl_msg,
                    )) as m_rl:
                out_rl = ds.probe_gmail_signals(retry_delay=0)
            self.assertFalse(out_rl["available"], rl_msg)
            self.assertTrue(out_rl["rate_limited"], rl_msg)
            self.assertFalse(out_rl["auth_required"], rl_msg)
            self.assertEqual(m_rl.call_count, 2, rl_msg)

        # 2) Scope error takes precedence even if message also mentions `gmail auth login`,
        #    and Antigravity security policy block classifies as scope_error=True (never auth_required).
        for scope_msg in (
            "Error 403: Request had insufficient authentication scopes (do not run gmail auth login)",
            "Command violates the current security policy: gmail.read({\"id\":\"*\"})",
        ):
            with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                    mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                        returncode=1, stdout="", stderr=scope_msg,
                    )) as m_sc:
                out_sc = ds.probe_gmail_signals(retry_delay=0)
            self.assertFalse(out_sc["available"], scope_msg)
            self.assertTrue(out_sc["scope_error"], scope_msg)
            self.assertFalse(out_sc["auth_required"], scope_msg)
            self.assertEqual(m_sc.call_count, 1, scope_msg)

        # 3) Exit code 0 with empty stdout + stderr auth/rate-limit/scope error is caught, not ignored.
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                    returncode=0, stdout="", stderr="Error: needs authentication",
                )) as m_z_auth:
            out_z_auth = ds.probe_gmail_signals(retry_delay=0)
        self.assertFalse(out_z_auth["available"])
        self.assertTrue(out_z_auth["auth_required"])
        self.assertEqual(m_z_auth.call_count, 1)

        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                mock.patch.object(ds.subprocess, "run", side_effect=[
                    mock.Mock(returncode=0, stdout="", stderr="Error 403: User-rate limit exceeded"),
                    mock.Mock(returncode=0, stdout="Receipt match", stderr=""),
                    mock.Mock(returncode=0, stdout="", stderr=""),
                    mock.Mock(returncode=0, stdout="", stderr=""),
                ]) as m_z_rl:
            out_z_rl = ds.probe_gmail_signals(retry_delay=0)
        self.assertTrue(out_z_rl["available"])
        self.assertEqual(m_z_rl.call_count, 4)

        # 4) Exit code 0 with bare auth prompt on stdout is caught as auth_required=True,
        #    while a real email search result mentioning "needs authentication" is NOT false-positived.
        for bare_stdout in (
            "needs authentication\nClick Sign in on the plugin card.",
            "no credentials found: run gmail auth login",
        ):
            with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                    mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                        returncode=0, stdout=bare_stdout, stderr="",
                    )):
                out_bare = ds.probe_gmail_signals(retry_delay=0)
            self.assertFalse(out_bare["available"], bare_stdout)
            self.assertTrue(out_bare["auth_required"], bare_stdout)

        real_email_hit = "18f3a9bc12de4567  2026-12-01  Google One  Subject: Account needs authentication check"
        with mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"), \
                mock.patch.object(ds.subprocess, "run", return_value=mock.Mock(
                    returncode=0, stdout=real_email_hit, stderr="",
                )):
            out_real = ds.probe_gmail_signals(retry_delay=0)
        self.assertTrue(out_real["available"])
        self.assertFalse(out_real["auth_required"])
        self.assertIn("18f3a9bc12de4567", out_real["queries"]["plan_billing"]["output"])

    def test_api_key_transient_http_429_and_503(self):
        secret = "AIzaSy-TRANSIENT-SECRET"
        for code, msg in ((429, "Too Many Requests"), (503, "Service Unavailable")):
            fp = mock.Mock()
            http_err = urllib.error.HTTPError(ds.GEMINI_MODELS_URL, code, msg, {}, fp)
            with mock.patch.object(ds.urllib.request, "urlopen", side_effect=http_err):
                out = ds._api_key_status(secret, 1.0)
            fp.close.assert_called_once()
            self.assertEqual(out["http_status"], code)
            self.assertIsNone(out["valid"])
            self.assertIn(f"transient HTTP {code}", out["error"])
            self.assertNotIn(secret, json.dumps(out))

        env = {"GOOGLE_API_KEY": secret, "GOOGLE_GENAI_API_KEY": "AIzaSy-BACKUP-KEY"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(ds.urllib.request, "urlopen",
                                  side_effect=urllib.error.HTTPError(ds.GEMINI_MODELS_URL, 429, "Rate Limit", {}, None)) as m_open:
            probe_out = ds.probe_gemini_api_key(check=True)
        m_open.assert_called_once()
        self.assertIsNone(probe_out["check"]["valid"])
        self.assertEqual(probe_out["check"]["http_status"], 429)
        self.assertNotIn(secret, json.dumps(probe_out))
        self.assertNotIn("AIzaSy-BACKUP-KEY", json.dumps(probe_out))

    def test_mcp_reports_names_only(self):
        with tempfile.TemporaryDirectory() as home:
            cfg_dir = os.path.join(home, ".gemini", "config")
            os.makedirs(cfg_dir)
            with open(os.path.join(cfg_dir, "mcp_config.json"), "w", encoding="utf-8") as f:
                json.dump({"mcpServers": {
                    "colab-mcp": {"command": "x", "env": {"TOKEN": "s3cr3t"}},
                    "disabled-colab": {"command": "y", "disabled": True},
                    "other": {}}}, f)
            out = ds.probe_mcp(home)
        self.assertTrue(out["colab_mcp_configured"])
        self.assertNotIn("disabled-colab", json.dumps(out))
        self.assertNotIn("s3cr3t", json.dumps(out))

    def test_mcp_scans_plugin_configs_and_skips_disabled(self):
        with tempfile.TemporaryDirectory() as home:
            pdir = os.path.join(home, ".gemini", "config", "plugins", "my-colab")
            os.makedirs(pdir)
            with open(os.path.join(pdir, "mcp_config.json"), "w", encoding="utf-8") as f:
                json.dump({"mcpServers": {
                    "colab_runner": {"command": "z", "env": {"SECRET": "topsecret"}},
                }}, f)
            out = ds.probe_mcp(home)
            self.assertTrue(out["colab_mcp_configured"])
            self.assertNotIn("topsecret", json.dumps(out))

            with open(os.path.join(pdir, "mcp_config.json"), "w", encoding="utf-8") as f:
                json.dump({"mcpServers": {
                    "colab_runner": {"command": "z", "disabled": True},
                }}, f)
            out = ds.probe_mcp(home)
            self.assertFalse(out["colab_mcp_configured"])

    def test_mcp_missing_or_bad(self):
        with tempfile.TemporaryDirectory() as home:
            out = ds.probe_mcp(home)
            self.assertFalse(out["colab_mcp_configured"])
            cfg_dir = os.path.join(home, ".gemini", "antigravity")
            os.makedirs(cfg_dir)
            cfg_path = os.path.join(cfg_dir, "mcp_config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write("garbage")
            self.assertEqual(ds.probe_mcp(home)["configs"], {})
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write("[]")
            self.assertEqual(ds.probe_mcp(home)["configs"], {})

    def test_plugins_probe(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertFalse(ds.probe_plugins(home)["available"])
            root = os.path.join(home, ".gemini", "config", "plugins")
            os.makedirs(os.path.join(root, "gdrive"))
            os.makedirs(os.path.join(root, "use-them-all"))
            with open(os.path.join(root, "stray-file.txt"), "w", encoding="utf-8") as f:
                f.write("ignore me")
            out = ds.probe_plugins(home)
            self.assertTrue(out["available"])
            self.assertEqual(out["installed"], ["gdrive", "use-them-all"])
            self.assertTrue(out["gdrive_plugin"])
            self.assertFalse(out["gmail_plugin"])

            # Marketplace numeric directory ID resolves name via plugin.json (including JSONC).
            mkt = os.path.join(root, "-1870732469773246571")
            os.makedirs(mkt)
            with open(os.path.join(mkt, "plugin.json"), "w", encoding="utf-8") as f:
                f.write('// comment\n{"name": "gmail", "author": {"name": "Someone",},}\n')
            out = ds.probe_plugins(home)
            self.assertTrue(out["gmail_plugin"])
            self.assertIn("gmail", out["installed"])

            # Missing top-level name falls back to directory name (never author.name).
            anon = os.path.join(root, "custom-dir")
            os.makedirs(anon)
            with open(os.path.join(anon, "plugin.json"), "w", encoding="utf-8") as f:
                f.write('{"author": {"name": "NotPluginName"}}\n')
            out = ds.probe_plugins(home)
            self.assertIn("custom-dir", out["installed"])
            self.assertNotIn("NotPluginName", out["installed"])

            with mock.patch.object(ds.os, "listdir", side_effect=PermissionError("no")):
                self.assertFalse(ds.probe_plugins(home)["available"])

    def test_plugins_and_mcp_disabled_bom_plugin_mcp_json_and_app_data_dir(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as app_data:
            plugins_root = os.path.join(home, ".gemini", "config", "plugins")
            disabled_dir = os.path.join(plugins_root, "gdrive")
            enabled_dir = os.path.join(plugins_root, "my-plugin")
            bom_jsonc_dir = os.path.join(plugins_root, "bom-plugin")
            os.makedirs(disabled_dir)
            os.makedirs(enabled_dir)
            os.makedirs(bom_jsonc_dir)

            # Disabled plugin is excluded from both probe_plugins and probe_mcp.
            with open(os.path.join(disabled_dir, "plugin.json"), "wb") as f:
                f.write(b'\xef\xbb\xbf{"name": "gdrive", "disabled": true}')
            with open(os.path.join(disabled_dir, "mcp.json"), "w", encoding="utf-8") as f:
                json.dump({"mcpServers": {"colab-disabled-plugin": {"command": "x"}}}, f)

            # Enabled plugin with mcp.json (with BOM) and disabled server entry + secret env.
            with open(os.path.join(enabled_dir, "plugin.json"), "w", encoding="utf-8") as f:
                json.dump({"name": "my-plugin", "disabled": False}, f)
            with open(os.path.join(enabled_dir, "mcp.json"), "wb") as f:
                f.write(b"\xef\xbb\xbf" + json.dumps({"mcpServers": {
                    "active-server": {"command": "run", "env": {"API_TOKEN": "very-secret-val"}},
                    "disabled-colab": {"command": "run", "disabled": True},
                }}).encode("utf-8"))

            # BOM + JSONC plugin.json parses cleanly.
            with open(os.path.join(bom_jsonc_dir, "plugin.json"), "wb") as f:
                f.write(b'\xef\xbb\xbf// bom comment\n{"name": "bom-jsonc",}\n')

            plugins_out = ds.probe_plugins(home)
            self.assertTrue(plugins_out["available"])
            self.assertEqual(plugins_out["installed"], ["bom-jsonc", "my-plugin"])
            self.assertFalse(plugins_out["gdrive_plugin"])

            mcp_explicit = ds.probe_mcp(home)
            self.assertFalse(mcp_explicit["colab_mcp_configured"])
            explicit_dump = json.dumps(mcp_explicit)
            self.assertIn("active-server", explicit_dump)
            self.assertNotIn("disabled-colab", explicit_dump)
            self.assertNotIn("colab-disabled-plugin", explicit_dump)
            self.assertNotIn("very-secret-val", explicit_dump)

            # ANTIGRAVITY_APP_DATA_DIR is respected when home=None, ignored when home is explicit.
            with open(os.path.join(app_data, "mcp_config.json"), "w", encoding="utf-8") as f:
                json.dump({"mcpServers": {
                    "colab-app": {"command": "c", "env": {"KEY": "hidden-env-secret"}},
                }}, f)
            with mock.patch.dict(os.environ, {
                "HOME": home,
                "USERPROFILE": home,
                "ANTIGRAVITY_APP_DATA_DIR": app_data,
            }, clear=True):
                mcp_explicit_ignored = ds.probe_mcp(home)
                self.assertFalse(mcp_explicit_ignored["colab_mcp_configured"])
                mcp_env_used = ds.probe_mcp()
            self.assertTrue(mcp_env_used["colab_mcp_configured"])
            self.assertIn(os.path.join(app_data, "mcp_config.json"), mcp_env_used["configs"])
            self.assertNotIn("hidden-env-secret", json.dumps(mcp_env_used))

    def test_mcp_scans_gemini_cli_settings_and_extensions_respecting_exclusions_and_disablement(self):
        with tempfile.TemporaryDirectory() as home:
            gemini_dir = os.path.join(home, ".gemini")
            os.makedirs(gemini_dir)
            settings_path = os.path.join(gemini_dir, "settings.json")

            # 1) Plain Gemini CLI settings.json without mcpServers does not clutter configs
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump({"theme": "Default"}, f)
            out_plain = ds.probe_mcp(home)
            self.assertEqual(out_plain["configs"], {})
            self.assertFalse(out_plain["colab_mcp_configured"])

            # 2) settings.json with colab-mcp + secret env + mcp.excluded
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump({
                    "mcpServers": {
                        "colab-mcp": {"command": "uvx", "env": {"API_SECRET": "gcli-super-secret"}},
                        "excluded-colab": {"command": "uvx"},
                    },
                    "mcp": {"excluded": ["excluded-colab"]},
                }, f)
            out_gcli = ds.probe_mcp(home)
            self.assertTrue(out_gcli["colab_mcp_configured"])
            self.assertEqual(out_gcli["configs"][settings_path], ["colab-mcp"])
            self.assertNotIn("gcli-super-secret", json.dumps(out_gcli))

            # Excluding colab-mcp removes it from configured state
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump({
                    "mcpServers": {"colab-mcp": {"command": "uvx"}},
                    "mcp": {"excluded": ["colab-mcp"]},
                }, f)
            out_excl = ds.probe_mcp(home)
            self.assertFalse(out_excl["colab_mcp_configured"])
            self.assertEqual(out_excl["configs"][settings_path], [])

            # 3) ~/.gemini/extensions/*/gemini-extension.json with mcpServers & enablement overrides
            os.remove(settings_path)
            ext_root = os.path.join(gemini_dir, "extensions")
            ext_no_mcp = os.path.join(ext_root, "use-them-all")
            ext_colab = os.path.join(ext_root, "colab-ext")
            os.makedirs(ext_no_mcp)
            os.makedirs(ext_colab)
            with open(os.path.join(ext_no_mcp, "gemini-extension.json"), "w", encoding="utf-8") as f:
                json.dump({"name": "use-them-all", "version": "0.4.0"}, f)
            ext_colab_manifest = os.path.join(ext_colab, "gemini-extension.json")
            with open(ext_colab_manifest, "w", encoding="utf-8") as f:
                json.dump({
                    "name": "colab-ext",
                    "version": "1.0.0",
                    "mcpServers": {
                        "colab-remote": {"command": "uvx", "env": {"TOKEN": "ext-secret-value"}},
                    },
                }, f)

            out_ext = ds.probe_mcp(home)
            self.assertTrue(out_ext["colab_mcp_configured"])
            self.assertEqual(list(out_ext["configs"].keys()), [ext_colab_manifest])
            self.assertEqual(out_ext["configs"][ext_colab_manifest], ["colab-remote"])
            self.assertNotIn("ext-secret-value", json.dumps(out_ext))

            # Workspace-only disablement does NOT suppress user-scope detection
            home_posix = os.path.abspath(home).replace("\\", "/").rstrip("/")
            enablement_path = os.path.join(ext_root, "extension-enablement.json")
            with open(enablement_path, "w", encoding="utf-8") as f:
                json.dump({"colab-ext": {"overrides": [f"!{home_posix}/some-project/*"]}}, f)
            self.assertTrue(ds.probe_mcp(home)["colab_mcp_configured"])

            # User-scope disablement (!<home>/*) excludes the disabled extension's MCP servers
            with open(enablement_path, "w", encoding="utf-8") as f:
                json.dump({"colab-ext": {"overrides": [f"!{home_posix}/*"]}}, f)
            out_disabled = ds.probe_mcp(home)
            self.assertFalse(out_disabled["colab_mcp_configured"])
            self.assertEqual(out_disabled["configs"], {})

            # Re-enabling at user scope (<home>/* after !<home>/*) restores detection
            with open(enablement_path, "w", encoding="utf-8") as f:
                json.dump({"colab-ext": {"overrides": [f"!{home_posix}/*", f"{home_posix}/*"]}}, f)
            self.assertTrue(ds.probe_mcp(home)["colab_mcp_configured"])


class LedgerTests(unittest.TestCase):
    def test_states(self):
        today = dt.date(2026, 12, 20)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "ledger.md")
            self.assertEqual(ds.probe_ledger(p, today),
                             {"path": p, "exists": False, "stale": True})
            for next_check, stale in (("2027-01-19", False), ("2026-12-20", True),
                                      ("2026-01-01", True)):
                with open(p, "w", encoding="utf-8") as f:
                    f.write("---\nchecked: 2026-12-01\nnext_check: %s\n---\n" % next_check)
                self.assertEqual(ds.probe_ledger(p, today)["stale"], stale, next_check)
            with open(p, "w", encoding="utf-8") as f:
                f.write("no front matter\n")
            self.assertTrue(ds.probe_ledger(p, today)["stale"])
            with open(p, "w", encoding="utf-8") as f:
                f.write("next_check: 2026-13-45\n")
            self.assertTrue(ds.probe_ledger(p, today)["stale"])
            for bad in ("next_check: 2027-01-199\n", "next_check: 2027-01-19-bogus\n",
                        "next_check: 2027-01-19foo\n"):
                with open(p, "w", encoding="utf-8") as f:
                    f.write(bad)
                out = ds.probe_ledger(p, today)
                self.assertIsNone(out["next_check"], repr(bad))
                self.assertTrue(out["stale"], repr(bad))

            # Invalid UTF-8 bytes in ledger must report stale/error instead of crashing.
            with open(p, "wb") as f:
                f.write(b"\xff\xfe\x80not-utf8")
            out = ds.probe_ledger(p, today)
            self.assertTrue(out["exists"])
            self.assertTrue(out["stale"])
            self.assertIn("error", out)

    def test_next_check_formats_agents_write(self):
        # A fresh ledger must not read as stale just because of YAML quoting
        # or indentation, or onboarding would rerun on every heavy task.
        today = dt.date(2026, 12, 20)
        fresh = [
            'next_check: "2027-01-19"\n',
            "next_check: '2027-01-19'\n",
            "  next_check: 2027-01-19\n",
            "- next_check: 2027-01-19\n",
            "next_check:2027-01-19\r\n",
            "\ufeffnext_check: 2027-01-19   # checked + 30 days\n",
            "next_check: 2027-01-19T00:00:00Z\n",
        ]
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "ledger.md")
            for body in fresh:
                with open(p, "w", encoding="utf-8", newline="") as f:
                    f.write("---\n" + body + "---\n")
                out = ds.probe_ledger(p, today)
                self.assertEqual(out["next_check"], "2027-01-19", repr(body))
                self.assertFalse(out["stale"], repr(body))
            with open(p, "w", encoding="utf-8") as f:
                f.write("previous_next_check: 2027-01-19\n")
            self.assertTrue(ds.probe_ledger(p, today)["stale"])

    def test_legacy_ledger_fallback_and_precedence(self):
        today = dt.date(2026, 12, 20)
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}, clear=True):
            legacy_path = os.path.join(home, ".gemini", "google-ai-pilot", "perks-ledger.md")
            canonical_path = os.path.join(home, ".gemini", "use-them-all", "perks-ledger.md")
            os.makedirs(os.path.dirname(legacy_path))
            with open(legacy_path, "w", encoding="utf-8") as f:
                f.write("---\nnext_check: 2027-01-19\n---\n")

            # 1) Default path falls back seamlessly to legacy ledger when canonical is absent.
            out_legacy = ds.probe_ledger(ds.DEFAULT_LEDGER, today)
            self.assertTrue(out_legacy["exists"])
            self.assertFalse(out_legacy["stale"])
            self.assertTrue(out_legacy["legacy_fallback"])
            self.assertEqual(os.path.normpath(out_legacy["path"]), os.path.normpath(legacy_path))
            self.assertEqual(os.path.normpath(out_legacy["canonical_path"]), os.path.normpath(canonical_path))

            # 1b) Symlink-resolved canonical path (e.g. /private/var vs /var on macOS) also falls back cleanly.
            out_real = ds.probe_ledger(os.path.realpath(canonical_path), today)
            self.assertTrue(out_real["exists"])
            self.assertTrue(out_real["legacy_fallback"])
            self.assertEqual(os.path.realpath(out_real["path"]), os.path.realpath(legacy_path))

            # 2) Explicit custom path NEVER falls back to legacy ledger.
            custom_missing = os.path.join(home, "custom-missing.md")
            out_custom = ds.probe_ledger(custom_missing, today)
            self.assertFalse(out_custom["exists"])
            self.assertNotIn("legacy_fallback", out_custom)

            # 3) Canonical ledger takes precedence when both exist.
            os.makedirs(os.path.dirname(canonical_path))
            with open(canonical_path, "w", encoding="utf-8") as f:
                f.write("---\nnext_check: 2027-02-01\n---\n")
            out_primary = ds.probe_ledger(ds.DEFAULT_LEDGER, today)
            self.assertTrue(out_primary["exists"])
            self.assertFalse(out_primary["stale"])
            self.assertEqual(out_primary["next_check"], "2027-02-01")
            self.assertNotIn("legacy_fallback", out_primary)
            self.assertEqual(os.path.normpath(out_primary["path"]), os.path.normpath(canonical_path))


class MainTests(unittest.TestCase):
    def test_main_outputs_json_without_secrets_or_undocumented_rpc(self):
        secret = "AIzaSy-MAIN-SECRET"
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home, "GEMINI_API_KEY": secret,
                                             "ANTIGRAVITY_LS_ADDRESS": "127.0.0.1:9",
                                             "ANTIGRAVITY_CSRF_TOKEN": "csrf-secret"},
                                clear=True), \
                mock.patch.object(ds.shutil, "which", return_value=None):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = ds.main(["--ledger", os.path.join(home, "l.md")])
        self.assertEqual(rc, 0)
        text = buf.getvalue()
        data = json.loads(text)
        self.assertNotIn("antigravity_account", data)
        self.assertEqual(data["gemini_api_key"]["env_vars_present"], ["GEMINI_API_KEY"])
        self.assertFalse(data["ledger"]["exists"])
        self.assertNotIn(secret, text)
        self.assertNotIn("csrf-secret", text)

    def test_main_no_drive_skips_gdrive_probe(self):
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}, clear=True), \
                mock.patch.object(ds, "probe_drive_quota") as m_quota, \
                mock.patch.object(ds.shutil, "which", return_value=None):
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = ds.main(["--no-drive", "--ledger", os.path.join(home, "l.md")])
        self.assertEqual(rc, 0)
        m_quota.assert_not_called()
        data = json.loads(buf.getvalue())
        self.assertFalse(data["drive_quota"]["available"])
        self.assertIn("--no-drive", data["drive_quota"]["reason"])

    def test_main_non_utf8_stdout_safety(self):
        class _StrictCp1252Stream:
            encoding = "cp1252"

            def __init__(self):
                self._chunks = []

            def write(self, s):
                s.encode("cp1252", errors="strict")
                self._chunks.append(s)
                return len(s)

            def flush(self):
                pass

            def getvalue(self):
                return "".join(self._chunks)

        class _UnreconfigurableCp1252Stream(_StrictCp1252Stream):
            def reconfigure(self, **_kwargs):
                raise OSError("cannot reconfigure")

        non_ascii_name = "测试用户 🚀"
        chrome_payload = {"available": True, "profiles": [
            {"directory": "Default", "profile_name": non_ascii_name, "account": "u@gmail.com"},
        ]}
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}, clear=True), \
                mock.patch.object(ds, "probe_chrome_profiles", return_value=chrome_payload), \
                mock.patch.object(ds.shutil, "which", return_value=None):
            # 1) Non-UTF-8 stream without .reconfigure falls back to ensure_ascii=True.
            s1 = _StrictCp1252Stream()
            with redirect_stdout(s1):
                self.assertEqual(ds.main(["--no-drive", "--ledger", os.path.join(home, "l.md")]), 0)
            self.assertEqual(json.loads(s1.getvalue())["chrome_profiles"]["profiles"][0]["profile_name"], non_ascii_name)

            # 2) Non-UTF-8 stream whose .reconfigure fails still falls back safely.
            s2 = _UnreconfigurableCp1252Stream()
            with redirect_stdout(s2):
                self.assertEqual(ds.main(["--no-drive", "--ledger", os.path.join(home, "l.md")]), 0)
            self.assertEqual(json.loads(s2.getvalue())["chrome_profiles"]["profiles"][0]["profile_name"], non_ascii_name)

            # 3) TextIOWrapper(cp1252) with working .reconfigure switches to UTF-8.
            raw = io.BytesIO()
            s3 = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
            with redirect_stdout(s3):
                self.assertEqual(ds.main(["--no-drive", "--ledger", os.path.join(home, "l.md")]), 0)
            s3.flush()
            decoded = raw.getvalue().decode("utf-8")
            self.assertIn(non_ascii_name, decoded)
            self.assertEqual(json.loads(decoded)["chrome_profiles"]["profiles"][0]["profile_name"], non_ascii_name)

            # 4) StringIO (encoding is None) preserves ensure_ascii=False.
            s4 = io.StringIO()
            with redirect_stdout(s4):
                self.assertEqual(ds.main(["--no-drive", "--ledger", os.path.join(home, "l.md")]), 0)
            self.assertIn(non_ascii_name, s4.getvalue())
            self.assertEqual(json.loads(s4.getvalue())["chrome_profiles"]["profiles"][0]["profile_name"], non_ascii_name)

    def test_main_check_gmail_and_account_validation(self):
        env_secret = "custom-main-gmail-secret-123456"
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home, "GEMINI_API_KEY": env_secret}, clear=True):
            ledger = os.path.join(home, "l.md")

            # 1) Default main() does NOT run probe_gmail_signals (only zero-network gmail_cli).
            with mock.patch.object(ds, "probe_gmail_signals") as m_gsig, \
                    mock.patch.object(ds.shutil, "which", return_value=None):
                buf = io.StringIO()
                with redirect_stdout(buf):
                    rc = ds.main(["--no-drive", "--ledger", ledger])
            self.assertEqual(rc, 0)
            m_gsig.assert_not_called()
            data = json.loads(buf.getvalue())
            self.assertIn("gmail_cli", data)
            self.assertFalse(data["gmail_cli"]["available"])
            self.assertNotIn("gmail_signals", data)

            # 2) --check-gmail with valid --gmail-account (email or non-email slug) invokes probe_gmail_signals.
            fake_gmail = {"available": True, "account": "work_acct", "queries": {}}
            with mock.patch.object(ds, "probe_gmail_signals", return_value=fake_gmail) as m_gsig2, \
                    mock.patch.object(ds.shutil, "which", return_value="/usr/bin/gmail"):
                buf2 = io.StringIO()
                with redirect_stdout(buf2):
                    rc2 = ds.main(["--no-drive", "--check-gmail", "--gmail-account", "work_acct", "--ledger", ledger])
            self.assertEqual(rc2, 0)
            m_gsig2.assert_called_once_with(account="work_acct")
            data2 = json.loads(buf2.getvalue())
            self.assertTrue(data2["gmail_cli"]["available"])
            self.assertEqual(data2["gmail_signals"], fake_gmail)

            # 3) --gmail-account without --check-gmail exits 1 cleanly.
            err_req = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err_req):
                rc_req = ds.main(["--no-drive", "--gmail-account", "u@gmail.com", "--ledger", ledger])
            self.assertEqual(rc_req, 1)
            self.assertIn("--check-gmail", err_req.getvalue())

            # 4) Malformed --gmail-account exits 1 without probing.
            for bad_acct in ("", "   ", "u@gmail.com\nX=1", "--flag", "has space", "c1\x9besc"):
                with mock.patch.object(ds, "probe_gmail_signals") as m_bad, \
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    rc_bad = ds.main(["--no-drive", "--check-gmail", f"--gmail-account={bad_acct}", "--ledger", ledger])
                self.assertEqual(rc_bad, 1, f"Should reject {bad_acct!r}")
                m_bad.assert_not_called()

            # 5) Secret in --gmail-account exits 2 with zero echo.
            for sec in ("AIzaSyD-1234567890abcdefghijklmnopqrstuv", env_secret):
                out_s, err_s = io.StringIO(), io.StringIO()
                with mock.patch.object(ds, "probe_gmail_signals") as m_sec, \
                        redirect_stdout(out_s), redirect_stderr(err_s):
                    rc_sec = ds.main(["--no-drive", "--check-gmail", "--gmail-account", sec, "--ledger", ledger])
                self.assertEqual(rc_sec, 2)
                m_sec.assert_not_called()
                self.assertNotIn(sec, out_s.getvalue())
                self.assertNotIn(sec, err_s.getvalue())


class SimulationTests(unittest.TestCase):
    def _args(self, ledger, check_api_key=False, no_drive=False):
        return mock.Mock(ledger=ledger, check_api_key=check_api_key, no_drive=no_drive)

    def test_degraded_environments_without_optional_tools(self):
        for system in ("Windows", "Linux", "Darwin"):
            with tempfile.TemporaryDirectory() as home, \
                    mock.patch.object(ds.platform, "system", return_value=system), \
                    mock.patch.dict(os.environ, {
                        "HOME": home,
                        "USERPROFILE": home,
                        "LOCALAPPDATA": os.path.join(home, "AppData", "Local"),
                    }, clear=True), \
                    mock.patch.object(ds.shutil, "which", return_value=None):
                out = ds.collect(self._args(os.path.join(home, "missing-ledger.md")))
            self.assertEqual(out["os"], system)
            self.assertFalse(out["drive_desktop"]["available"])
            self.assertFalse(out["chrome_profiles"]["available"])
            self.assertFalse(out["gcloud"]["available"])
            self.assertEqual(out["gemini_api_key"]["env_vars_present"], [])
            self.assertFalse(out["drive_quota"]["available"])
            self.assertTrue(out["mcp"]["available"])
            self.assertEqual(out["mcp"]["configs"], {})
            self.assertFalse(out["mcp"]["colab_mcp_configured"])
            self.assertFalse(out["plugins"]["available"])
            self.assertEqual(out["ledger"], {
                "path": os.path.join(home, "missing-ledger.md"),
                "exists": False,
                "stale": True,
            })

    def test_windows_drivefs_and_chrome_profiles_simulation(self):
        with tempfile.TemporaryDirectory() as home:
            local = os.path.join(home, "AppData", "Local")
            os.makedirs(os.path.join(local, "Google", "DriveFS"))
            chrome_dir = os.path.join(local, "Google", "Chrome", "User Data")
            os.makedirs(chrome_dir)
            with open(os.path.join(chrome_dir, "Local State"), "w", encoding="utf-8") as f:
                json.dump({"profile": {"info_cache": {
                    "Default": {"name": "Personal", "user_name": "p@gmail.com"},
                    "Profile 1": {"name": "Work", "user_name": "w@gmail.com"},
                }}}, f)
            with mock.patch.object(ds.platform, "system", return_value="Windows"), \
                    mock.patch.dict(os.environ, {
                        "HOME": home,
                        "USERPROFILE": home,
                        "LOCALAPPDATA": local,
                    }, clear=True), \
                    mock.patch.object(ds.shutil, "which", return_value=None):
                out = ds.collect(self._args(os.path.join(home, "ledger.md"), no_drive=True))
        self.assertEqual(out["os"], "Windows")
        self.assertFalse(out["drive_desktop"]["available"])
        self.assertIn("DriveFS", out["drive_desktop"]["reason"])
        self.assertTrue(out["chrome_profiles"]["available"])
        self.assertEqual([p["account"] for p in out["chrome_profiles"]["profiles"]],
                         ["p@gmail.com", "w@gmail.com"])

    def test_multi_account_corrupt_configs_and_ledger_lifecycle(self):
        secret = "AIzaSy-SIMULATION-SECRET"
        mcp_secret = "mcp-env-secret-value"
        today = dt.date.today()
        stale_day = (today - dt.timedelta(days=1)).isoformat()
        fresh_day = (today + dt.timedelta(days=30)).isoformat()

        with tempfile.TemporaryDirectory() as home:
            # Multi-account Drive Desktop (macOS layout).
            for acct in ("alpha@gmail.com", "beta@gmail.com"):
                os.makedirs(os.path.join(home, "Library", "CloudStorage", f"GoogleDrive-{acct}"))

            # Corrupt Chrome Local State on Linux primary + valid Chromium secondary.
            chrome_bad = os.path.join(home, ".config", "google-chrome", "Local State")
            chromium_good = os.path.join(home, ".config", "chromium", "Local State")
            os.makedirs(os.path.dirname(chrome_bad))
            os.makedirs(os.path.dirname(chromium_good))
            with open(chrome_bad, "w", encoding="utf-8") as f:
                f.write("{corrupt")
            with open(chromium_good, "w", encoding="utf-8") as f:
                json.dump({"profile": {"info_cache": {
                    "Default": {"name": "One", "user_name": "alpha@gmail.com"},
                    "Profile 1": {"name": "Two", "user_name": "beta@gmail.com"},
                }}}, f)

            # Corrupt ~/.gemini/config/mcp_config.json + valid plugin mcp.json with secret env.
            cfg_dir = os.path.join(home, ".gemini", "config")
            os.makedirs(cfg_dir)
            with open(os.path.join(cfg_dir, "mcp_config.json"), "w", encoding="utf-8") as f:
                f.write("{bad-json")
            pdir = os.path.join(cfg_dir, "plugins", "colab-helper")
            os.makedirs(pdir)
            with open(os.path.join(pdir, "mcp.json"), "w", encoding="utf-8") as f:
                json.dump({"mcpServers": {
                    "colab-mcp": {"command": "py", "env": {"TOKEN": mcp_secret}},
                }}, f)

            ledger_path = os.path.join(home, "perks-ledger.md")
            env = {"HOME": home, "USERPROFILE": home, "GEMINI_API_KEY": secret}
            with mock.patch.object(ds.platform, "system", return_value="Linux"), \
                    mock.patch.dict(os.environ, env, clear=True), \
                    mock.patch.object(ds.shutil, "which", return_value=None):
                out_missing = ds.collect(self._args(ledger_path))

                with open(ledger_path, "w", encoding="utf-8") as f:
                    f.write(f"---\nnext_check: {stale_day}\n---\n")
                out_stale = ds.collect(self._args(ledger_path))

                with open(ledger_path, "w", encoding="utf-8") as f:
                    f.write(f"---\nnext_check: {fresh_day}\n---\n")
                out_fresh = ds.collect(self._args(ledger_path))

        for res in (out_missing, out_stale, out_fresh):
            dumped = json.dumps(res)
            self.assertNotIn(secret, dumped)
            self.assertNotIn(mcp_secret, dumped)
            self.assertEqual(res["drive_desktop"]["accounts"], ["alpha@gmail.com", "beta@gmail.com"])
            self.assertTrue(res["chrome_profiles"]["available"])
            self.assertEqual(len(res["chrome_profiles"]["profiles"]), 2)
            self.assertTrue(res["mcp"]["colab_mcp_configured"])

        self.assertEqual(out_missing["ledger"], {"path": ledger_path, "exists": False, "stale": True})
        self.assertTrue(out_stale["ledger"]["exists"])
        self.assertTrue(out_stale["ledger"]["stale"])
        self.assertTrue(out_fresh["ledger"]["exists"])
        self.assertFalse(out_fresh["ledger"]["stale"])


class PluginBundleTests(unittest.TestCase):
    def test_plugin_json_only_uses_supported_top_level_fields(self):
        manifest_path = os.path.join(REPO_ROOT, "plugin.json")
        with open(manifest_path, "r", encoding="utf-8") as f:
            manifest = json.load(f)
        unknown = set(manifest.keys()) - ALLOWED_PLUGIN_JSON_KEYS
        self.assertEqual(unknown, set(), f"Unsupported plugin.json fields: {sorted(unknown)}")
        self.assertEqual(manifest.get("name"), "use-them-all")
        self.assertEqual(manifest.get("displayName"), "Use Them All")
        homepage = manifest.get("homepage")
        if homepage is not None:
            self.assertTrue(isinstance(homepage, str) and homepage.startswith("https://"))
        repo = manifest.get("repository")
        if repo is not None:
            if isinstance(repo, str):
                self.assertTrue(repo.startswith("https://"))
            else:
                self.assertIsInstance(repo, dict)
                self.assertTrue(isinstance(repo.get("url"), str) and repo["url"].startswith("https://"))
        prompts = manifest.get("suggestedPrompts") or []
        self.assertLessEqual(len(prompts), 3)
        self.assertTrue(all(isinstance(p, str) and p.strip() for p in prompts))

    def test_rule_has_no_frontmatter_and_fits_limit(self):
        rule_path = os.path.join(REPO_ROOT, "rules", "AGENTS.md")
        with open(rule_path, "rb") as f:
            raw = f.read()
        self.assertLess(len(raw), 24000)
        text = raw.decode("utf-8")
        self.assertFalse(text.lstrip().startswith("---"),
                         "Plugin rules/AGENTS.md should be plain markdown without frontmatter")

    def test_no_undocumented_ls_rpc_probing_in_repo(self):
        forbidden_tokens = ("GetUserStatus", "ANTIGRAVITY_LS_ADDRESS",
                            "ANTIGRAVITY_CSRF_TOKEN", "LanguageServerService")
        for root, dirs, files in os.walk(REPO_ROOT):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".use-them-all", "tests")]
            for fname in files:
                if fname == ".DS_Store":
                    continue
                path = os.path.join(root, fname)
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()
                for token in forbidden_tokens:
                    self.assertNotIn(token, content, f"Forbidden token {token!r} in {path}")

    def test_license_is_clean_utf8_lf(self):
        with open(os.path.join(REPO_ROOT, "LICENSE"), "rb") as f:
            raw = f.read()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "LICENSE should not have UTF-8 BOM")
        self.assertNotIn(b"\r", raw, "LICENSE should use LF line endings")
        self.assertTrue(raw.endswith(b"\n"), "LICENSE should end with newline")

    def test_skill_frontmatter_and_references_exist(self):
        skill_dir = os.path.join(REPO_ROOT, "skills", "use-them-all-perks-onboarding")
        skill_md = os.path.join(skill_dir, "SKILL.md")
        with open(skill_md, "r", encoding="utf-8") as f:
            text = f.read()
        self.assertTrue(text.startswith("---\n"), "SKILL.md must start with YAML frontmatter")
        end_idx = text.find("\n---\n", 4)
        self.assertGreater(end_idx, 0, "SKILL.md frontmatter must have closing --- delimiter")
        fm = text[4:end_idx]
        self.assertRegex(fm, r"(?m)^name:\s*use-them-all-perks-onboarding\s*$")
        self.assertRegex(fm, r"(?m)^description:\s*\S+")

        for rel in ("references/perks-catalog.md", "references/ledger-template.md"):
            ref_path = os.path.join(skill_dir, rel)
            self.assertTrue(os.path.isfile(ref_path), f"Missing reference file: {ref_path}")
            with open(ref_path, "r", encoding="utf-8") as f:
                self.assertTrue(f.read().strip(), f"Empty reference file: {ref_path}")

    def test_no_placeholder_repo_urls_or_github_username_in_repo(self):
        placeholders = (
            "[your-github-" + "username]",
            "<this " + "repo URL>",
            "<this " + "repo>",
        )
        for root, dirs, files in os.walk(REPO_ROOT):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".use-them-all")]
            for fname in files:
                if fname == ".DS_Store":
                    continue
                path = os.path.join(root, fname)
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()
                for placeholder in placeholders:
                    self.assertNotIn(placeholder, content, f"Placeholder {placeholder!r} found in {path}")

    def test_readme_documents_exact_api_key_env_vars(self):
        with open(os.path.join(REPO_ROOT, "README.md"), "r", encoding="utf-8") as f:
            readme = f.read()
        self.assertEqual(
            ds.API_KEY_ENV_VARS,
            ("GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_API_KEY"),
        )
        for var in ds.API_KEY_ENV_VARS:
            self.assertIn(var, readme, f"README.md missing API key env var {var}")
        self.assertNotIn("GOOGLE_GENERATIVE_AI_API_KEY", readme)

    def test_gemini_extension_json_matches_schema_and_plugin_manifest(self):
        ext_path = os.path.join(REPO_ROOT, "gemini-extension.json")
        self.assertTrue(os.path.isfile(ext_path), "Missing root gemini-extension.json")
        with open(ext_path, "rb") as f:
            raw = f.read()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), "gemini-extension.json should not have UTF-8 BOM")
        self.assertNotIn(b"\r", raw, "gemini-extension.json should use LF line endings")
        self.assertTrue(raw.endswith(b"\n"), "gemini-extension.json should end with newline")

        ext = json.loads(raw.decode("utf-8"))
        with open(os.path.join(REPO_ROOT, "plugin.json"), "r", encoding="utf-8") as f:
            plugin = json.load(f)

        unknown = set(ext.keys()) - ALLOWED_GEMINI_EXTENSION_JSON_KEYS
        self.assertEqual(unknown, set(), f"Unsupported gemini-extension.json fields: {sorted(unknown)}")
        self.assertEqual(ext.get("name"), plugin.get("name"))
        self.assertEqual(ext.get("name"), "use-them-all")
        self.assertRegex(ext["name"], r"\A[a-z0-9]+(?:-[a-z0-9]+)*\Z")
        self.assertTrue(str(plugin.get("homepage", "")).rstrip("/").endswith("/" + ext["name"]))
        repo_field = plugin.get("repository")
        repo_url = repo_field if isinstance(repo_field, str) else (repo_field.get("url", "") if isinstance(repo_field, dict) else "")
        self.assertTrue(
            repo_url.rstrip("/").endswith("/" + ext["name"])
            or repo_url.rstrip("/").endswith("/" + ext["name"] + ".git"),
            f"plugin.json repository URL {repo_url!r} should match extension name {ext['name']!r}",
        )
        self.assertEqual(ext.get("version"), plugin.get("version"))
        self.assertRegex(ext["version"], r"\A\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?\Z")
        self.assertTrue(isinstance(ext.get("description"), str) and ext["description"].strip())

        ctx = ext.get("contextFileName")
        self.assertIsInstance(ctx, str)
        self.assertFalse(os.path.isabs(ctx), "contextFileName must be relative")
        self.assertNotIn("..", ctx.replace("\\", "/").split("/"))
        ctx_full = os.path.abspath(os.path.join(REPO_ROOT, ctx))
        self.assertEqual(os.path.commonpath([REPO_ROOT, ctx_full]), REPO_ROOT)
        self.assertTrue(os.path.isfile(ctx_full), f"contextFileName target missing: {ctx_full}")
        self.assertGreater(os.path.getsize(ctx_full), 0)

        # Verify all bundled skills comply with Agent Skills / Gemini CLI limits
        skills_root = os.path.join(REPO_ROOT, "skills")
        for sname in sorted(os.listdir(skills_root)):
            sdir = os.path.join(skills_root, sname)
            if not os.path.isdir(sdir):
                continue
            self.assertLessEqual(len(sname), 64)
            self.assertRegex(sname, r"\A[a-z0-9]+(?:-[a-z0-9]+)*\Z")
            with open(os.path.join(sdir, "SKILL.md"), "r", encoding="utf-8") as f:
                text = f.read()
            end_idx = text.find("\n---\n", 4)
            self.assertGreater(end_idx, 0)
            fm = text[4:end_idx]
            desc_match = re.search(r"(?ms)^description:\s*(.+?)(?:^\w[\w-]*:|\Z)", fm)
            self.assertIsNotNone(desc_match, f"Missing description in {sname}/SKILL.md")
            desc_clean = " ".join(
                ln.strip() for ln in desc_match.group(1).splitlines()
                if ln.strip() and ln.strip() not in (">", ">-", "|", "|-")
            )
            self.assertTrue(desc_clean)
            self.assertLessEqual(len(desc_clean), 1024, f"Description > 1024 chars in {sname}/SKILL.md")


if __name__ == "__main__":
    unittest.main()
