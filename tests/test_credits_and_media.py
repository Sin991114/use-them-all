"""Tests for skills/use-them-all-credits-and-media/scripts/credits_and_media.py.

All tests use isolated temporary directories and never touch ~/.gemini.
"""

import datetime as dt
import http.client
import importlib.util
import io
import json
import os
import subprocess
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, ".."))
SCRIPT = os.path.join(
    REPO_ROOT, "skills", "use-them-all-credits-and-media", "scripts", "credits_and_media.py"
)
spec = importlib.util.spec_from_file_location("credits_and_media", SCRIPT)
cam = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cam)


class ReadinessAndCreditBoundaryTests(unittest.TestCase):
    def _write_file(self, path, content, binary=False):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        mode = "wb" if binary else "w"
        kwargs = {} if binary else {"encoding": "utf-8"}
        with open(path, mode, **kwargs) as f:
            f.write(content)
        return path

    def test_ultra_ledger_distinguishes_ai_studio_credits_gcp_credits_flow_and_chrome_profile(self):
        today = dt.date(2026, 12, 20)
        with tempfile.TemporaryDirectory() as d:
            ledger_path = self._write_file(
                os.path.join(d, "perks-ledger.md"),
                "---\n"
                "schema: use-them-all/ledger/v1\n"
                "checked: 2026-12-20\n"
                "next_check: 2027-01-19\n"
                "subscription_account: sub_owner@gmail.com\n"
                "tier: ultra\n"
                "family_role: manager\n"
                "confirmed_by_user: true\n"
                "---\n\n"
                "## Use these instead of local or paid resources\n"
                "| Perk | Status | Use it for | How |\n"
                "|---|---|---|---|\n"
                "| Colab paid tier | active (1,000 CU) | GPU, ML | Colab |\n"
                "| Gemini API credits | active ($40/mo remaining) | batch LLM, video | Paid Tier 1 project (keys in AI Studio; no local env var set) |\n"
                "| GCP Free Credit | active ($300 remaining) | Vertex AI, Cloud Run | Not valid for AI Studio Gemini API; use via Vertex AI / GCP |\n"
                "| Flow & Flow Music | active (2,500 Flow cr; 10,000 Flow Music cr) | Veo, Lyria | flow.google.com & flowmusic.app |\n",
            )
            chrome_state = self._write_file(
                os.path.join(d, "Local State"),
                json.dumps({
                    "profile": {
                        "info_cache": {
                            "Default": {"name": "Other", "user_name": "other@gmail.com"},
                            "Profile 3": {"name": "Studio Owner", "user_name": "sub_owner@gmail.com"},
                        }
                    }
                }),
            )

            rd = cam.check_readiness(
                ledger_path=ledger_path,
                no_gcloud=True,
                home=d,
                chrome_candidates=[chrome_state],
                today=today,
                env={},
            )

        self.assertTrue(rd["ledger_exists"])
        self.assertFalse(rd["ledger_stale"])
        self.assertTrue(rd["confirmed_by_user"])
        self.assertEqual(rd["subscription_account"], "sub_owner@gmail.com")
        self.assertEqual(
            rd["matching_chrome_profiles"],
            [{"directory": "Profile 3", "profile_name": "Studio Owner", "account": "sub_owner@gmail.com"}],
        )
        # Critical UX state: credits ARE active in AI Studio, only local env var is missing!
        self.assertEqual(rd["gemini_api"]["state"], "credits_active_key_missing_locally")
        self.assertTrue(rd["gemini_api"]["key_in_ai_studio_noted"])
        self.assertIn("Do NOT ask the user to link billing again", rd["gemini_api"]["recommended_action"])
        # Separate GCP / Vertex AI pool:
        self.assertEqual(rd["vertex_gcp"]["state"], "credits_active_setup_needed")
        self.assertTrue(rd["vertex_gcp"]["ledger_active"])
        self.assertIn("cannot be spent with an AI Studio GEMINI_API_KEY", rd["vertex_gcp"]["credit_boundary_note"])
        # Flow & Flow Music:
        self.assertTrue(rd["flow_media"]["available"])
        self.assertTrue(rd["flow_media"]["music_mentioned"])
        self.assertTrue(rd["colab_gpu"]["paid_colab_eligible"])

    def test_family_member_plus_free_placeholders_and_accidental_ledger_secret_redaction(self):
        leaked_key = "AIzaSyD-1234567890abcdefghijklmnopqrstuv"
        today = dt.date(2026, 12, 20)
        with tempfile.TemporaryDirectory() as d:
            # 1) Family member on Pro -> ineligible for manager-only API credits & paid Colab, Flow still available
            p_member = self._write_file(
                os.path.join(d, "member.md"),
                "---\n"
                "next_check: 2027-01-19\n"
                "subscription_account: fam@gmail.com\n"
                "tier: pro\n"
                "family_role: member\n"
                "confirmed_by_user: true\n"
                "---\n",
            )
            rd_member = cam.check_readiness(
                ledger_path=p_member,
                no_gcloud=True,
                home=d,
                chrome_candidates=[],
                today=today,
                env={"GEMINI_API_KEY": "your-api-key"},
            )
            self.assertEqual(rd_member["gemini_api"]["state"], "ineligible_family_member")
            self.assertEqual(rd_member["gemini_api"]["env_vars_present"], [])
            self.assertEqual(rd_member["gemini_api"]["placeholder_env_vars"], ["GEMINI_API_KEY"])
            self.assertFalse(rd_member["colab_gpu"]["paid_colab_eligible"])
            self.assertTrue(rd_member["flow_media"]["available"])

            # 2) Plus individual -> no_bundled_credits
            p_plus = self._write_file(
                os.path.join(d, "plus.md"),
                "---\nnext_check: 2027-01-19\ntier: plus\nfamily_role: none\nconfirmed_by_user: true\n---\n",
            )
            rd_plus = cam.check_readiness(
                ledger_path=p_plus, no_gcloud=True, home=d, chrome_candidates=[], today=today, env={}
            )
            self.assertEqual(rd_plus["gemini_api"]["state"], "no_bundled_credits")

            # 3) Pro manager without active credits yet -> needs_billing_or_claim
            p_pro = self._write_file(
                os.path.join(d, "pro.md"),
                "---\nnext_check: 2027-01-19\ntier: pro\nfamily_role: manager\nconfirmed_by_user: true\n---\n",
            )
            rd_pro = cam.check_readiness(
                ledger_path=p_pro, no_gcloud=True, home=d, chrome_candidates=[], today=today, env={}
            )
            self.assertEqual(rd_pro["gemini_api"]["state"], "needs_billing_or_claim")

            # 4) Accidental secret written inside ledger status or GOOGLE_CLOUD_PROJECT env var is ALWAYS redacted
            p_dirty = self._write_file(
                os.path.join(d, "dirty.md"),
                b"\xef\xbb\xbf---\r\nnext_check: 2027-01-19\r\ntier: ultra\r\nfamily_role: none\r\n---\r\n\r\n"
                + f"| Perk | Status | Use it for | How |\r\n|---|---|---|---|\r\n| Gemini API credits | active {leaked_key} | LLM | Keychain |\r\n".encode(
                    "utf-8"
                ),
                binary=True,
            )
            rd_dirty = cam.check_readiness(
                ledger_path=p_dirty,
                no_gcloud=True,
                home=d,
                chrome_candidates=[],
                today=today,
                env={"GOOGLE_CLOUD_PROJECT": f"proj-{leaked_key}"},
            )
            dumped = json.dumps(rd_dirty)
            self.assertNotIn(leaked_key, dumped)
            self.assertTrue(rd_dirty["gemini_api"]["key_in_os_keychain_noted"])

            # 5) Unknown family_role keeps paid_colab_eligible=None (matching build_colab_notebook.py) even if table says active,
            # and malformed trailing date characters mark ledger_stale=True.
            p_unk_role = self._write_file(
                os.path.join(d, "unk_role.md"),
                "---\nnext_check: 2027-01-199\ntier: ultra\nfamily_role: unknown\nconfirmed_by_user: false\n---\n\n"
                "| Perk | Status | Use it for | How |\n|---|---|---|---|\n| Colab paid tier | active | GPU | Colab |\n",
            )
            rd_unk_role = cam.check_readiness(
                ledger_path=p_unk_role, no_gcloud=True, home=d, chrome_candidates=[], today=today, env={}
            )
            self.assertIsNone(rd_unk_role["colab_gpu"]["paid_colab_eligible"])
            self.assertTrue(rd_unk_role["ledger_stale"])

    def test_legacy_ledger_fallback_for_readiness(self):
        today = dt.date(2026, 12, 20)
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}, clear=True):
            legacy = self._write_file(
                os.path.join(home, ".gemini", "google-ai-pilot", "perks-ledger.md"),
                "---\nschema: google-ai-pilot/ledger/v1\nnext_check: 2027-01-19\n"
                "subscription_account: legacy@gmail.com\ntier: pro\nfamily_role: manager\nconfirmed_by_user: true\n---\n",
            )
            canonical = os.path.join(home, ".gemini", "use-them-all", "perks-ledger.md")
            rd = cam.check_readiness(
                ledger_path=cam.DEFAULT_LEDGER,
                no_gcloud=True,
                home=home,
                chrome_candidates=[],
                today=today,
                env={},
            )
            self.assertTrue(rd["ledger_exists"])
            self.assertTrue(rd["legacy_fallback"])
            self.assertEqual(os.path.normpath(rd["ledger_path"]), os.path.normpath(legacy))
            self.assertEqual(os.path.normpath(rd["canonical_path"]), os.path.normpath(canonical))
            self.assertEqual(rd["tier"], "pro")
            self.assertEqual(rd["subscription_account"], "legacy@gmail.com")
            # Symlink-resolved canonical path also falls back to legacy ledger.
            rd_real = cam.check_readiness(
                ledger_path=os.path.realpath(canonical),
                no_gcloud=True,
                home=home,
                chrome_candidates=[],
                today=today,
                env={},
            )
            self.assertTrue(rd_real["ledger_exists"])
            self.assertTrue(rd_real["legacy_fallback"])
            # Explicit custom path does not fall back to legacy ledger.
            rd_custom = cam.check_readiness(
                ledger_path=os.path.join(home, "absent.md"),
                no_gcloud=True,
                home=home,
                chrome_candidates=[],
                today=today,
                env={},
            )
            self.assertFalse(rd_custom["ledger_exists"])
            self.assertNotIn("legacy_fallback", rd_custom)
            # Canonical ledger takes precedence when both exist.
            self._write_file(
                canonical,
                "---\nschema: use-them-all/ledger/v1\nnext_check: 2027-02-01\n"
                "subscription_account: primary@gmail.com\ntier: ultra\nfamily_role: none\nconfirmed_by_user: true\n---\n",
            )
            rd_primary = cam.check_readiness(
                ledger_path=cam.DEFAULT_LEDGER,
                no_gcloud=True,
                home=home,
                chrome_candidates=[],
                today=today,
                env={},
            )
            self.assertTrue(rd_primary["ledger_exists"])
            self.assertEqual(rd_primary["tier"], "ultra")
            self.assertEqual(rd_primary["subscription_account"], "primary@gmail.com")
            self.assertNotIn("legacy_fallback", rd_primary)

    def test_cross_platform_vertex_adc_and_api_key_online_checks(self):
        secret = "AIzaSyD-ONLINE-CHECK-SECRET-VALUE-1234"
        with tempfile.TemporaryDirectory() as home:
            # Windows APPDATA default ADC + gcloud.cmd wrapping
            win_adc = os.path.join(home, "AppData", "Roaming", "gcloud", "application_default_credentials.json")
            os.makedirs(os.path.dirname(win_adc))
            with open(win_adc, "w", encoding="utf-8") as f:
                f.write("{}")
            ledger = cam.parse_ledger_perks(os.path.join(home, "missing.md"))
            ledger["subscription_account"] = "acct@gmail.com"
            with mock.patch.object(cam.platform, "system", return_value="Windows"), \
                    mock.patch.dict(os.environ, {"COMSPEC": "cmd.exe"}, clear=True), \
                    mock.patch.object(cam.shutil, "which", return_value=r"C:\sdk\gcloud.cmd"), \
                    mock.patch.object(cam.subprocess, "run", side_effect=[
                        mock.Mock(returncode=0, stdout=json.dumps([{"account": "acct@gmail.com", "status": "ACTIVE"}]), stderr=""),
                        mock.Mock(returncode=0, stdout="vertex-proj-123\n", stderr=""),
                    ]) as m_run:
                vtx = cam.probe_local_vertex_gcp(ledger, home=home, no_gcloud=False, env={})
            self.assertEqual(vtx["state"], "ready")
            self.assertTrue(vtx["adc_file_present"])
            self.assertEqual(vtx["adc_source"], "gcloud_default")
            self.assertEqual(vtx["project"], "vertex-proj-123")
            self.assertTrue(vtx["account_matches_subscription"])
            for call in m_run.call_args_list:
                self.assertEqual(call.args[0][:3], ["cmd.exe", "/d", "/c"])
                self.assertIs(call.kwargs.get("stdin"), subprocess.DEVNULL)

            # Online API key checks: 200 -> ready, 429 -> ready (transient), 403 -> invalid_key, URLError with secret -> redacted
            fake_ok = mock.MagicMock(status=200)
            fake_ok.__enter__.return_value = fake_ok
            with mock.patch.object(cam.urllib.request, "urlopen", return_value=fake_ok):
                g_ok = cam.probe_local_gemini_api(ledger, check_api_key=True, env={"GEMINI_API_KEY": secret})
            self.assertEqual(g_ok["state"], "ready")
            self.assertTrue(g_ok["check"]["valid"])
            self.assertNotIn(secret, json.dumps(g_ok))

            err_429 = urllib.error.HTTPError(cam.GEMINI_MODELS_BASE_URL, 429, "Rate limit", {}, None)
            with mock.patch.object(cam.urllib.request, "urlopen", side_effect=err_429):
                g_429 = cam.probe_local_gemini_api(ledger, check_api_key=True, env={"GEMINI_API_KEY": secret})
            self.assertEqual(g_429["state"], "ready")
            self.assertIsNone(g_429["check"]["valid"])

            err_403 = urllib.error.HTTPError(cam.GEMINI_MODELS_BASE_URL, 403, "Forbidden", {}, None)
            with mock.patch.object(cam.urllib.request, "urlopen", side_effect=err_403):
                g_403 = cam.probe_local_gemini_api(ledger, check_api_key=True, env={"GEMINI_API_KEY": secret})
            self.assertEqual(g_403["state"], "invalid_key")
            self.assertFalse(g_403["check"]["valid"])

            with mock.patch.object(
                cam.urllib.request, "urlopen", side_effect=urllib.error.URLError(f"proxy leaked {secret}")
            ):
                g_net = cam.probe_local_gemini_api(ledger, check_api_key=True, env={"GEMINI_API_KEY": secret})
            self.assertNotIn(secret, json.dumps(g_net))

            # Multi-key fallthrough: rejected primary key (403) + valid secondary key (200) must recommend the secondary env var!
            err_403_first = urllib.error.HTTPError(cam.GEMINI_MODELS_BASE_URL, 403, "Forbidden", {}, None)
            ok_second = mock.MagicMock(status=200)
            ok_second.__enter__.return_value = ok_second
            env_multi = {
                "GOOGLE_API_KEY": "maps-only-key-value",
                "GOOGLE_GENAI_API_KEY": secret,
            }
            with mock.patch.object(cam.urllib.request, "urlopen", side_effect=[err_403_first, ok_second]):
                g_multi = cam.probe_local_gemini_api(ledger, check_api_key=True, env=env_multi)
            self.assertEqual(g_multi["state"], "ready")
            self.assertEqual(g_multi["recommended_env_var"], "GOOGLE_GENAI_API_KEY")
            self.assertIn("GOOGLE_GENAI_API_KEY", g_multi["recommended_action"])
            self.assertNotIn("Use GOOGLE_API_KEY", g_multi["recommended_action"])


