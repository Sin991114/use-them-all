"""Tests for skills/use-them-all-colab-offload/scripts/build_colab_notebook.py
and v0.4 plugin bundle integrity across all skills.

All tests use isolated temporary directories and never touch ~/.gemini.
"""

import ast
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.abspath(os.path.join(HERE, ".."))
SCRIPT = os.path.join(
    REPO_ROOT, "skills", "use-them-all-colab-offload", "scripts", "build_colab_notebook.py"
)
spec = importlib.util.spec_from_file_location("build_colab_notebook", SCRIPT)
bcn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bcn)


class EligibilityTests(unittest.TestCase):
    def _write_ledger(self, d, name, body):
        p = os.path.join(d, name)
        with open(p, "w", encoding="utf-8") as f:
            f.write(body)
        return p

    def test_eligibility_matrix(self):
        with tempfile.TemporaryDirectory() as d:
            # 1) Missing ledger
            r_missing = bcn.check_colab_eligibility(os.path.join(d, "missing.md"))
            self.assertFalse(r_missing["ledger_exists"])
            self.assertIsNone(r_missing["paid_colab_eligible"])
            self.assertEqual(r_missing["mode"], "unverified")

            # 2) Family member (even on Ultra!) -> ineligible for paid CCUs
            p_member = self._write_ledger(
                d,
                "member.md",
                "---\nsubscription_account: fam@gmail.com\ntier: ultra\nfamily_role: member\nconfirmed_by_user: true\n---\n",
            )
            r_member = bcn.check_colab_eligibility(p_member)
            self.assertFalse(r_member["paid_colab_eligible"])
            self.assertEqual(r_member["mode"], "ineligible_family_member")
            self.assertEqual(r_member["recommended_gpu"], "T4")

            # 3) Free tier
            p_free = self._write_ledger(
                d,
                "free.md",
                "---\ntier: free\nfamily_role: none\nconfirmed_by_user: true\n---\n",
            )
            r_free = bcn.check_colab_eligibility(p_free)
            self.assertFalse(r_free["paid_colab_eligible"])
            self.assertEqual(r_free["mode"], "free_tier")

            # 4) Pro manager (unconfirmed vs confirmed)
            p_pro = self._write_ledger(
                d,
                "pro.md",
                "---\nsubscription_account: pro@gmail.com\ntier: pro\nfamily_role: manager\nconfirmed_by_user: false\n---\n",
            )
            r_pro = bcn.check_colab_eligibility(p_pro)
            self.assertTrue(r_pro["paid_colab_eligible"])
            self.assertEqual(r_pro["mode"], "frugal_pro")
            self.assertTrue(r_pro["smoke_test_first"])
            self.assertIn("not yet confirmed", r_pro["note"])

            # 5) Ultra individual confirmed
            p_ultra = self._write_ledger(
                d,
                "ultra.md",
                "---\nsubscription_account: ultra@gmail.com\ntier: ultra\nfamily_role: none\nconfirmed_by_user: true\n---\n",
            )
            r_ultra = bcn.check_colab_eligibility(p_ultra)
            self.assertTrue(r_ultra["paid_colab_eligible"])
            self.assertEqual(r_ultra["mode"], "full_ultra")
            self.assertEqual(r_ultra["recommended_gpu"], "L4")
            self.assertFalse(r_ultra["smoke_test_first"])
            self.assertEqual(r_ultra["subscription_account"], "ultra@gmail.com")

            # 6) Unknown family_role on Ultra -> unverified
            p_unk = self._write_ledger(
                d,
                "unk.md",
                "---\nsubscription_account: ultra@gmail.com\ntier: ultra\nfamily_role: unknown\nconfirmed_by_user: false\n---\n",
            )
            r_unk = bcn.check_colab_eligibility(p_unk)
            self.assertIsNone(r_unk["paid_colab_eligible"])
            self.assertEqual(r_unk["mode"], "unverified")

            # 7) Confirmed Google AI Plus -> plus_tier (False, NOT unverified!), unless Colab paid tier is explicitly active
            p_plus = self._write_ledger(
                d,
                "plus.md",
                "---\nsubscription_account: plus@gmail.com\nnext_check: 2027-02-01\ntier: plus\nfamily_role: none\nconfirmed_by_user: true\n---\n",
            )
            r_plus = bcn.check_colab_eligibility(p_plus, today=bcn._dt.date(2026, 12, 20))
            self.assertFalse(r_plus["paid_colab_eligible"])
            self.assertEqual(r_plus["mode"], "plus_tier")
            self.assertFalse(r_plus["ledger_stale"])
            self.assertNotIn("unconfirmed", r_plus["note"].lower())

            p_plus_sep = self._write_ledger(
                d,
                "plus_colab_pro.md",
                "---\nsubscription_account: plus@gmail.com\nnext_check: 2026-01-01\ntier: plus\nfamily_role: none\nconfirmed_by_user: true\n---\n\n"
                "| Perk | Status | Use it for | How |\n|---|---|---|---|\n| Colab paid tier | active (separate Colab Pro) | GPU | Colab |\n",
            )
            r_plus_sep = bcn.check_colab_eligibility(p_plus_sep, today=bcn._dt.date(2026, 12, 20))
            self.assertTrue(r_plus_sep["paid_colab_eligible"])
            self.assertEqual(r_plus_sep["mode"], "frugal_pro")
            self.assertTrue(r_plus_sep["ledger_stale"])
            self.assertIn("next_check is due", r_plus_sep["note"])

            # 8) Unclosed `---` frontmatter must not parse body lines as confirmed tier,
            # and missing or malformed `next_check` must report ledger_stale=True.
            p_unclosed = self._write_ledger(
                d,
                "unclosed.md",
                "---\nchecked: 2026-12-20\ntier: ultra\nfamily_role: manager\nconfirmed_by_user: true\n",
            )
            r_unclosed = bcn.check_colab_eligibility(p_unclosed)
            self.assertEqual(r_unclosed["mode"], "unverified")
            self.assertTrue(r_unclosed["ledger_stale"])

            p_malformed_date = self._write_ledger(
                d,
                "malformed_date.md",
                "---\nnext_check: 2027-01-199\ntier: ultra\nfamily_role: manager\nconfirmed_by_user: true\n---\n",
            )
            self.assertTrue(bcn.check_colab_eligibility(p_malformed_date, today=bcn._dt.date(2026, 12, 20))["ledger_stale"])

    def test_legacy_ledger_fallback_for_colab_eligibility(self):
        today = bcn._dt.date(2026, 12, 20)
        with tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home, "USERPROFILE": home}, clear=True):
            legacy = os.path.join(home, ".gemini", "google-ai-pilot", "perks-ledger.md")
            canonical = os.path.join(home, ".gemini", "use-them-all", "perks-ledger.md")
            os.makedirs(os.path.dirname(legacy))
            with open(legacy, "w", encoding="utf-8") as f:
                f.write(
                    "---\nnext_check: 2027-01-19\nsubscription_account: old@gmail.com\n"
                    "tier: ultra\nfamily_role: manager\nconfirmed_by_user: true\n---\n"
                )
            res = bcn.check_colab_eligibility(bcn.DEFAULT_LEDGER, today=today)
            self.assertTrue(res["ledger_exists"])
            self.assertTrue(res["paid_colab_eligible"])
            self.assertTrue(res["legacy_fallback"])
            self.assertEqual(os.path.normpath(res["canonical_path"]), os.path.normpath(canonical))
            self.assertEqual(res["subscription_account"], "old@gmail.com")
            # Symlink-resolved canonical path also falls back to legacy ledger.
            res_real = bcn.check_colab_eligibility(os.path.realpath(canonical), today=today)
            self.assertTrue(res_real["ledger_exists"])
            self.assertTrue(res_real["legacy_fallback"])
            # Explicit custom path does not fall back to legacy ledger.
            res_custom = bcn.check_colab_eligibility(os.path.join(home, "absent.md"), today=today)
            self.assertFalse(res_custom["ledger_exists"])
            self.assertNotIn("legacy_fallback", res_custom)
            # Canonical ledger takes precedence once present.
            os.makedirs(os.path.dirname(canonical))
            with open(canonical, "w", encoding="utf-8") as f:
                f.write(
                    "---\nnext_check: 2027-02-01\nsubscription_account: new@gmail.com\n"
                    "tier: pro\nfamily_role: none\nconfirmed_by_user: true\n---\n"
                )
            res_primary = bcn.check_colab_eligibility(bcn.DEFAULT_LEDGER, today=today)
            self.assertTrue(res_primary["ledger_exists"])
            self.assertEqual(res_primary["tier"], "pro")
            self.assertEqual(res_primary["subscription_account"], "new@gmail.com")
            self.assertNotIn("legacy_fallback", res_primary)


