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
    def run_kit(self, body, *, status="401", installed=True, token=TOKEN, legacy_list=False, sources_text=SOURCES):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            sources = work / "sources"
            sources.mkdir()
            (sources / "freeswitch.sources").write_text(sources_text)
            (work / "auth.conf").write_text(
                "machine other.example login a password b\n"
                "machine freeswitch.signalwire.com login signalwire password old-token\n"
            )
            if legacy_list:
                (sources / "freeswitch.list").write_text(
                    "deb [signed-by=/x.gpg] https://freeswitch.signalwire.com/repo/deb/debian-release/ bookworm main\n"
                )
            bin_dir = work / "bin"
            bin_dir.mkdir()
            stubs = {
                "curl": f'echo "$*" >> {work}/curl-args\nif [[ " $* " == *" -K - "* ]]; then cat >> {work}/curl-stdin; fi\nprintf %s "$CURL_STATUS"\n',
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
                "MNSCLOUD_APT_AUTH_CONF": str(work / "auth.conf"),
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
                "auth": read(work / "auth.conf"),
            }

    def test_rejected_token_on_installed_host_disables_source_and_keeps_packages(self):
        run = self.run_kit('mrtk_install_freeswitch_package; echo "available=$MRTK_FREESWITCH_REPO_AVAILABLE"')
        self.assertEqual(run["result"].returncode, 0, run["result"].stderr)
        self.assertIn("available=0", run["result"].stdout)
        self.assertIn("Types: deb deb-src\nEnabled: no\n", run["sources"])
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

    def test_disable_marks_every_stanza_even_with_trailing_blank_line(self):
        run = self.run_kit("mrtk_configure_freeswitch_repository", sources_text=SOURCES + "\n" + SOURCES + "\n")
        self.assertEqual(run["result"].returncode, 0, run["result"].stderr)
        for stanza in [b for b in run["sources"].split("\n\n") if b.strip()]:
            self.assertIn("Types:", stanza)
            self.assertIn("Enabled: no", stanza)

    def test_accepted_token_replaces_old_auth_line_and_survives_fsget_failure(self):
        # The curl stub feeds "200" to `bash -s` instead of fsget, so the setup step fails like
        # fsget does when another apt source is broken: an installed host keeps FreeSWITCH.
        run = self.run_kit('mrtk_install_freeswitch_package; echo "available=$MRTK_FREESWITCH_REPO_AVAILABLE"', status="200")
        self.assertEqual(run["result"].returncode, 0, run["result"].stderr)
        self.assertIn("available=0", run["result"].stdout)
        self.assertNotIn("freeswitch.signalwire.com", run["auth"])
        self.assertIn("machine other.example", run["auth"])
        self.assertIn("fsget", run["result"].stdout + run["result"].stderr)

    def test_install_packages_survives_a_failing_foreign_source(self):
        run = self.run_kit("UPDATE_EXIT=100 mrtk_install_packages python3")
        self.assertEqual(run["result"].returncode, 0, run["result"].stderr)
        self.assertEqual(run["apt"], ["update -y", "install -y python3"])
        self.assertIn("apt-get update reported errors", run["result"].stdout + run["result"].stderr)


if __name__ == "__main__":
    unittest.main()