class RoutingRecommendationTests(unittest.TestCase):
    def _make_readiness(
        self,
        tier="ultra",
        role="manager",
        confirmed=True,
        gem_state="ready",
        vtx_state="not_configured",
        flow_avail=True,
        colab_eligible=True,
    ):
        return {
            "ledger_path": "/tmp/fake-ledger.md",
            "ledger_exists": True,
            "ledger_stale": False,
            "confirmed_by_user": confirmed,
            "tier": tier,
            "family_role": role,
            "subscription_account": "owner@gmail.com",
            "matching_chrome_profiles": [
                {"directory": "Profile 1", "profile_name": "Owner", "account": "owner@gmail.com"}
            ],
            "gemini_api": {
                "state": gem_state,
                "env_vars_present": ["GEMINI_API_KEY"] if gem_state == "ready" else [],
                "recommended_action": "set key",
            },
            "vertex_gcp": {
                "state": vtx_state,
                "project": "gcp-proj-1" if vtx_state == "ready" else None,
                "location": "us-central1",
            },
            "flow_media": {
                "available": flow_avail,
                "music_mentioned": True,
            },
            "colab_gpu": {
                "paid_colab_eligible": colab_eligible,
            },
        }

    def test_routing_matrix_across_modalities_and_credit_pools(self):
        rd_ultra = self._make_readiness(gem_state="ready", vtx_state="credits_active_setup_needed", flow_avail=True)

        # 1) Interactive AI video -> Flow browser (uses bundled Flow credits, not local CPU!)
        r_vid = cam.recommend_route("video", execution="auto", readiness=rd_ultra)
        self.assertEqual(r_vid["recommended_route"], "flow_browser")
        self.assertIn("gemini_api", r_vid["fallbacks"])
        self.assertIn("Owner", r_vid["next_step"])

        # 2) Scripted / batch AI video -> Gemini API (or Vertex AI when Gemini API is unavailable)
        r_vid_api = cam.recommend_route("video", execution="scripted", readiness=rd_ultra)
        self.assertEqual(r_vid_api["recommended_route"], "gemini_api")
        self.assertIn("discover-models", r_vid_api["next_step"])

        # 3) Interactive music -> Flow Music browser
        r_music = cam.recommend_route("music", execution="interactive", readiness=rd_ultra)
        self.assertEqual(r_music["recommended_route"], "flow_browser")
        self.assertIn("flowmusic.app", r_music["next_step"])

        # 4) Open-weights diffusion/video -> Colab GPU
        r_open = cam.recommend_route("video", execution="open_weights", readiness=rd_ultra)
        self.assertEqual(r_open["recommended_route"], "colab_gpu")

        # 5) Single static image in workspace -> Antigravity built-in generate_image; batch 20 images -> Gemini API
        r_img1 = cam.recommend_route("image", execution="auto", count=1, readiness=rd_ultra)
        self.assertEqual(r_img1["recommended_route"], "antigravity_builtin")
        r_img20 = cam.recommend_route("image", execution="auto", count=20, readiness=rd_ultra)
        self.assertEqual(r_img20["recommended_route"], "gemini_api")

        # 6) Family member without AI Studio credits BUT with active GCP Free Credits -> routes batch_llm to vertex_ai!
        rd_gcp_only = self._make_readiness(
            tier="pro",
            role="member",
            gem_state="ineligible_family_member",
            vtx_state="ready",
            flow_avail=True,
            colab_eligible=False,
        )
        r_vtx = cam.recommend_route("batch_llm", execution="scripted", readiness=rd_gcp_only)
        self.assertEqual(r_vtx["recommended_route"], "vertex_ai")
        self.assertNotIn("gemini_api", r_vtx["fallbacks"])

        # 7) Explicit --execution interactive honors Flow even on multi-shot sequences (count=6),
        # and Pro family member without API/GCP credits routes multi-image (count=5) to Flow without false "API credits" claims!
        rd_member_no_api = self._make_readiness(
            tier="pro",
            role="member",
            gem_state="ineligible_family_member",
            vtx_state="not_configured",
            flow_avail=True,
            colab_eligible=False,
        )
        r_vid_int6 = cam.recommend_route("video", execution="interactive", count=6, readiness=rd_member_no_api)
        self.assertEqual(r_vid_int6["recommended_route"], "flow_browser")
        r_img_mem5 = cam.recommend_route("image", execution="auto", count=5, readiness=rd_member_no_api)
        self.assertEqual(r_img_mem5["recommended_route"], "flow_browser")
        self.assertNotIn("API credits", r_img_mem5["rationale"])

        # 8) Scripted mode without any API/Vertex credits falls back to colab_gpu with an honest open-weights rationale
        r_vid_colab = cam.recommend_route("video", execution="scripted", count=1, readiness=rd_member_no_api)
        self.assertEqual(r_vid_colab["recommended_route"], "colab_gpu")
        self.assertNotIn("poll long-running operations", r_vid_colab["rationale"])
        self.assertIn("Colab GPU", r_vid_colab["rationale"])

        # 9) Recommended secondary env var from check-readiness propagates into next_step, and non-positive --count is rejected
        rd_sec_env = self._make_readiness(gem_state="ready")
        rd_sec_env["gemini_api"]["env_vars_present"] = ["GOOGLE_API_KEY", "GOOGLE_GENAI_API_KEY"]
        rd_sec_env["gemini_api"]["recommended_env_var"] = "GOOGLE_GENAI_API_KEY"
        r_sec = cam.recommend_route("batch_llm", execution="scripted", readiness=rd_sec_env)
        self.assertIn("--api-key-env GOOGLE_GENAI_API_KEY", r_sec["next_step"])
        with self.assertRaises(ValueError):
            cam.recommend_route("video", count=0, readiness=rd_ultra)