class PathAndColabUrlTests(unittest.TestCase):
    def test_sanitize_rel_posix_path_and_windows_bundle_specs(self):
        self.assertEqual(
            bcn.sanitize_rel_posix_path("use-them-all-artifacts\\demo/run-1/"),
            "use-them-all-artifacts/demo/run-1",
        )
        for bad in ("", "   ", "/etc/passwd", "../escape", "a/../../b", "C:\\Windows\\x", "sub/a:b"):
            with self.assertRaises(ValueError, msg=f"Expected rejection for {bad!r}"):
                bcn.sanitize_rel_posix_path(bad)

        # Windows drive paths with and without :REL_DEST
        self.assertEqual(
            bcn.split_bundle_spec(r"C:\Users\alice\src\model.py"),
            (r"C:\Users\alice\src\model.py", "model.py"),
        )
        self.assertEqual(
            bcn.split_bundle_spec(r"C:\Users\alice\src\model.py:pkg\model.py"),
            (r"C:\Users\alice\src\model.py", "pkg/model.py"),
        )
        self.assertEqual(
            bcn.split_bundle_spec("/tmp/helper.py:utils/helper.py"),
            ("/tmp/helper.py", "utils/helper.py"),
        )
        self.assertEqual(
            bcn.split_bundle_spec("x:pkg/x.py"),
            ("x", "pkg/x.py"),
        )

    def test_colab_url_parsing_and_rejections(self):
        fid = "1NotebookFileId000000000000001"
        expected = f"https://colab.research.google.com/drive/{fid}"
        for good in (
            fid,
            f"https://drive.google.com/file/d/{fid}/view?usp=sharing",
            f"https://drive.google.com/open?id={fid}",
            f"https://drive.usercontent.google.com/download?id={fid}",
            f"https://colab.research.google.com/drive/{fid}#scrollTo=123",
            f"https://colab.research.google.com/notebook#fileId={fid}",
        ):
            res = bcn.parse_colab_drive_url(good)
            self.assertTrue(res["ok"], f"Failed on {good!r}: {res}")
            self.assertEqual(res["colab_url"], expected)

        for bad in (
            "",
            "--help",
            "-bad-leading-dash-1234",
            f"https://evil.example.com/file/d/{fid}/view",
            f"https://drive.google.com/drive/folders/{fid}",
            f"https://docs.google.com/document/d/{fid}/edit",
        ):
            res = bcn.parse_colab_drive_url(bad)
            self.assertFalse(res["ok"], f"Should reject {bad!r}: {res}")


