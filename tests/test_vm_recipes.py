"""VM recipes (README.md, "VM recipes"): vms create builds a VM from $COWORKER_HOME/recipes/<vm>, vms
update runs Windows Update until nothing is left, and a project can need the VM updated within so
many days. Against stand-ins for docker, ssh, scp and ssh-keyscan, as the other VM tests are."""

import datetime
import hashlib
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

from test_deps import Case, WIN

ROOT = Path(__file__).resolve().parent.parent
VMS = str(ROOT / "libexec" / "vms")

DOCKER = """#!/bin/sh
echo "docker $*" >> "$FAKE_LOG"
case $1 in
  inspect) [ -f "$FAKE_UP" ] && echo true || { [ -f "$FAKE_EXISTS" ] || exit 1; echo false; } ;;
  start|run) touch "$FAKE_UP" "$FAKE_EXISTS" ;;
  stop) rm -f "$FAKE_UP" ;;
  rm) rm -f "$FAKE_EXISTS" ;;
esac
"""
# ssh ... COMMAND: answers while FAKE_UP exists, as the Windows guest would
SSH = """#!/bin/sh
for last; do :; done
[ -f "$FAKE_UP" ] || { echo "ssh: connect to host: Connection refused" >&2; exit 255; }
printf 'ssh %s\\n' "$last" >> "$FAKE_LOG"
case $last in
  "echo up") echo up ;;
  *ssh_host_*) printf 'ssh-ed25519 AAAAguestkey\\r\\n' ;;
  *Get-Content*update.result*)
    if [ -f "$FAKE_RESULTS" ] && [ -s "$FAKE_RESULTS" ]; then
      head -1 "$FAKE_RESULTS"; sed -i 1d "$FAKE_RESULTS"
    fi ;;
  *CurrentBuild*)
    if [ -s "$FAKE_BUILDS" ]; then printf '%s\\r\\n' "$(head -1 "$FAKE_BUILDS")"; [ "$(wc -l < "$FAKE_BUILDS")" -gt 1 ] && sed -i 1d "$FAKE_BUILDS"
    else printf '10.0.19045.6456\\r\\n'; fi ;;
  *Get-Content*msu.result*) echo "$FAKE_MSU" ;;
  *SSH_CONNECTION*) printf '%s\\r\\n' "${FAKE_FROM-172.17.0.1 51234 172.30.0.2 22}" | cut -d' ' -f1 ;;
  *Get-Content*settings.result*) echo "${FAKE_SETTINGS:-DONE reboot=0 changed=none}" ;;
  *-Command\ -) cat > /dev/null; printf '%s\\r\\n' "$FAKE_GUEST" ;;
  *) ;;
esac
"""
KEYSCAN = """#!/bin/sh
echo "[127.0.0.1]:2222 ssh-ed25519 AAAAguestkey"
echo "[127.0.0.1]:2222 ssh-rsa AAAAnotnamedbytheguest"
"""
SCP = """#!/bin/sh
echo "scp $*" >> "$FAKE_LOG"
"""