class DiscoverModelsTests(unittest.TestCase):
    def _mock_http_json(self, payloads):
        responses = []
        for obj in payloads:
            raw = json.dumps(obj).encode("utf-8")
            m = mock.MagicMock()
            m.read.return_value = raw
            m.__enter__.return_value = m
            responses.append(m)
        return responses

    def test_rejects_raw_api_key_in_env_flag_without_echoing_or_network(self):
        raw_secret = "AIzaSyD-1234567890abcdefghijklmnopqrstuv"
        aws_secret = "AKIAIOSFODNN7EXAMPLE"
        upper_env_secret = "ALLCAPS_ENV_SECRET_TOKEN_1234"
        for cand in (raw_secret, aws_secret, upper_env_secret):
            with mock.patch.object(cam.urllib.request, "urlopen") as m_open:
                res = cam.discover_models(
                    api_key_env=cand,
                    env={"GEMINI_API_KEY": upper_env_secret},
                )
            m_open.assert_not_called()
            self.assertFalse(res["available"])
            self.assertNotIn(cand, json.dumps(res))

    def test_paginates_deduplicates_and_classifies_live_models(self):
        secret = "AIzaSyD-DISCOVER-TEST-KEY-0000000001"
        page1 = {
            "models": [
                {
                    "name": "models/gemini-2.5-pro",
                    "displayName": "Gemini 2.5 Pro",
                    "supportedGenerationMethods": ["generateContent", "countTokens"],
                    "inputTokenLimit": 1048576,
                },
                {
                    "name": "models/veo-3.0-generate-001",
                    "displayName": "Veo 3",
                    "description": "High-definition video generation",
                    "supportedGenerationMethods": ["predictLongRunning"],
                },
                {
                    "name": "models/imagen-3.0-generate-002",
                    "displayName": "Imagen 3",
                    "supportedGenerationMethods": ["predict"],
                },
            ],
            "nextPageToken": "tok_page_2",
        }
        page2 = {
            "models": [
                {
                    "name": "models/gemini-2.5-pro",  # duplicate across pages
                    "supportedGenerationMethods": ["generateContent"],
                },
                {
                    "name": "models/lyria-realtime-exp",
                    "displayName": "Lyria Music",
                    "supportedGenerationMethods": ["bidiGenerateContent"],
                },
                {
                    "name": "models/gemini-embedding-001",
                    "displayName": "Gemini Embedding",
                    "supportedGenerationMethods": ["embedContent"],
                },
                {
                    "name": "models/nano-banana-3",
                    "displayName": "Nano Banana 3",
                    "description": "Native image generation model",
                    "supportedGenerationMethods": ["generateContent"],
                },
            ]
        }

        with mock.patch.object(cam.urllib.request, "urlopen", side_effect=self._mock_http_json([page1, page2])) as m_open:
            all_res = cam.discover_models(env={"GEMINI_API_KEY": secret})
        self.assertEqual(m_open.call_count, 2)
        # Key must NEVER be in the request URL (only header x-goog-api-key) or output JSON!
        for call in m_open.call_args_list:
            req_obj = call.args[0]
            self.assertNotIn(secret, req_obj.full_url)
        self.assertNotIn(secret, json.dumps(all_res))
        self.assertTrue(all_res["available"])
        self.assertEqual(all_res["count"], 6)

        by_id = {m["id"]: m for m in all_res["models"]}
        self.assertIn("video", by_id["veo-3.0-generate-001"]["capabilities"])
        self.assertIn("image", by_id["imagen-3.0-generate-002"]["capabilities"])
        self.assertIn("image", by_id["nano-banana-3"]["capabilities"])
        self.assertIn("audio", by_id["lyria-realtime-exp"]["capabilities"])
        self.assertIn("embedding", by_id["gemini-embedding-001"]["capabilities"])
        self.assertEqual(by_id["gemini-2.5-pro"]["capabilities"], ["text"])

        # General multimodal-input text descriptions must NOT be misclassified as image/video/audio generators
        self.assertEqual(
            cam._classify_model_capabilities(
                "gemini-2.5-pro",
                "Gemini 2.5 Pro",
                "Multimodal model accepting text, image, audio, and video inputs",
                ["generateContent"],
            ),
            ["text"],
        )

        # Auto-detect falls through past a rejected 403 GOOGLE_API_KEY (e.g. Maps key) to a valid GOOGLE_GENAI_API_KEY
        err_403 = urllib.error.HTTPError(cam.GEMINI_MODELS_BASE_URL, 403, "Forbidden", {}, None)
        with mock.patch.object(
            cam.urllib.request,
            "urlopen",
            side_effect=[err_403] + self._mock_http_json([page1, page2]),
        ):
            fallthrough_res = cam.discover_models(
                env={"GOOGLE_API_KEY": "maps-only-key", "GOOGLE_GENAI_API_KEY": secret}
            )
        self.assertTrue(fallthrough_res["available"])
        self.assertEqual(fallthrough_res["env_var"], "GOOGLE_GENAI_API_KEY")

        with mock.patch.object(cam.urllib.request, "urlopen", side_effect=self._mock_http_json([page1, page2])):
            vid_only = cam.discover_models(capability="video", env={"GEMINI_API_KEY": secret})
        self.assertEqual([m["id"] for m in vid_only["models"]], ["veo-3.0-generate-001"])

    def test_discover_models_error_paths(self):
        secret = "AIzaSyD-ERR-TEST-KEY-00000000000002"
        self.assertFalse(cam.discover_models(env={})["available"])
        self.assertFalse(cam.discover_models(env={"GEMINI_API_KEY": "disabled"})["available"])
        self.assertFalse(cam.discover_models(env={"GEMINI_API_KEY": "bad key with spaces"})["available"])

        err_503 = urllib.error.HTTPError(cam.GEMINI_MODELS_BASE_URL, 503, "Unavailable", {}, mock.Mock())
        with mock.patch.object(cam.urllib.request, "urlopen", side_effect=err_503):
            r_503 = cam.discover_models(env={"GEMINI_API_KEY": secret})
        self.assertFalse(r_503["available"])
        self.assertTrue(r_503["transient"])
        self.assertEqual(r_503["http_status"], 503)
        self.assertNotIn(secret, json.dumps(r_503))

        with mock.patch.object(
            cam.urllib.request, "urlopen", side_effect=http.client.RemoteDisconnected(f"closed {secret}")
        ):
            r_disc = cam.discover_models(env={"GEMINI_API_KEY": secret})
        self.assertFalse(r_disc["available"])
        self.assertTrue(r_disc["transient"])
        self.assertNotIn(secret, json.dumps(r_disc))