class NotebookBuildAndValidationTests(unittest.TestCase):
    def test_hardware_metadata_variants_have_no_undocumented_flags(self):
        nb_gpu = bcn.build_notebook_dict(
            title="A100 Sweep",
            codes=["print('ok')"],
            gpu="A100",
            high_ram=True,
        )
        self.assertEqual(nb_gpu["metadata"]["accelerator"], "GPU")
        self.assertEqual(nb_gpu["metadata"]["colab"]["gpuType"], "A100")
        self.assertEqual(nb_gpu["metadata"]["colab"]["machine_shape"], "hm")
        self.assertNotIn("background_execution", nb_gpu["metadata"]["colab"])

        nb_tpu = bcn.build_notebook_dict(
            title="TPU Job",
            codes=["print('tpu')"],
            accelerator="TPU",
        )
        self.assertEqual(nb_tpu["metadata"]["accelerator"], "TPU")
        self.assertNotIn("gpuType", nb_tpu["metadata"]["colab"])

        nb_cpu = bcn.build_notebook_dict(
            title="CPU Job",
            codes=["print('cpu')"],
            gpu="NONE",
        )
        self.assertNotIn("accelerator", nb_cpu["metadata"])
        self.assertNotIn("gpuType", nb_cpu["metadata"]["colab"])

    def test_rejects_bad_syntax_editable_reqs_bad_secret_names_and_secrets(self):
        with tempfile.TemporaryDirectory() as d:
            bad_py = os.path.join(d, "broken.py")
            with open(bad_py, "w", encoding="utf-8") as f:
                f.write("def oops(:\n    pass\n")
            with self.assertRaises(ValueError):
                bcn.build_notebook_dict(title="Broken", scripts=[bad_py])

            editable_req = os.path.join(d, "requirements.txt")
            with open(editable_req, "w", encoding="utf-8") as f:
                f.write("numpy>=1.26\n-e ../local_pkg\n")
            with self.assertRaises(ValueError):
                bcn.build_notebook_dict(
                    title="EditableReq",
                    codes=["print(1)"],
                    requirements_path=editable_req,
                )

            # Passing secret assignment instead of secret identifier name is rejected without echoing value;
            # passing a real secret in --colab-secret, --pip, or --drive-output-dir exits 2 with zero echo.
            err_bad_name = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err_bad_name):
                rc_bad_name = bcn.main([
                    "build",
                    "--code", "print(1)",
                    "--colab-secret", "GEMINI_API_KEY=unrecognized_val",
                    "--output", os.path.join(d, "bad_name.ipynb"),
                ])
            self.assertEqual(rc_bad_name, 1)
            self.assertNotIn("unrecognized_val", err_bad_name.getvalue())

            secret_key = "AIzaSyD-1234567890abcdefghijklmnopqrstuv"
            url_secret = "superSecretBasicAuth99"
            jwt_secret = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
            for flag, bad_arg, tok in (
                ("--colab-secret", f"GEMINI_API_KEY={secret_key}", secret_key),
                ("--colab-secret", jwt_secret, "eyJhbGci"),
                ("--pip", f"-e git+https://alice:{url_secret}@github.com/org/repo.git", url_secret),
                ("--drive-output-dir", f"/abs/{secret_key}", secret_key),
                ("--bundle-file", f"/abs/{secret_key}:dest.py", secret_key),
                ("--script", f"/abs/{secret_key}.py", secret_key),
            ):
                flag_out = os.path.join(d, "never_written.ipynb")
                f_stdout = io.StringIO()
                f_stderr = io.StringIO()
                with redirect_stdout(f_stdout), redirect_stderr(f_stderr):
                    rc_flag = bcn.main(["build", "--code", "print(1)", flag, bad_arg, "--output", flag_out])
                self.assertEqual(rc_flag, 2, f"Expected exit 2 for {flag}")
                self.assertFalse(os.path.exists(flag_out))
                self.assertNotIn(tok, f_stdout.getvalue())
                self.assertNotIn(tok, f_stderr.getvalue())

            # Secret detection in code blocks file emission with exit code 2
            out_ipynb = os.path.join(d, "leak.ipynb")
            out_buf = io.StringIO()
            err_buf = io.StringIO()
            with redirect_stdout(out_buf), redirect_stderr(err_buf):
                rc = bcn.main([
                    "build",
                    "--code", f"KEY = '{secret_key}'\nprint(KEY)",
                    "--output", out_ipynb,
                ])
            self.assertEqual(rc, 2)
            self.assertFalse(os.path.exists(out_ipynb))
            self.assertNotIn(secret_key, out_buf.getvalue())
            self.assertNotIn(secret_key, err_buf.getvalue())

            # Nested -r requirement and oversized >2 MiB embed file are rejected
            nested_req = os.path.join(d, "nested_req.txt")
            with open(nested_req, "w", encoding="utf-8") as f:
                f.write("-r base.txt\n")
            with self.assertRaises(ValueError):
                bcn.build_notebook_dict(
                    title="NestedReq",
                    codes=["print(1)"],
                    requirements_path=nested_req,
                )

            huge_py = os.path.join(d, "huge.py")
            with open(huge_py, "wb") as f:
                f.write(b"#" * (bcn.MAX_EMBED_BYTES + 10))
            with self.assertRaises(ValueError):
                bcn.build_notebook_dict(title="HugeFile", scripts=[huge_py])

            # Additional pip local-path / flag bypasses must be rejected in both --pip and requirements.txt
            for bad_pip in (
                "-e ../bypass",
                "--editable=../local_pkg",
                "-rbase.txt",
                "--constraint=c.txt",
                ".",
                r"C:\local\pkg",
                "mypkg @ file:///tmp/local_pkg",
            ):
                with self.assertRaises(ValueError, msg=f"Expected rejection for pip spec {bad_pip!r}"):
                    bcn.build_notebook_dict(title="BadPip", codes=["print(1)"], pip_packages=[bad_pip])

            # Valid pip index flags + line continuations + PEP 508 specifiers tokenize cleanly
            cont_req = os.path.join(d, "cuda_req.txt")
            with open(cont_req, "w", encoding="utf-8") as f:
                f.write(
                    "--extra-index-url \\\n"
                    "  https://download.pytorch.org/whl/cu121\n"
                    "torch >= 2.2, < 3.0 ; sys_platform == 'linux'\n"
                )
            specs = bcn._load_pip_specs(["--pre"], cont_req)
            self.assertEqual(
                specs,
                [
                    "--pre",
                    "--extra-index-url",
                    "https://download.pytorch.org/whl/cu121",
                    "torch >= 2.2, < 3.0 ; sys_platform == 'linux'",
                ],
            )

            # Placeholder env var `GEMINI_API_KEY=disabled` must NOT trigger false-positive secret error,
            # while HF / Google refresh / WANDB env secrets MUST be blocked.
            self.assertIsInstance(
                bcn.build_notebook_dict(
                    title="PlaceholderEnvOk",
                    codes=["print('ok')"],
                    mount_drive=False,
                    env={"GEMINI_API_KEY": "disabled"},
                ),
                dict,
            )
            for secret_sample in ("hf_" + "Z9a" * 12, "1//0" + "AbCd_-" * 6, "wandb_live_secret_0123456789"):
                with self.assertRaises(PermissionError):
                    bcn.build_notebook_dict(
                        title="BlockedSecret",
                        codes=[f"x = {secret_sample!r}"],
                        env={"WANDB_API_KEY": "wandb_live_secret_0123456789"},
                    )

    def test_non_ascii_mount_drive_slugs_zero_byte_bundle_passthrough_and_cp1252(self):
        nb1 = bcn.build_notebook_dict(title="训练模型", codes=["print(1)"], mount_drive=True)
        nb2 = bcn.build_notebook_dict(title="推理任务", codes=["print(1)"], mount_drive=True)
        c1 = "".join(nb1["cells"][1]["source"])
        c2 = "".join(nb2["cells"][1]["source"])
        self.assertNotEqual(c1, c2)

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
            empty_init = os.path.join(d, "__init__.py")
            with open(empty_init, "wb"):
                pass
            out_nb = os.path.join(d, "cn.ipynb")
            cp_stream = _StrictCp1252()
            with redirect_stdout(cp_stream):
                rc = bcn.main([
                    "build",
                    "--title", "中文算力任务 🚀",
                    "--bundle-file", f"{empty_init}:pkg/__init__.py",
                    "--code", "import sys\nprint(sys.argv[1:])",
                    "--output", out_nb,
                    "--",
                    "--steps",
                    "10",
                    "--lr",
                    "-1e-3",
                ])
            self.assertEqual(rc, 0)
            payload = json.loads(cp_stream.getvalue())
            self.assertEqual(payload["title"], "中文算力任务 🚀")
            with open(out_nb, "r", encoding="utf-8") as f:
                nb_loaded = json.load(f)
            runner_src = "".join(nb_loaded["cells"][-1]["source"])
            self.assertIn('"--steps"', runner_src)
            self.assertIn('"-1e-3"', runner_src)

            # Adversarial CLI argv normalization: `--script-arg --`, `--title --script-arg`, `--pip --pre`, whitespace `--title`
            adv_nb = os.path.join(d, "adv.ipynb")
            adv_buf = io.StringIO()
            with redirect_stdout(adv_buf):
                rc_adv = bcn.main([
                    "build",
                    "--title", "--script-arg",
                    "--pip", "--pre",
                    "--pip", "six",
                    "--code", "import sys\nprint(sys.argv[1:])",
                    "--script-arg", "--",
                    "--script-arg", "--flag",
                    "--output", adv_nb,
                ])
            self.assertEqual(rc_adv, 0)
            self.assertEqual(json.loads(adv_buf.getvalue())["title"], "--script-arg")
            with open(adv_nb, "r", encoding="utf-8") as f:
                adv_loaded = json.load(f)
            adv_runner = "".join(adv_loaded["cells"][-1]["source"])
            self.assertIn('"--", "--flag"', adv_runner)

            ws_title_nb = os.path.join(d, "fallback_title.ipynb")
            ws_buf = io.StringIO()
            with redirect_stdout(ws_buf):
                self.assertEqual(
                    bcn.main(["build", "--title", "   ", "--code", "print(1)", "--output", ws_title_nb]),
                    0,
                )
            self.assertEqual(json.loads(ws_buf.getvalue())["title"], "fallback_title")

    def test_validate_handles_indented_ipython_magics_and_catches_errors(self):
        with tempfile.TemporaryDirectory() as d:
            # 1) Notebook built by CLI passes validate
            out_nb = os.path.join(d, "valid.ipynb")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = bcn.main([
                    "build",
                    "--title", "Torch Job",
                    "--code", "print('hello')",
                    "--pip", "torch>=2.2,<3.0",
                    "--gpu", "L4",
                    "--output", out_nb,
                ])
            self.assertEqual(rc, 0)
            v_ok = bcn.validate_notebook_file(out_nb)
            self.assertTrue(v_ok["ok"], v_ok)

            # 2) External Colab notebook with indented `!` magic and `%%bash` cell magic validates cleanly
            magic_nb_path = os.path.join(d, "magics.ipynb")
            magic_nb = {
                "nbformat": 4,
                "nbformat_minor": 0,
                "metadata": {"accelerator": "GPU", "colab": {"gpuType": "T4"}},
                "cells": [
                    {
                        "cell_type": "code",
                        "execution_count": None,
                        "metadata": {},
                        "outputs": [],
                        "source": ["if True:\n", "    !nvidia-smi\n", "    %pip install -q six\n"],
                    },
                    {
                        "cell_type": "code",
                        "execution_count": 1,
                        "metadata": {},
                        "outputs": [],
                        "source": ["%%bash\n", "echo hi\n"],
                    },
                    {
                        "cell_type": "code",
                        "execution_count": 2,
                        "metadata": {},
                        "outputs": [],
                        "source": [
                            "# Leading comment before cell magic\n",
                            "%%bash\n",
                            "echo comment_ok\n",
                        ],
                    },
                    {
                        "cell_type": "code",
                        "execution_count": 3,
                        "metadata": {},
                        "outputs": [],
                        "source": [
                            "x = 1\n",
                            "if (\n",
                            "    x\n",
                            "    != 2\n",
                            "):\n",
                            "    msg = (\n",
                            "        'val=%s'\n",
                            "        % x\n",
                            "    )\n",
                            "    doc = '''line1\n",
                            "!not_a_magic'''\n",
                        ],
                    },
                ],
            }
            with open(magic_nb_path, "w", encoding="utf-8") as f:
                json.dump(magic_nb, f)
            self.assertTrue(bcn.validate_notebook_file(magic_nb_path)["ok"])

            # 3) Secret inside existing notebook returns exit code 2
            leak_nb_path = os.path.join(d, "secret_nb.ipynb")
            magic_nb["cells"][0]["source"] = ["k = 'ghp_1234567890abcdefghijklmnopqrstuvwx'\n"]
            with open(leak_nb_path, "w", encoding="utf-8") as f:
                json.dump(magic_nb, f)
            val_buf = io.StringIO()
            with redirect_stdout(val_buf):
                rc_leak = bcn.main(["validate", leak_nb_path])
            self.assertEqual(rc_leak, 2)
            self.assertNotIn("ghp_1234567890", val_buf.getvalue())


