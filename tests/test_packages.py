"""Tests for the shared APT repository installer contract."""
from pathlib import Path
import os
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / "lib/packages.sh"


class PackagesTest(unittest.TestCase):
    def run_repository_helper(self, dependencies_present):
        with tempfile.TemporaryDirectory() as folder:
            stub = Path(folder)
            (stub / "apt-calls").write_text("")
            if dependencies_present:
                for name in ("curl", "gpg"):
                    path = stub / name
                    path.write_text("#!/usr/bin/env bash\nexit 7\n")
                    path.chmod(0o755)
                path_env = f"{stub}:/usr/bin:/bin"
                command_setup = ""
            else:
                # Disable Bash's command builtin so this stub makes `command -v curl`
                # report the dependency as absent while normal utilities remain usable.
                (stub / "command").write_text("#!/usr/bin/env bash\nexit 1\n")
                (stub / "command").chmod(0o755)
                path_env = f"{stub}:/usr/bin:/bin"
                command_setup = "enable -n command"
            script = f"""
source {PACKAGES}
{command_setup}
mrtk_apt_get() {{ printf '%s\\n' "$*" >> {stub / 'apt-calls'}; }}
mrtk_install_pinned_apt_repository vector https://example.invalid/key.asc AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA 'https://example.invalid stable main'
"""
            result = subprocess.run(
                ["bash", "-c", script],
                env={**os.environ, "PATH": path_env},
                capture_output=True,
                text=True,
            )
            return result, (stub / "apt-calls").read_text().splitlines()

    def test_skips_bootstrap_when_dependencies_are_present(self):
        result, calls = self.run_repository_helper(dependencies_present=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, [])

    def test_keeps_bootstrap_when_dependencies_are_missing(self):
        result, calls = self.run_repository_helper(dependencies_present=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls, ["update -y", "install -y curl gnupg ca-certificates"])

    def test_vector_key_pin(self):
        source = PACKAGES.read_text()
        self.assertIn("https://install.datadoghq.com/vector/keys/vector-packages.asc", source)
        vector_source = source[source.index("mrtk_install_pinned_apt_repository vector"):]
        fingerprint = re.search(r"^\s+'([0-9A-F ]+)' \\", vector_source, re.MULTILINE)
        self.assertIsNotNone(fingerprint)
        normalized = fingerprint.group(1).replace(" ", "")
        self.assertRegex(normalized, r"^[0-9A-F]{40}$")
        self.assertEqual(normalized, "FBC83025C7F26E39DBCCDCD9ED518768DAA61968")
        self.assertIn("E49714E41E4A57313AACFC333C9F4A9B1ACBAD72", source)
        self.assertNotIn("5F1E256061D813B125E156E8E6266D4AC0962C7D", source)

    def test_fingerprint_normalization_is_validated(self):
        source = PACKAGES.read_text()
        self.assertIn('fingerprint="${fingerprint// /}"', source)
        self.assertIn('[[ "$fingerprint" =~ ^[0-9A-F]{40}$ ]] || mrtk_die', source)


if __name__ == "__main__":
    unittest.main()
