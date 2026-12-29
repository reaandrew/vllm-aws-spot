"""Checks on source files that need no AWS, Terraform or GPU."""
import base64
import gzip
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INFRA = "\n".join(path.read_text() for path in sorted((ROOT / "infra").glob("*.tf")))


def render_bootstrap(share_gpu):
    source = (ROOT / "automation/activity.py").read_bytes()
    values = {
        "cluster_name": "test-cluster", "region": "eu-west-3", "table_name": "test-table", "model_name": "test-model",
        "activity_gz": base64.b64encode(gzip.compress(source)).decode(),
    }
    template = (ROOT / "infra/templates/worker.sh.tftpl").read_text()
    template = re.sub(r"%\{ if share_gpu ~\}\n(.*?)%\{ endif ~\}\n", r"\1" if share_gpu else "", template, flags=re.S)
    return re.sub(r"\$\{(\w+)\}", lambda match: values[match.group(1)], template)


class BootstrapTests(unittest.TestCase):
    def test_syntax_and_lint(self):
        for share_gpu in (False, True):
            with self.subTest(share_gpu=share_gpu):
                script = render_bootstrap(share_gpu)
                self.assertIn("ECS_CLUSTER=test-cluster\n", script)
                self.assertEqual("--default-runtime nvidia" in script, share_gpu)
                self.assertLess(len(script), 16384)
                subprocess.run(["bash", "-n"], input=script, text=True, check=True)
                if not shutil.which("shellcheck"):
                    self.skipTest("shellcheck is not installed")
                done = subprocess.run(["shellcheck", "-"], input=script, text=True, capture_output=True, check=False)
                self.assertEqual(done.returncode, 0, done.stdout)


class SecurityTests(unittest.TestCase):
    def test_api_key_is_never_persisted_or_read_back(self):
        self.assertIn('ephemeral "random_password" "api"', INFRA)
        self.assertNotIn('resource "random_password"', INFRA)
        self.assertNotRegex(INFRA, r'(data|ephemeral) "aws_secretsmanager')
        self.assertNotRegex(INFRA, r"\bsecret_string\s*=")

    def test_only_runtime_capacity_is_ignored(self):
        self.assertEqual(re.findall(r"ignore_changes\s*=\s*(.+)", INFRA), ["[desired_capacity]"])

    def test_no_nat_ssh_or_second_scaler(self):
        for banned in ("aws_nat_gateway", "aws_eip", "aws_key_pair", "aws_autoscaling_schedule", "aws_autoscaling_policy"):
            self.assertNotIn(banned, INFRA)

    def test_no_access_keys(self):
        for path in ROOT.rglob("*"):
            if path.suffix in (".tf", ".py", ".hcl", ".example", ".md", ".yml") and not {".terraform", ".venv"} & set(path.parts):
                self.assertNotRegex(path.read_text(), r"\b(AKIA|ASIA)[0-9A-Z]{16}\b", path)


if __name__ == "__main__":
    unittest.main()