class NotebookEndToEndExecutionTests(unittest.TestCase):
    def _extract_combined_code(self, nb_path):
        with open(nb_path, "r", encoding="utf-8") as f:
            nb = json.load(f)
        chunks = []
        for cell in nb["cells"]:
            if cell["cell_type"] == "code":
                code = "".join(cell["source"])
                ast.parse(code)
                chunks.append(code)
        return "\n\n".join(chunks)

    def test_e2e_local_execution_with_bundled_module_tricky_strings_and_args(self):
        with tempfile.TemporaryDirectory() as d:
            helper_py = os.path.join(d, "helper_mod.py")
            with open(helper_py, "w", encoding="utf-8") as f:
                f.write(
                    'TRICKY = """triple-double""" + \'\'\'triple-single\'\'\' + r"\\d+\\n"\n'
                    "def compute(n):\n"
                    "    return {'n': n, 'label': '训练完成 🚀', 'tricky_len': len(TRICKY)}\n"
                )
            train_py = os.path.join(d, "train.py")
            with open(train_py, "w", encoding="utf-8") as f:
                f.write(
                    "import argparse, json, os\n"
                    "from pkg.helper_mod import compute\n"
                    "p = argparse.ArgumentParser()\n"
                    "p.add_argument('--steps', type=int, required=True)\n"
                    "args = p.parse_args()\n"
                    "res = compute(args.steps)\n"
                    "print('RESULT_LINE:', res['label'], res['n'])\n"
                    "out_dir = os.environ['UTA_OUTPUT_DIR']\n"
                    "with open(os.path.join(out_dir, 'metrics.json'), 'w', encoding='utf-8') as mf:\n"
                    "    json.dump(res, mf, ensure_ascii=False)\n"
                )

            nb_path = os.path.join(d, "job.ipynb")
            buf = io.StringIO()
            with redirect_stdout(buf):
                rc = bcn.main([
                    "build",
                    "--title", "Local Smoke Test",
                    "--bundle-file", f"{helper_py}:pkg/helper_mod.py",
                    "--script", train_py,
                    "--script-arg", "--steps",
                    "--script-arg", "42",
                    "--no-mount-drive",
                    "--output", nb_path,
                ])
            self.assertEqual(rc, 0)

            runner_py = os.path.join(d, "run_cells.py")
            with open(runner_py, "w", encoding="utf-8") as f:
                f.write(self._extract_combined_code(nb_path))

            out_dir = os.path.join(d, "outputs")
            env = dict(os.environ)
            env["UTA_OUTPUT_DIR"] = out_dir
            proc = subprocess.run(
                [sys.executable, runner_py],
                cwd=d,
                env=env,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
            self.assertIn("RESULT_LINE: 训练完成 🚀 42", proc.stdout)

            with open(os.path.join(out_dir, "metrics.json"), "r", encoding="utf-8") as f:
                metrics = json.load(f)
            self.assertEqual(metrics["n"], 42)
            self.assertEqual(metrics["label"], "训练完成 🚀")

            with open(os.path.join(out_dir, "run-manifest.json"), "r", encoding="utf-8") as f:
                manifest = json.load(f)
            self.assertEqual(manifest["status"], "succeeded")
            self.assertEqual(manifest["returncode"], 0)
            self.assertTrue(os.path.isfile(os.path.join(out_dir, "colab-run.log")))

    def test_e2e_legacy_ai_pilot_output_dir_alias_and_override(self):
        with tempfile.TemporaryDirectory() as d:
            legacy_script = os.path.join(d, "legacy_reader.py")
            with open(legacy_script, "w", encoding="utf-8") as f:
                f.write(
                    "import json, os\n"
                    "uta = os.environ['UTA_OUTPUT_DIR']\n"
                    "aip = os.environ['AI_PILOT_OUTPUT_DIR']\n"
                    "assert uta == aip, (uta, aip)\n"
                    "with open(os.path.join(aip, 'seen.json'), 'w', encoding='utf-8') as sf:\n"
                    "    json.dump({'uta': uta, 'aip': aip}, sf)\n"
                )
            nb_path = os.path.join(d, "legacy_alias.ipynb")
            with redirect_stdout(io.StringIO()):
                rc = bcn.main([
                    "build",
                    "--title", "Legacy Alias Test",
                    "--script", legacy_script,
                    "--no-mount-drive",
                    "--output", nb_path,
                ])
            self.assertEqual(rc, 0)
            runner_py = os.path.join(d, "run_alias.py")
            with open(runner_py, "w", encoding="utf-8") as f:
                f.write(self._extract_combined_code(nb_path))

            base_env = {k: v for k, v in os.environ.items() if k not in ("UTA_OUTPUT_DIR", "AI_PILOT_OUTPUT_DIR")}

            # Case 1: UTA_OUTPUT_DIR set, AI_PILOT_OUTPUT_DIR unset -> mirrored to child script.
            out1 = os.path.join(d, "out_uta_only")
            env1 = dict(base_env, UTA_OUTPUT_DIR=out1)
            r1 = subprocess.run([sys.executable, runner_py], cwd=d, env=env1, capture_output=True, text=True, timeout=30)
            self.assertEqual(r1.returncode, 0, f"STDOUT:\n{r1.stdout}\nSTDERR:\n{r1.stderr}")
            with open(os.path.join(out1, "seen.json"), "r", encoding="utf-8") as f:
                seen1 = json.load(f)
            self.assertEqual(os.path.realpath(seen1["aip"]), os.path.realpath(out1))

            # Case 2: Both UTA_OUTPUT_DIR and stale AI_PILOT_OUTPUT_DIR set -> UTA_OUTPUT_DIR wins for BOTH vars.
            out2 = os.path.join(d, "out_uta_wins")
            stale2 = os.path.join(d, "stale_ignored")
            env2 = dict(base_env, UTA_OUTPUT_DIR=out2, AI_PILOT_OUTPUT_DIR=stale2)
            r2 = subprocess.run([sys.executable, runner_py], cwd=d, env=env2, capture_output=True, text=True, timeout=30)
            self.assertEqual(r2.returncode, 0, f"STDOUT:\n{r2.stdout}\nSTDERR:\n{r2.stderr}")
            self.assertFalse(os.path.exists(stale2))
            with open(os.path.join(out2, "seen.json"), "r", encoding="utf-8") as f:
                seen2 = json.load(f)
            self.assertEqual(os.path.realpath(seen2["uta"]), os.path.realpath(out2))
            self.assertEqual(os.path.realpath(seen2["aip"]), os.path.realpath(out2))

            # Case 3: Only legacy AI_PILOT_OUTPUT_DIR set -> adopted by both UTA_OUTPUT_DIR and AI_PILOT_OUTPUT_DIR.
            out3 = os.path.join(d, "out_legacy_only")
            env3 = dict(base_env, AI_PILOT_OUTPUT_DIR=out3)
            r3 = subprocess.run([sys.executable, runner_py], cwd=d, env=env3, capture_output=True, text=True, timeout=30)
            self.assertEqual(r3.returncode, 0, f"STDOUT:\n{r3.stdout}\nSTDERR:\n{r3.stderr}")
            with open(os.path.join(out3, "seen.json"), "r", encoding="utf-8") as f:
                seen3 = json.load(f)
            self.assertEqual(os.path.realpath(seen3["uta"]), os.path.realpath(out3))
            self.assertEqual(os.path.realpath(seen3["aip"]), os.path.realpath(out3))

    def test_e2e_simulated_colab_flushes_drive_and_unassigns_on_both_success_and_crash(self):
        with tempfile.TemporaryDirectory() as d:
            # Build a fake `google.colab` package that redirects '/content/drive' into temp dir
            # via monkeypatching or records mount -> userdata -> flush_and_unmount -> unassign order!
            fake_site = os.path.join(d, "fake_site")
            colab_pkg = os.path.join(fake_site, "google", "colab")
            os.makedirs(colab_pkg)
            with open(os.path.join(fake_site, "google", "__init__.py"), "w", encoding="utf-8") as f:
                f.write("")
            with open(os.path.join(colab_pkg, "__init__.py"), "w", encoding="utf-8") as f:
                f.write(
                    "import json, os\n"
                    "def _record(ev):\n"
                    "    p = os.environ['FAKE_COLAB_TRACE']\n"
                    "    events = json.load(open(p, 'r', encoding='utf-8')) if os.path.exists(p) else []\n"
                    "    events.append(ev)\n"
                    "    with open(p, 'w', encoding='utf-8') as f:\n"
                    "        json.dump(events, f)\n"
                    "class drive:\n"
                    "    @staticmethod\n"
                    "    def mount(target):\n"
                    "        _record(f'mount:{target}')\n"
                    "    @staticmethod\n"
                    "    def flush_and_unmount():\n"
                    "        _record('flush_and_unmount')\n"
                    "class runtime:\n"
                    "    @staticmethod\n"
                    "    def unassign():\n"
                    "        _record('unassign')\n"
                    "class userdata:\n"
                    "    @staticmethod\n"
                    "    def get(name):\n"
                    "        _record(f'userdata:{name}')\n"
                    "        return 'runtime-injected-value-only'\n"
                )

            fake_drive_root = os.path.join(d, "fake_mydrive")

            def _run_simulated_colab(code_body, trace_name):
                nb_path = os.path.join(d, f"{trace_name}.ipynb")
                with redirect_stdout(io.StringIO()):
                    rc_build = bcn.main([
                        "build",
                        "--title", trace_name,
                        "--code", code_body,
                        "--drive-output-dir", f"use-them-all-artifacts/{trace_name}",
                        "--colab-secret", "MY_RUNTIME_SECRET",
                        "--output", nb_path,
                    ])
                self.assertEqual(rc_build, 0)
                combined = self._extract_combined_code(nb_path)
                # Redirect '/content' paths inside the test harness to our isolated temp directory
                combined = combined.replace("'/content/drive/MyDrive'", repr(fake_drive_root))
                combined = combined.replace("'/content/work'", repr(os.path.join(d, f"work_{trace_name}")))
                combined = combined.replace("'/content'", repr(d))

                runner_path = os.path.join(d, f"run_{trace_name}.py")
                with open(runner_path, "w", encoding="utf-8") as f:
                    f.write(combined)

                trace_path = os.path.join(d, f"{trace_name}_trace.json")
                env = dict(os.environ)
                env["PYTHONPATH"] = fake_site + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
                env["FAKE_COLAB_TRACE"] = trace_path
                proc = subprocess.run(
                    [sys.executable, runner_path],
                    cwd=d,
                    env=env,
                    capture_output=True,
                    stdin=subprocess.DEVNULL,
                    text=True,
                    encoding="utf-8",
                    timeout=30,
                )
                with open(trace_path, "r", encoding="utf-8") as f:
                    events = json.load(f)
                manifest_path = os.path.join(
                    fake_drive_root, "use-them-all-artifacts", trace_name, "run-manifest.json"
                )
                with open(manifest_path, "r", encoding="utf-8") as f:
                    manifest = json.load(f)
                return proc, events, manifest

            # Case 1: Succeeding Colab workload
            proc_ok, events_ok, manifest_ok = _run_simulated_colab(
                "import os\nassert os.environ['MY_RUNTIME_SECRET'] == 'runtime-injected-value-only'\nprint('ALL_GOOD')\n",
                "happy_run",
            )
            self.assertEqual(proc_ok.returncode, 0, proc_ok.stderr)
            self.assertEqual(
                events_ok,
                ["mount:/content/drive", "userdata:MY_RUNTIME_SECRET", "flush_and_unmount", "unassign"],
            )
            self.assertEqual(manifest_ok["status"], "succeeded")

            # Case 2: Crashing Colab workload MUST STILL write failed manifest, flush Drive, and unassign GPU!
            proc_fail, events_fail, manifest_fail = _run_simulated_colab(
                "import sys\nprint('ABOUT_TO_CRASH')\nsys.exit(7)\n",
                "crash_run",
            )
            self.assertNotEqual(proc_fail.returncode, 0)
            self.assertEqual(
                events_fail,
                ["mount:/content/drive", "userdata:MY_RUNTIME_SECRET", "flush_and_unmount", "unassign"],
            )
            self.assertEqual(manifest_fail["status"], "failed")
            self.assertEqual(manifest_fail["returncode"], 7)

            # Case 3: Interactive KeyboardInterrupt records 'interrupted' manifest WITHOUT unassigning the user's live VM
            nb_int = os.path.join(d, "interrupt_run.ipynb")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    bcn.main([
                        "build",
                        "--title", "interrupt_run",
                        "--code", "print('start')\n",
                        "--drive-output-dir", "use-them-all-artifacts/interrupt_run",
                        "--output", nb_int,
                    ]),
                    0,
                )
            int_code = self._extract_combined_code(nb_int)
            int_code = int_code.replace("'/content/drive/MyDrive'", repr(fake_drive_root))
            int_code = int_code.replace("'/content/work'", repr(os.path.join(d, "work_interrupt")))
            int_code = int_code.replace("'/content'", repr(d))
            int_code = int_code.replace(
                "for _line in _proc.stdout:",
                "raise KeyboardInterrupt()\n                for _line in _proc.stdout:",
            )
            int_runner = os.path.join(d, "run_interrupt.py")
            with open(int_runner, "w", encoding="utf-8") as f:
                f.write(int_code)
            int_trace = os.path.join(d, "interrupt_trace.json")
            env_int = dict(os.environ)
            env_int["PYTHONPATH"] = fake_site + (os.pathsep + env_int["PYTHONPATH"] if env_int.get("PYTHONPATH") else "")
            env_int["FAKE_COLAB_TRACE"] = int_trace
            proc_int = subprocess.run(
                [sys.executable, int_runner],
                cwd=d,
                env=env_int,
                capture_output=True,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertNotEqual(proc_int.returncode, 0)
            with open(int_trace, "r", encoding="utf-8") as f:
                events_int = json.load(f)
            self.assertEqual(events_int, ["mount:/content/drive"])
            self.assertNotIn("unassign", events_int)
            int_manifest_path = os.path.join(
                fake_drive_root, "use-them-all-artifacts", "interrupt_run", "run-manifest.json"
            )
            with open(int_manifest_path, "r", encoding="utf-8") as f:
                int_manifest = json.load(f)
            self.assertEqual(int_manifest["status"], "interrupted")


class V04BundleIntegrityTests(unittest.TestCase):
    def test_plugin_version_is_0_4_0(self):
        with open(os.path.join(REPO_ROOT, "plugin.json"), "r", encoding="utf-8") as f:
            manifest = json.load(f)
        self.assertEqual(manifest["version"], "0.4.0")

    def test_all_skills_have_valid_frontmatter_resolved_links_and_working_scripts(self):
        skills_root = os.path.join(REPO_ROOT, "skills")
        skill_dirs = sorted(
            d for d in os.listdir(skills_root)
            if os.path.isdir(os.path.join(skills_root, d))
        )
        expected_skills = [
            "use-them-all-colab-offload",
            "use-them-all-credits-and-media",
            "use-them-all-drive-bridge",
            "use-them-all-perks-onboarding",
        ]
        self.assertEqual(skill_dirs, expected_skills)
        with open(os.path.join(REPO_ROOT, "rules", "AGENTS.md"), "r", encoding="utf-8") as f:
            agents_rule = f.read()
        with open(os.path.join(REPO_ROOT, "README.md"), "r", encoding="utf-8") as f:
            readme_text = f.read()
        for sname in expected_skills:
            self.assertIn(sname, agents_rule, f"rules/AGENTS.md must route to {sname}")
            self.assertIn(sname, readme_text, f"README.md must document {sname}")
        link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
        for sname in skill_dirs:
            sdir = os.path.join(skills_root, sname)
            skill_md = os.path.join(sdir, "SKILL.md")
            self.assertTrue(os.path.isfile(skill_md), f"Missing {skill_md}")
            with open(skill_md, "r", encoding="utf-8") as f:
                text = f.read()
            self.assertTrue(text.startswith("---\n"), f"{skill_md} missing frontmatter")
            end_idx = text.find("\n---\n", 4)
            self.assertGreater(end_idx, 0, f"{skill_md} unclosed frontmatter")
            fm = text[4:end_idx]
            self.assertRegex(fm, rf"(?m)^name:\s*{re.escape(sname)}\s*$")
            self.assertRegex(fm, r"(?m)^description:\s*\S+")

            # Every relative Markdown link in SKILL.md must exist and be non-empty
            for target in link_re.findall(text[end_idx + 5:]):
                if "://" in target or target.startswith("#"):
                    continue
                rel = target.split("#", 1)[0]
                full = os.path.normpath(os.path.join(sdir, rel))
                self.assertTrue(os.path.isfile(full), f"Broken link {target!r} in {skill_md}")
                self.assertGreater(os.path.getsize(full), 0, f"Empty target {full}")

            # Every Python script in scripts/ must run `--help` cleanly
            scripts_dir = os.path.join(sdir, "scripts")
            if os.path.isdir(scripts_dir):
                for fname in sorted(os.listdir(scripts_dir)):
                    if fname.endswith(".py"):
                        spath = os.path.join(scripts_dir, fname)
                        r = subprocess.run(
                            [sys.executable, spath, "--help"],
                            capture_output=True,
                            stdin=subprocess.DEVNULL,
                            text=True,
                            encoding="utf-8",
                            timeout=15,
                        )
                        self.assertEqual(r.returncode, 0, f"{spath} --help failed: {r.stderr}")

    def test_no_stale_bridge_not_built_yet_claims_remain(self):
        for root, dirs, files in os.walk(REPO_ROOT):
            dirs[:] = [d for d in dirs if d not in (".git", "__pycache__", ".use-them-all", "tests")]
            for fname in files:
                if fname == ".DS_Store":
                    continue
                path = os.path.join(root, fname)
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read().lower()
                self.assertNotIn("bridge is not built yet", content, f"Stale claim in {path}")
                self.assertNotIn("automated drive bridge not built yet", content, f"Stale claim in {path}")


if __name__ == "__main__":
    unittest.main()
