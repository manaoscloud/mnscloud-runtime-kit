"""A missing or rejected SignalWire token must not leave apt broken on FreeSWITCH hosts."""
from pathlib import Path
import os
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ROOT / "lib/packages.sh"
TOKEN = "test-token-not-real"
SOURCES = """Types: deb deb-src
URIs: https://freeswitch.signalwire.com/repo/deb/debian-release/
Suites: bookworm
Components: main
Signed-By: /usr/share/keyrings/signalwire-freeswitch-repo.gpg
"""


class FreeswitchRepositoryTest(unittest.TestCase):
    def run_kit(self, body, *, status="401", installed=True, token=TOKEN, legacy_list=False):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            sources = work / "sources"
            sources.mkdir()
            (sources / "freeswitch.sources").write_text(SOURCES)
            if legacy_list:
                (sources / "freeswitch.list").write_text(
                    "deb [signed-by=/x.gpg] https://freeswitch.signalwire.com/repo/deb/debian-release/ bookworm main\n"
                )
            bin_dir = work / "bin"
            bin_dir.mkdir()
            stubs = {
                "curl": f'echo "$*" >> {work}/curl-args\ncat >> {work}/curl-stdin\nprintf %s "$CURL_STATUS"\n',
                "dpkg-query": 'if [[ "$INSTALLED" == 1 ]]; then printf "install ok installed"; exit 0; fi\nexit 1\n',
                "freeswitch": "exit 0\n",
            }
            for name, text in stubs.items():
                path = bin_dir / name
                path.write_text("#!/usr/bin/env bash\n" + text)
                path.chmod(0o755)
            if not installed:
                (bin_dir / "freeswitch").unlink()
            (work / "apt-calls").write_text("")
            script = f"""
set -euo pipefail
source {PACKAGES}
mrtk_detect_telephony_os() {{ MRTK_TELEPHONY_OS_ID=debian; MRTK_TELEPHONY_OS_VERSION_ID=12; MRTK_TELEPHONY_OS_CODENAME=bookworm; }}
mrtk_detect_os() {{ MRTK_OS_FAMILY=debian; }}
mrtk_apt_get() {{ printf '%s\\n' "$*" >> {work}/apt-calls; if [[ "$1" == update ]]; then return "${{UPDATE_EXIT:-0}}"; fi; }}
{body}
"""
            env = {
                **os.environ,
                "PATH": f"{bin_dir}:/usr/bin:/bin",
                "CURL_STATUS": status,
                "INSTALLED": "1" if installed else "0",
                "MNSCLOUD_FREESWITCH_SOURCES_DIR": str(sources),
                "MNSCLOUD_FREESWITCH_SIGNALWIRE_TOKEN": token,
            }
            env.pop("SIGNALWIRE_REPO_TOKEN", None)
            result = subprocess.run(["bash", "-c", script], env=env, capture_output=True, text=True)
            read = lambda p: p.read_text() if p.exists() else ""
            return {
                "result": result,
                "sources": read(sources / "freeswitch.sources"),
                "list": read(sources / "freeswitch.list"),
                "apt": read(work / "apt-calls").splitlines(),
                "curl_args": read(work / "curl-args"),
                "curl_stdin": read(work / "curl-stdin"),
            }

    def test_rejected_token_on_installed_host_disables_source_and_keeps_packages(self):
        run = self.run_kit('mrtk_install_freeswitch_package; echo "available=$MRTK_FREESWITCH_REPO_AVAILABLE"')
        self.assertEqual(run["result"].returncode, 0, run["result"].stderr)
        self.assertIn("available=0", run["result"].stdout)
        self.assertTrue(run["sources"].endswith("Enabled: no\n"))
        self.assertEqual(run["apt"], [], "no apt call may run against the rejected source")
        self.assertIn("HTTP 401", run["result"].stdout + run["result"].stderr)

    def test_token_never_on_curl_command_line(self):
        run = self.run_kit("mrtk_configure_freeswitch_repository")
        self.assertNotIn(TOKEN, run["curl_args"])
        self.assertIn(f'user = "signalwire:{TOKEN}"', run["curl_stdin"])
        self.assertIn("/dists/bookworm/InRelease", run["curl_args"])

    def test_disabling_is_idempotent_and_covers_legacy_list(self):
        run = self.run_kit(
            "mrtk_configure_freeswitch_repository; mrtk_configure_freeswitch_repository", status="403", legacy_list=True
        )
        self.assertEqual(run["result"].returncode, 0, run["result"].stderr)
        self.assertEqual(run["sources"].count("Enabled: no"), 1)
        self.assertNotRegex(run["list"], r"(?m)^deb")

    def test_missing_token_on_installed_host_disables_source(self):
        run = self.run_kit("mrtk_install_freeswitch_package", token="")
        self.assertEqual(run["result"].returncode, 0, run["result"].stderr)
        self.assertIn("Enabled: no", run["sources"])

    def test_rejected_token_without_freeswitch_still_fails_fresh_install(self):
        run = self.run_kit("mrtk_install_freeswitch_package", installed=False)
        self.assertNotEqual(run["result"].returncode, 0)
        self.assertIn("required to install FreeSWITCH", run["result"].stdout + run["result"].stderr)
        self.assertNotIn("Enabled: no", run["sources"])

    def test_install_packages_survives_a_failing_foreign_source(self):
        run = self.run_kit("UPDATE_EXIT=100 mrtk_install_packages python3")
        self.assertEqual(run["result"].returncode, 0, run["result"].stderr)
        self.assertEqual(run["apt"], ["update -y", "install -y python3"])
        self.assertIn("apt-get update reported errors", run["result"].stdout + run["result"].stderr)


if __name__ == "__main__":
    unittest.main()