class MediaBriefAndSecretSafetyTests(unittest.TestCase):
    def test_renders_multi_shot_brief_cjk_truncation_windows_reserved_and_cp1252(self):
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

        long_cjk = "极光纪录片片头视觉与环境音设计" * 12
        with tempfile.TemporaryDirectory() as ws:
            ledger_p = os.path.join(ws, "ledger.md")
            with open(ledger_p, "w", encoding="utf-8") as f:
                f.write("---\nsubscription_account: creator@gmail.com\ntier: ultra\nfamily_role: none\n---\n")

            cp_out = _StrictCp1252()
            with redirect_stdout(cp_out):
                rc = cam.main([
                    "render-media-brief",
                    "--workspace", ws,
                    "--ledger", ledger_p,
                    "--title", long_cjk,
                    "--modality", "video",
                    "--aspect-ratio", "16:9",
                    "--duration", "3x8s",
                    "--style", "Warm lantern-lit archival documentary",
                    "--prompt", "Slow dolly across ancient silk scroll map in warm candlelight",
                    "--prompt", "Raindrops rippling on courtyard stone basin at dusk",
                    "--audio-cue", "Soft guqin harmonic drone with distant rain",
                    "--json",
                ])
            self.assertEqual(rc, 0)
            res = json.loads(cp_out.getvalue())
            self.assertTrue(os.path.isfile(res["output"]))
            self.assertLess(len(os.path.basename(res["output"]).encode("utf-8")), 200)
            with open(res["output"], "r", encoding="utf-8") as f:
                body = f.read()
            self.assertIn("https://flow.google.com/", body)
            self.assertIn("creator@gmail.com", body)
            self.assertIn("### Shot 1", body)
            self.assertIn("### Shot 2", body)

            # Windows reserved device names (including dot-suffixed stems like CON.v1) never produce Win32 device collisions
            for reserved in ("CON", "NUL", "aux", "COM1", "lpt9"):
                slug = cam.slugify_title(reserved)
                self.assertNotIn(slug.lower(), cam.WINDOWS_RESERVED_NAMES)
            dot_out = io.StringIO()
            with redirect_stdout(dot_out):
                self.assertEqual(
                    cam.main([
                        "render-media-brief",
                        "--workspace", ws,
                        "--ledger", ledger_p,
                        "--title", "CON.v1",
                        "--prompt", "Show terminal:\n```\nhello\n```",
                        "--json",
                    ]),
                    0,
                )
            dot_res = json.loads(dot_out.getvalue())
            self.assertNotIn(
                os.path.basename(dot_res["output"]).split(".", 1)[0].strip().lower(),
                cam.WINDOWS_RESERVED_NAMES,
            )
            with open(dot_res["output"], "r", encoding="utf-8") as f:
                dot_body = f.read()
            self.assertIn("````text\n", dot_body)

    def test_blocks_secrets_in_media_brief_with_exit_2_and_zero_echo(self):
        env_secret = "CustomMediaEnvSecretToken987654"
        samples = [
            "AIzaSyD-1234567890abcdefghijklmnopqrstuv",
            "ya29.a0AfH6SMBx1234567890abcdef",
            "1//0" + "xYz9_-" * 7,
            "GOCSPX-1234567890abcdefghij",
            "ghp_1234567890abcdefghijklmnopqrstuvwx",
            "hf_" + "aB3" * 12,
            "AKIAIOSFODNN7EXAMPLE",
            "sk-proj-1234567890abcdefghijklmnop",
            "-----BEGIN PRIVATE KEY-----",
            "https://user:supersecret@studio.example.com/asset",
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c",
            env_secret,
        ]
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.dict(os.environ, {"GEMINI_API_KEY": env_secret}, clear=False):
            missing_ledger = os.path.join(d, "none.md")
            for idx, tok in enumerate(samples):
                out_file = os.path.join(d, f"brief-{idx}.md")
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                with redirect_stdout(out_buf), redirect_stderr(err_buf):
                    rc = cam.main([
                        "render-media-brief",
                        "--ledger", missing_ledger,
                        "--title", "Promo Clip",
                        "--modality", "music",
                        "--prompt", f"Ambient track using {tok}",
                        "--output", out_file,
                    ])
                self.assertEqual(rc, 2, f"Did not block secret #{idx}")
                self.assertFalse(os.path.exists(out_file), f"Must not write file on secret #{idx}")
                self.assertNotIn(tok, out_buf.getvalue())
                self.assertNotIn(tok, err_buf.getvalue())


if __name__ == "__main__":
    unittest.main()