@unittest.skipUnless(shutil.which("flock") and shutil.which("ssh-keygen"), "needs flock and ssh-keygen")
class Recipes(Case):
    def setUp(self):
        super().setUp()
        stubs = self.tmp / "stubs"
        for name, text in (("docker", DOCKER), ("ssh", SSH), ("ssh-keyscan", KEYSCAN), ("scp", SCP)):
            (stubs / name).write_text(text)
            (stubs / name).chmod(0o755)
        self.env.update(COWORKER_SSH=str(stubs / "ssh"), COWORKER_SCP=str(stubs / "scp"),
                        COWORKER_SSH_KEYSCAN=str(stubs / "ssh-keyscan"), FAKE_UP=str(self.tmp / "up"),
                        FAKE_EXISTS=str(self.tmp / "exists"), FAKE_RESULTS=str(self.tmp / "results"), FAKE_BUILDS=str(self.tmp / "builds"),
                        FAKE_MSU="DONE exit=3010",
                        FAKE_GUEST="10.0.19045.6456|22H2|Windows 10 Pro", COWORKER_VM_POLL="0.05", COWORKER_VM_UPDATE_WAIT="5",
                        COWORKER_VM_REBOOT_PAUSE="0", COWORKER_VM_BOOT_WAIT="5", COWORKER_VM_INSTALL_WAIT="5")
        shutil.copytree(ROOT / "vms", self.home / "recipes")
        zipfile = self.tmp / "OpenSSH-Win64.zip"
        zipfile.write_bytes(b"not really a zip")
        recipe = self.home / "recipes" / "win10" / "recipe.env"
        text = recipe.read_text()
        text = text.replace(text.split("OPENSSH_URL=")[1].split("\n")[0], f"file://{zipfile}")
        text = text.replace(text.split("OPENSSH_SHA256=")[1].split("\n")[0], hashlib.sha256(b"not really a zip").hexdigest())
        msu = self.tmp / "kb.msu"
        msu.write_bytes(b"a cumulative update")
        text = text.replace(text.split("LCU_URL=")[1].split("\n")[0], f"file://{msu}")
        text = text.replace(text.split("LCU_SHA256=")[1].split("\n")[0], hashlib.sha256(b"a cumulative update").hexdigest())
        recipe.write_text(text)
        self.vm = self.home / "vms" / "win10"

    def vms(self, *args, rc=None, **env):
        res = subprocess.run(["sh", VMS, *args], capture_output=True, text=True, timeout=120, env={**self.env, **env})
        if rc is not None:
            self.assertEqual(res.returncode, rc, res.stdout + res.stderr)
        return res

    def log(self):
        p = Path(self.env["FAKE_LOG"])
        return p.read_text() if p.exists() else ""

    # -- vms create -----------------------------------------------------------------------------

    def test_create_is_a_human_call(self):
        res = self.vms("create", "win10", rc=3)
        self.assertIn("vms create win10 --yes", res.stderr)
        self.assertFalse(self.vm.exists())
        self.assertNotIn("docker", self.log())

    def test_create_without_a_recipe_says_so(self):
        self.assertIn("no recipe for nosuch", self.vms("create", "nosuch", "--yes", rc=1).stderr)

    def test_create_builds_the_vm_from_the_recipe(self):
        (self.vm / "storage").mkdir(parents=True)
        (self.vm / "storage" / "data.img").write_text("the old disk")
        (self.vm / "password.txt").write_text("kept\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        out = self.vms("create", "win10", "--yes", rc=0).stdout
        self.assertIn("up to date, build 10.0.19045.6456", out)
        env = (self.vm / "vm.env").read_text()
        self.assertIn("VM_SSH_USER=tester", env)
        self.assertIn("VM_CONTAINER=coworker-win10", env)
        self.assertEqual((self.vm / "password.txt").read_text(), "kept\n")
        self.assertEqual((self.vm / "oem" / "authorized_key.pub").read_text(), (self.vm / "vm_key.pub").read_text())
        self.assertEqual((self.vm / "known_hosts").read_text().strip(), "[127.0.0.1]:2222 ssh-ed25519 AAAAguestkey")
        olds = [p for p in self.vm.iterdir() if p.name.startswith("storage-") and p.name.endswith("-old")]
        self.assertEqual(len(olds), 1)
        self.assertEqual((olds[0] / "data.img").read_text(), "the old disk")
        self.assertTrue((self.vm / "storage" / "vmctl.py").exists())
        self.assertEqual((self.vm / "updated").read_text().split()[1], "10.0.19045.6456")
        self.assertIn("built from the recipe", (self.vm / "history").read_text())
        log = self.log()
        self.assertIn("docker run -d --name coworker-win10", log)
        self.assertIn("dockurr/windows@sha256:", log)
        self.assertIn("-e USERNAME=tester", log)
        self.assertIn("-e TZ=UTC", log)                                    # the hardware clock settings.ps1 calls UTC
        self.assertIn("docker stop -t 120 coworker-win10", log)
        self.assertFalse(Path(self.env["FAKE_UP"]).exists())              # left stopped
        self.assertEqual((self.home / "vms" / "win10.lock").read_text(), "")    # the lock is let go

    def test_create_refuses_an_openssh_zip_the_recipe_doesnt_pin(self):
        recipe = self.home / "recipes" / "win10" / "recipe.env"
        recipe.write_text(recipe.read_text().replace("OPENSSH_SHA256=", "OPENSSH_SHA256=0" * 1 + "0" * 63 + "#"))
        res = self.vms("create", "win10", "--yes")
        self.assertNotEqual(res.returncode, 0)
        self.assertNotIn("docker run", self.log())

    # -- vms update -----------------------------------------------------------------------------

    def built(self):
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        self.vms("create", "win10", "--yes", rc=0)
        Path(self.env["FAKE_LOG"]).write_text("")
        (self.vm / "updated").unlink()

    def test_update_installs_restarts_and_rounds_again_until_nothing_is_left(self):
        self.built()
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=3 failed=0 reboot=1\nDONE installed=1 failed=0 reboot=0\n"
                                                  "DONE installed=0 failed=0 reboot=0\n")
        out = self.vms("update", "win10", rc=0).stdout
        self.assertIn("round 3", out)
        self.assertIn("restarting", out)
        log = self.log()
        self.assertIn("docker start coworker-win10", log)
        self.assertEqual(log.count("schtasks /run /tn coworker-update"), 3)
        self.assertIn("/ru SYSTEM", log)
        self.assertIn("shutdown /r", log)
        self.assertIn("docker stop", log)                                   # it started it, so it stops it
        self.assertEqual((self.vm / "updated").read_text().split(), [str(datetime.date.today()), "10.0.19045.6456"])

    def test_update_makes_the_recipes_settings_first_and_restarts_for_them(self):
        self.built()
        (self.vm / "settings.ps1").unlink()                                # a VM from before the recipe had it
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        out = self.vms("update", "win10", rc=0, FAKE_SETTINGS="DONE reboot=1 changed=EnableLUA").stdout
        self.assertIn("win10: settings: DONE reboot=1 changed=EnableLUA", out)
        self.assertIn("restarting, as its settings ask", out)
        log = self.log()
        self.assertIn("C:/coworker/settings.ps1", log)                     # copied to the guest
        self.assertIn("/tn coworker-settings /tr 'powershell -NoProfile -ExecutionPolicy Bypass -File C:\\coworker\\settings.ps1 172.17.0.1'", log)   # the address its SSH session came from
        self.assertIn("/ru SYSTEM", log)
        self.assertLess(log.index("schtasks /run /tn coworker-settings"), log.index("shutdown /r"))
        self.assertLess(log.index("shutdown /r"), log.index("schtasks /run /tn coworker-update"))

    def test_update_restarts_for_no_setting_that_is_already_made(self):
        self.built()
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        out = self.vms("update", "win10", rc=0).stdout
        self.assertIn("win10: settings: DONE reboot=0 changed=none", out)
        self.assertNotIn("shutdown /r", self.log())

    def test_update_stops_when_the_settings_cant_be_made(self):
        self.built()
        res = self.vms("update", "win10", rc=1, FAKE_SETTINGS="FAILED Access is denied")
        self.assertIn("its settings couldn't be made (FAILED Access is denied)", res.stderr)
        self.assertNotIn("coworker-update", self.log())
        self.assertFalse((self.vm / "updated").exists())

    # -- the recipe's settings (settings.ps1), as far as they can be read without a Windows ---------

    def settings(self):
        return (ROOT / "vms" / "win10" / "settings.ps1").read_text()

    def test_setup_runs_the_settings_the_update_does(self):
        self.assertIn("-File C:\\OEM\\settings.ps1", (ROOT / "vms" / "win10" / "oem" / "install.bat").read_text())
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        self.vms("create", "win10", "--yes", rc=0)
        self.assertEqual((self.vm / "oem" / "settings.ps1").read_text(), self.settings())   # C:\OEM's
        self.assertEqual((self.vm / "settings.ps1").read_text(), self.settings())
        self.assertIn("schtasks /run /tn coworker-settings", self.log())

    def test_settings_turn_uac_on_with_no_prompt_for_an_administrator(self):
        text = self.settings()
        self.assertIn("Set-Dword $uac 'EnableLUA' 1", text)
        self.assertIn("Set-Dword $uac 'ConsentPromptBehaviorAdmin' 0", text)
        self.assertNotIn("EnableLUA", (ROOT / "vms" / "win10" / "oem" / "install.bat").read_text())   # one place sets it

    def test_settings_tell_windows_its_hardware_clock_is_utc(self):
        self.assertIn("Set-Dword $tz 'RealTimeIsUniversal' 1) { $changed += 'RealTimeIsUniversal'; Set-RestartNeeded }", self.settings())

    def test_settings_exempt_the_host_from_sshds_penalties_before_any_match_block(self):
        text = self.settings()
        self.assertIn('$line = "PerSourcePenaltyExemptList $HostAddress"', text)
        self.assertIn("if (-not $placed -and $l -match '^\\s*Match\\s') { $new += $line; $placed = $true }", text)
        self.assertIn("'-t', '-f'", text)                                  # sshd checks the file before it's restarted

    def test_update_stops_when_an_ssh_session_doesnt_say_where_it_comes_from(self):
        self.built()
        for said in ("", "not an address; rm -rf"):
            res = self.vms("update", "win10", rc=1, FAKE_FROM=said)
            self.assertIn("doesn't say the address it comes from", res.stderr)
        self.assertNotIn("schtasks", self.log())

    def test_update_fails_on_updates_that_keep_failing(self):
        self.built()
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=2 reboot=0\n")
        self.assertIn("keep failing", self.vms("update", "win10", rc=1).stderr)
        self.assertFalse((self.vm / "updated").exists())

    def test_update_reports_a_failed_round(self):
        self.built()
        Path(self.env["FAKE_RESULTS"]).write_text("FAILED 0x8024402c\n")
        self.vms("update", "win10", rc=1)

    def test_update_installs_the_recipes_last_cumulative_update_when_the_build_is_older(self):
        self.built()
        Path(self.env["FAKE_BUILDS"]).write_text("10.0.19045.3803\n10.0.19045.6456\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        out = self.vms("update", "win10", rc=0).stdout
        self.assertIn("build 10.0.19045.3803; installing kb.msu (build 10.0.19045.6456)", out)
        self.assertIn("DONE exit=3010", out)
        log = self.log()
        self.assertIn("kb.msu", log)                                      # copied to the guest
        self.assertIn("schtasks /run /tn coworker-msu", log)
        self.assertIn("shutdown /r", log)                                 # 3010: a restart
        self.assertTrue((self.vm / "updates" / "kb.msu").exists())       # kept for the next build
        self.assertEqual((self.vm / "updated").read_text().split()[1], "10.0.19045.6456")

    def test_update_refuses_to_call_a_build_older_than_the_recipes_up_to_date(self):
        self.built()
        Path(self.env["FAKE_BUILDS"]).write_text("10.0.19045.3803\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        res = self.vms("update", "win10", rc=1, FAKE_MSU="DONE exit=2359302")   # "already installed", yet older
        self.assertIn("older than the recipe's 10.0.19045.6456", res.stderr)
        self.assertFalse((self.vm / "updated").exists())

    def test_update_stops_when_the_cumulative_update_fails(self):
        self.built()
        Path(self.env["FAKE_BUILDS"]).write_text("10.0.19045.3803\n")
        res = self.vms("update", "win10", rc=1, FAKE_MSU="DONE exit=-2145124329")
        self.assertIn("didn't install (DONE exit=-2145124329)", res.stderr)

    # -- a project's need: updated within so many days -------------------------------------------

    def run_vm(self, d, rc):
        return subprocess.run(["sh", VMS, "run", "win10", d, "--", "true"], capture_output=True, text=True,
                              timeout=60, env=self.env)

    def test_vms_run_holds_the_vm_to_its_projects_freshness(self):
        self.built()
        a = self.project("one", {"vms": {"win10": {"os": {**WIN, "updated_within_days": 30}}}})
        b = self.project("two", {"vms": {"win10": {"os": {**WIN, "updated_within_days": 5}}}})
        res = self.run_vm(a, 69)
        self.assertEqual(res.returncode, 69, res.stdout + res.stderr)
        self.assertIn("never fully updated", res.stderr)
        today = datetime.date.today()
        (self.vm / "updated").write_text(f"{today - datetime.timedelta(days=10)} 10.0.19045.6456\n")
        self.assertEqual(self.run_vm(a, 0).returncode, 0)
        res = self.run_vm(b, 69)                                 # the stricter claim now holds for both
        self.assertEqual(res.returncode, 69, res.stdout + res.stderr)
        self.assertIn("last fully updated 10 days ago, not within 5 (vms update win10)", res.stderr)
        (self.vm / "updated").write_text(f"{today} 10.0.19045.6456\n")
        self.assertEqual(self.run_vm(a, 0).returncode, 0)

    def test_updated_within_days_is_a_whole_number(self):
        for bad in (0, "7", 1.5, True):
            d = self.project("one", {"vms": {"win10": {"os": {**WIN, "updated_within_days": bad}}}})
            self.deps("check", "--no-network", d, rc=2)


if __name__ == "__main__":
    unittest.main()
