"""VM recipes (README.md, "VM recipes"): vms create builds a VM from $COWORKER_HOME/recipes/<vm>, vms
update runs Windows Update until nothing is left, and a project can need the VM updated within so
many days. And a VM's baseline (README.md, "A VM's baseline"): saved by vms create, vms update and vms
baseline, restored by vms run before it starts a stopped VM. Against stand-ins for docker, ssh, scp,
ssh-keyscan and cp (the reflink copy), as the other VM tests are."""

import datetime
import fcntl
import hashlib
import json
import os
import pty
import re
import select
import signal
import shutil
import subprocess
import termios
import time
import sys
import unittest
from pathlib import Path

from test_deps import Case, WIN

ROOT = Path(__file__).resolve().parent.parent
VMS = str(ROOT / "libexec" / "vms")

DOCKER = """#!/bin/sh
echo "docker $*" >> "$FAKE_LOG"
case $1 in
  inspect)                                        # vms' format: the state, the restart policy, when it was last started,
                                                  # and its image: the ID, and the reference docker run was given
    n=$(( $(cat "$FAKE_LOG.inspects" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FAKE_LOG.inspects"
    [ "$n" != "${FAKE_UP_AT_INSPECT:-}" ] || touch "$FAKE_UP"       # something outside vms starts the container
    [ -z "${FAKE_INSPECT_FAILS:-}" ] || { echo "Cannot connect to the Docker daemon" >&2; exit 1; }
    if [ -f "$FAKE_UP" ]; then s=running
    elif [ -f "$FAKE_EXISTS" ]; then s=exited
    else echo "Error: No such object" >&2; exit 1; fi
    ref=${FAKE_IMAGE_REF:-$(cat "$FAKE_EXISTS.image" 2>/dev/null)}
    echo "${FAKE_STATUS:-$s}|${FAKE_POLICY-no}|T$(cat "$FAKE_EXISTS.started" 2>/dev/null || echo 0)|${FAKE_IMAGE_ID:-${ref#*@}}|$ref" ;;
  logs)                                           # logs --since T<n> NAME: the lines written since start number n
    [ -z "${FAKE_NO_LOGS:-}" ] || { echo "Error response from daemon: configured logging driver does not support reading" >&2; exit 1; }
    since=0; [ "$2" != --since ] || since=${3#T}
    while read -r n line; do [ "$n" -lt "$since" ] || echo "$line"; done < "$FAKE_EXISTS.log" 2>/dev/null ;;
  run) touch "$FAKE_UP" "$FAKE_EXISTS"; : > "$FAKE_EXISTS.log"; echo 1 > "$FAKE_EXISTS.started"
    for a; do :; done; echo "$a" > "$FAKE_EXISTS.image"            # a new container installs a disk into what's mounted as /storage
    for a; do case $a in *:/storage) echo "a new disk" > "${a%:/storage}/data.img"; echo "its variables" > "${a%:/storage}/windows.vars" ;; esac; done ;;
  start) [ -z "${FAKE_NO_START:-}" ] || exit 1; touch "$FAKE_UP" "$FAKE_EXISTS"
    echo $(( $(cat "$FAKE_EXISTS.started" 2>/dev/null || echo 0) + 1 )) > "$FAKE_EXISTS.started" ;;
  stop) [ -z "${FAKE_NO_STOP:-}" ] || exit 1
    # What the pinned image logs as it ends, in its own words (gracefulShutdown and finish in its
    # /run/power.sh, waitForShutdown and forceKillQemu in /run/utils.sh; its wait is 105 s, of which it
    # counts 100 and sends SIGTERM at 95), each line under the start's number. FAKE_END says how it ends:
    #   (unset)  the guest shuts down when asked
    #   forced   it doesn't: the image ends it, and then says "Shutdown completed!" all the same
    #   killed   the container is killed (docker's kill when a stop times out, the OOM killer, power
    #            loss): the image logs nothing
    #   crashed  QEMU ends by itself, with no stop asked
    if [ -f "$FAKE_UP" ]; then
      n=$(cat "$FAKE_EXISTS.started" 2>/dev/null || echo 0)
      say() { echo "$n $1" >> "$FAKE_EXISTS.log"; }
      case ${FAKE_END:-}${FAKE_STOP_LINES:+lines} in
        lines) printf '%s\n' "$FAKE_STOP_LINES" | while read -r l; do say "$l"; done ;;   # the test's own
        killed) ;;
        crashed) say "❯ ERROR: QEMU exited unexpectedly!" ;;
        *) say ""; say "❯ Received SIGTERM signal, sending ACPI shutdown signal..."
           say "❯ Waiting for Windows to shut down... (1/100)"
           if [ "${FAKE_END:-}" = forced ]; then
             say "❯ Waiting for Windows to shut down... (94/100)"
             say "❯ Windows is still running, sending SIGTERM... (95/100)"
             say "❯ ERROR: Forcefully terminating Windows, reason: SIGTERM..."
           fi
           say ""; say "❯ Shutdown completed!" ;;
      esac
    fi
    rm -f "$FAKE_UP" ;;
  rm) rm -f "$FAKE_EXISTS" "$FAKE_EXISTS.log" "$FAKE_EXISTS.started" "$FAKE_EXISTS.image" ;;
esac
"""
# ssh ... COMMAND: answers while FAKE_UP exists, as the Windows guest would
SSH = r"""#!/bin/sh
for last; do :; done
[ -f "$FAKE_UP" ] || { echo "ssh: connect to host: Connection refused" >&2; exit 255; }
printf 'ssh %s\n' "$last" >> "$FAKE_LOG"
case $last in
  "echo up") echo up ;;
  *ssh_host_*) printf 'ssh-ed25519 AAAAguestkey\r\n' ;;
  *Get-Content*update.result*)
    if [ -f "$FAKE_RESULTS" ] && [ -s "$FAKE_RESULTS" ]; then
      head -1 "$FAKE_RESULTS"; sed -i 1d "$FAKE_RESULTS"
    fi ;;
  *CurrentBuild*)
    if [ -s "$FAKE_BUILDS" ]; then printf '%s\r\n' "$(head -1 "$FAKE_BUILDS")"; [ "$(wc -l < "$FAKE_BUILDS")" -gt 1 ] && sed -i 1d "$FAKE_BUILDS"
    else printf '10.0.19045.6456\r\n'; fi ;;
  *Get-Content*msu.result*) echo "$FAKE_MSU" ;;
  *SSH_CONNECTION*) printf '%s\r\n' "${FAKE_FROM-172.17.0.1 51234 172.30.0.2 22}" | cut -d' ' -f1 ;;
  *Get-Content*settings.result*) echo "${FAKE_SETTINGS:-DONE reboot=0 changed=none}" ;;
  *-Command\ -) cat > /dev/null; printf '%s\r\n' "$FAKE_GUEST" ;;
  *"schtasks /run /tn coworker-update"*) [ -z "${FAKE_DISK:-}" ] || echo "updated" >> "$FAKE_DISK" ;;   # an update changes the disk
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
# ps -o tpgid= -o pgid= -p PID: the machine's own, unless FAKE_PS says which group the terminal reads for and
# which is vms' ("4242 4343": vms in a terminal's background)
PS = """#!/bin/sh
[ -z "${FAKE_PS:-}" ] || { echo "$FAKE_PS"; exit 0; }
exec env PATH=/usr/bin:/bin ps "$@"
"""
# cp --reflink=always --preserve=... FROM TO: a plain copy, unless
# the filesystem is to have no reflink (FAKE_NO_REFLINK) or FROM is the file whose copy is to fail
# part way (FAKE_CP_FAIL, a part of its path). FAKE_SAVED_BLOCKED: the note "saved" can't be written
# beside the copy (a folder is in its place)
CP = """#!/bin/sh
echo "cp $*" >> "$FAKE_LOG"
if [ "$1" = --reflink=always ] && [ -n "${FAKE_NO_REFLINK:-}" ]; then
  : > "$4"; echo "cp: failed to clone '$4' from '$3': Operation not supported" >&2; exit 1
fi
case ${FAKE_SAVED_BLOCKED:+$4} in */baseline.new/*) mkdir -p "$(dirname "$4")/saved" ;; esac
case $3 in *"${FAKE_CP_FAIL:-//}"*) echo "half of it" > "$4"; echo "cp: error writing '$4': No space left on device" >&2; exit 1 ;; esac
exec cp "$3" "$4"
"""


@unittest.skipUnless(shutil.which("flock") and shutil.which("ssh-keygen"), "needs flock and ssh-keygen")
class Recipes(Case):
    def setUp(self):
        super().setUp()
        stubs = self.tmp / "stubs"
        for name, text in (("docker", DOCKER), ("ssh", SSH), ("ssh-keyscan", KEYSCAN), ("scp", SCP), ("fake-cp", CP), ("ps", PS)):
            (stubs / name).write_text(text)
            (stubs / name).chmod(0o755)
        self.env.update(COWORKER_SSH=str(stubs / "ssh"), COWORKER_SCP=str(stubs / "scp"),
                        COWORKER_SSH_KEYSCAN=str(stubs / "ssh-keyscan"), COWORKER_CP=str(stubs / "fake-cp"),
                        FAKE_UP=str(self.tmp / "up"),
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

    def test_the_tests_sources_compile_without_a_warning(self):
        """A stand-in's shell text with a backslash Python doesn't know (\\ before a space, say) is a SyntaxWarning
        today and an error in a later Python: such a string is a raw one."""
        for source in sorted((ROOT / "tests").glob("*.py")):
            res = subprocess.run([sys.executable, "-W", "error", "-c", "import sys; compile(open(sys.argv[1]).read(), sys.argv[1], 'exec')",
                                  str(source)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)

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

    # -- a VM's baseline ------------------------------------------------------------------------

    def disk(self, where="storage"):
        return (self.vm / where / "data.img").read_text()

    def use(self, *opts, cmd=None, rc=0, project="one", **env):
        """A project's run on win10: COMMAND writes the disk it found into "seen", then leaves its own mark on it."""
        d = self.project(project, {"vms": {"win10": {"os": WIN}}})
        cmd = cmd or ["sh", "-c", f'cat "$VM_HOME/storage/data.img" > {self.tmp}/seen; echo "left by a run" >> "$VM_HOME/storage/data.img"']
        return self.vms("run", "win10", d, *opts, "--", *cmd, rc=rc, **env)

    def test_create_saves_the_baseline_and_keeps_the_old_one_with_the_old_disk(self):
        (self.vm / "storage").mkdir(parents=True)
        (self.vm / "storage" / "data.img").write_text("the old disk")
        (self.vm / "baseline").mkdir()
        (self.vm / "baseline" / "data.img").write_text("the old baseline")
        (self.vm / "baseline" / "saved").write_text("2026-01-01 00:00 UTC  by vms create\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        out = self.vms("create", "win10", "--yes", rc=0, FAKE_DISK=str(self.vm / "storage" / "data.img")).stdout
        self.assertIn("win10: baseline saved (data.img windows.vars)", out)
        self.assertEqual(self.disk("baseline"), "a new disk\nupdated\n")       # as create's update left it
        self.assertEqual((self.vm / "baseline" / "windows.vars").read_text(), "its variables\n")
        self.assertIn("by vms create", (self.vm / "baseline" / "saved").read_text())
        self.assertEqual(sorted(p.name for p in (self.vm / "baseline").iterdir()), ["data.img", "saved", "windows.vars"])
        old = [p for p in self.vm.iterdir() if p.name.endswith("-old")][0]
        self.assertEqual((old / "baseline" / "data.img").read_text(), "the old baseline")
        log = self.log()
        self.assertIn(f"cp --reflink=always --preserve=mode,timestamps {self.vm}/storage/data.img", log)
        self.assertLess(log.index("docker stop -t 120 coworker-win10"), log.index("cp --reflink=always"))   # saved from a stopped VM
        self.assertIn("baseline saved by vms create", (self.vm / "history").read_text())

    def test_update_starts_from_the_baseline_and_saves_the_next_one(self):
        self.built()
        with (self.vm / "storage" / "data.img").open("a") as f:
            f.write("left by a run\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        out = self.vms("update", "win10", rc=0, FAKE_DISK=str(self.vm / "storage" / "data.img")).stdout
        self.assertIn("win10: restored to its baseline of", out)
        self.assertEqual(self.disk("baseline"), "a new disk\nupdated\n")       # the update, and nothing a run left
        self.assertIn("by vms update", (self.vm / "baseline" / "saved").read_text())
        self.assertFalse(Path(self.env["FAKE_UP"]).exists())
        self.use()
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\nupdated\n")

    def test_update_refuses_a_running_vm_whose_state_it_would_save(self):
        self.built()
        Path(self.env["FAKE_UP"]).touch()
        res = self.vms("update", "win10", rc=1)
        self.assertIn("win10 is running: vms update starts from its baseline", res.stderr)
        self.assertNotIn("schtasks", self.log())
        self.assertNotIn("cp ", self.log())
        self.assertTrue(Path(self.env["FAKE_UP"]).exists())               # and it's left running

    def test_update_of_a_vm_whose_recipe_names_no_baseline_takes_it_running_and_saves_nothing(self):
        self.built()
        recipe = self.home / "recipes" / "win10" / "recipe.env"
        recipe.write_text("".join(line for line in recipe.read_text().splitlines(True) if not line.startswith("BASELINE=")))
        was = (self.vm / "baseline" / "saved").read_text()
        Path(self.env["FAKE_UP"]).touch()
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        self.vms("update", "win10", rc=0)
        log = self.log()
        self.assertIn("schtasks /run /tn coworker-update", log)
        for word in ("cp --reflink", "docker start", "docker stop"):
            self.assertNotIn(word, log)
        self.assertTrue(Path(self.env["FAKE_UP"]).exists())               # found running, left running
        self.assertEqual((self.vm / "baseline" / "saved").read_text(), was)
        Path(self.env["FAKE_UP"]).unlink()                                 # and found stopped: started, stopped, not restored
        Path(self.env["FAKE_LOG"]).write_text("")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        out = self.vms("update", "win10", rc=0).stdout
        self.assertNotIn("baseline", out)
        self.assertIn("docker stop", self.log())
        self.assertNotIn("cp --reflink", self.log())

    def test_update_never_saves_a_first_baseline(self):
        self.built()
        shutil.rmtree(self.vm / "baseline")                                # a VM from before it had one
        (self.vm / "storage" / "data.img").write_text("a disk with the runs' leftovers\n")
        for up in (False, True):                                           # found stopped, then found running
            Path(self.env["FAKE_UP"]).touch() if up else None
            Path(self.env["FAKE_LOG"]).write_text("")
            Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
            out = self.vms("update", "win10", rc=0).stdout
            self.assertIn("up to date, build 10.0.19045.6456", out)        # it does its work
            self.assertIn("win10 has no baseline, and vms update doesn't make the first one", out)
            self.assertIn("vms baseline win10 --yes -- COMMAND", out)
            self.assertNotIn("cp --reflink", self.log())
            self.assertEqual([p.name for p in self.vm.iterdir() if p.name.startswith("baseline")], [])
            self.assertEqual((self.vm / "updated").read_text().split()[0], str(datetime.date.today()))
            self.assertEqual("docker start" in self.log(), not up)         # as it was found: started and stopped,
            self.assertEqual(Path(self.env["FAKE_UP"]).exists(), up)       # or left running
        Path(self.env["FAKE_UP"]).unlink()
        self.assertEqual(self.disk(), "a disk with the runs' leftovers\n")
        self.save()                                                        # the first one is a human's
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        self.vms("update", "win10", rc=0, FAKE_DISK=str(self.vm / "storage" / "data.img"))
        self.assertIn("by vms update", (self.vm / "baseline" / "saved").read_text())   # and update keeps it from then on

    def test_an_update_whose_baseline_cant_be_saved_isnt_called_up_to_date(self):
        self.built()
        (self.vm / "updated").write_text("2026-01-01 10.0.19045.6456\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        res = self.vms("update", "win10", rc=1, FAKE_CP_FAIL="storage/windows.vars", FAKE_DISK=str(self.vm / "storage" / "data.img"))
        self.assertIn("the next run restores the one from before this update", res.stderr)
        self.assertEqual((self.vm / "updated").read_text(), "2026-01-01 10.0.19045.6456\n")   # what a run will start from
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertIn("by vms create", (self.vm / "baseline" / "saved").read_text())
        self.assertFalse((self.vm / "baseline.new").exists())

    def test_a_baseline_whose_note_cant_be_written_isnt_saved_and_the_last_one_stays(self):
        self.built()
        was = (self.vm / "baseline" / "saved").read_text()
        res = self.save("with the tools installed", rc=1, FAKE_SAVED_BLOCKED="1")
        self.assertIn("couldn't write", res.stderr)
        self.assertNotIn("baseline saved", res.stdout)
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertEqual((self.vm / "baseline" / "saved").read_text(), was)
        self.assertEqual(sorted(p.name for p in self.vm.iterdir() if p.name.startswith("baseline")), ["baseline"])
        self.assertNotIn("vms baseline", (self.vm / "history").read_text())

    # -- vms baseline VM --yes -- COMMAND: what every project needs, into the baseline in one step ----

    def save(self, text=None, rc=0, **env):
        """The save by hand, vms baseline win10 --yes -- COMMAND: COMMAND leaves TEXT as the guest's disk, or is true."""
        cmd = ["true"] if text is None else ["sh", "-c", f'echo "{text}" > "$VM_HOME/storage/data.img"']
        return self.vms("baseline", "win10", "--yes", "--", *cmd, rc=rc, **env)

    def tools(self, *extra):
        """A COMMAND that installs something in the guest: it notes the disk it found and how it reaches the VM."""
        return ["--", "sh", "-c", f'cat "$VM_HOME/storage/data.img" > {self.tmp}/found; echo "$COWORKER_VM_LOCKED $VM_SSH_PORT $VM_SSH_USER $VM_SSH_KEY" > {self.tmp}/env; '
                                  'echo "the tools" >> "$VM_HOME/storage/data.img"; ' + "".join(extra)]

    def test_baseline_with_a_command_is_a_human_call_and_needs_its_command(self):
        self.built()
        res = self.vms("baseline", "win10", *self.tools(), rc=3)
        self.assertIn("vms baseline win10 --yes -- COMMAND", res.stderr)
        self.assertEqual(self.log(), "")
        self.assertFalse((self.tmp / "found").exists())
        self.vms("baseline", "win10", "--yes", "--", rc=2)
        self.vms("baseline", "win10", "--yes", "sh", rc=2)                 # COMMAND comes after --
        for plain in (["--yes"], []):                                      # and there is no save without one:
            res = self.vms("baseline", "win10", *plain, rc=2, COWORKER_UNATTENDED="1")   # a disk as someone left it isn't saved
            self.assertIn("a baseline is saved by hand only at the end of a COMMAND run in the VM", res.stderr)
            self.assertIn('"true" changes nothing', res.stderr)
        self.assertEqual(self.log(), "")
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertIn("by vms create", (self.vm / "baseline" / "saved").read_text())

    def test_nothing_points_to_a_save_without_a_command(self):
        """The plain vms baseline VM --yes is gone: no message, usage line or document sends anyone to it."""
        for doc in (ROOT / "libexec" / "vms", ROOT / "README.md", ROOT / "vms" / "win10" / "README.md", ROOT / "vms" / "win10" / "recipe.env"):
            text = " ".join(doc.read_text().replace("#", " ").split())
            for found in re.finditer(r"vms baseline (\$VM|VM|win10) --yes(?! --)(.{0,40})", text):
                self.assertIn("is refused", found.group(2), f"{doc.name}: {found.group(0)}")
            self.assertNotIn("[-- COMMAND", text, doc.name)
        self.assertIn("baseline VM [--yes] -- COMMAND [ARG...]", self.vms("nosuch-command", rc=2).stderr)

    def test_baseline_with_true_saves_a_first_baseline_of_the_vm_as_it_is(self):
        self.built()
        shutil.rmtree(self.vm / "baseline")
        (self.vm / "storage" / "data.img").write_text("a guest that is as every run is to find it\n")
        out = self.save().stdout
        self.assertIn("win10 has no baseline (vms baseline win10 --yes -- COMMAND makes one): started as it was left", out)
        self.assertEqual(self.disk("baseline"), "a guest that is as every run is to find it\n")
        self.assertIn("by vms baseline -- true", (self.vm / "baseline" / "saved").read_text())
        self.use()
        self.use()
        self.assertEqual((self.tmp / "seen").read_text(), "a guest that is as every run is to find it\n")

    def test_baseline_with_a_command_restores_starts_runs_it_stops_and_saves(self):
        self.built()
        self.use()                                                         # a run's leftovers are on the disk
        Path(self.env["FAKE_LOG"]).write_text("")
        out = self.vms("baseline", "win10", "--yes", *self.tools(), rc=0).stdout
        self.assertIn("win10: restored to its baseline of", out)
        self.assertIn("win10: baseline saved (data.img windows.vars)", out)
        self.assertEqual((self.tmp / "found").read_text(), "a new disk\n")   # COMMAND worked on the baseline, not the leftovers
        self.assertEqual((self.tmp / "env").read_text().split(), ["win10", "2222", "tester", str(self.vm / "vm_key")])
        self.assertEqual(self.disk("baseline"), "a new disk\nthe tools\n")
        self.assertIn("by vms baseline -- sh", (self.vm / "baseline" / "saved").read_text())
        log = self.log()
        order = [log.index(f"cp --reflink=always --preserve=mode,timestamps {self.vm}/baseline/data.img"), log.index("docker start coworker-win10"),
                 log.index("ssh echo up"), log.index("docker stop -t 120 coworker-win10"), log.index("docker logs --since"),
                 log.index(f"cp --reflink=always --preserve=mode,timestamps {self.vm}/storage/data.img")]
        self.assertEqual(order, sorted(order))
        self.assertFalse(Path(self.env["FAKE_UP"]).exists())
        self.assertEqual((self.home / "vms" / "win10.lock").read_text(), "")
        self.use()                                                         # and every run starts from it
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\nthe tools\n")
        self.vms("baseline", "win10", *self.tools(), rc=0, COWORKER_UNATTENDED="1")
        self.assertEqual(self.disk("baseline"), "a new disk\nthe tools\nthe tools\n")

    def test_baseline_with_a_command_that_fails_saves_nothing(self):
        self.built()
        res = self.vms("baseline", "win10", "--yes", *self.tools("exit 7"), rc=7)
        self.assertIn("sh exited 7: nothing is saved; the next vms run restores the baseline as it was, unless it says --keep-state", res.stderr)
        self.assertNotIn("plain", res.stderr)
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertIn("by vms create", (self.vm / "baseline" / "saved").read_text())
        self.assertFalse(Path(self.env["FAKE_UP"]).exists())               # stopped all the same
        self.assertEqual(self.disk(), "a new disk\nthe tools\n")
        self.use("--keep-state")                                           # the one exception the message names:
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\nthe tools\n")   # a run that keeps the state starts on it
        self.save()                                                        # a save by hand doesn't take it: it restores first
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.vms("baseline", "win10", "--yes", *self.tools("exit 7"), rc=7)
        self.use()                                                         # and any other run restores:
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")   # what it did is gone

    def test_baseline_with_a_command_says_so_when_the_vm_never_answers_and_the_command_never_ran(self):
        self.built()
        Path(self.env["FAKE_LOG"]).write_text("")
        res = self.vms("baseline", "win10", "--yes", *self.tools(), rc=69, COWORKER_SSH="false", COWORKER_VM_BOOT_WAIT="1")
        self.assertIn("win10: no SSH after 1 s", res.stderr)
        self.assertIn("win10 didn't answer on SSH after its start, so sh wasn't run: nothing is saved", res.stderr)
        self.assertNotIn("exited", res.stderr)                            # it isn't COMMAND's exit
        self.assertFalse((self.tmp / "found").exists())
        self.assertIn("docker stop -t 120 coworker-win10", self.log())    # started for nothing: stopped again
        self.assertFalse(Path(self.env["FAKE_UP"]).exists())
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertNotIn(f"{self.vm}/storage/data.img {self.vm}/baseline.new", self.log())

    def test_baseline_with_a_command_that_hangs_is_ended_at_its_deadline_and_saves_nothing(self):
        self.built()
        pid = self.tmp / "pid"
        hang = ["--", "sh", "-c", f'echo "the tools" >> "$VM_HOME/storage/data.img"; sleep 300 & echo $! > {pid}; wait']
        began = datetime.datetime.now()
        res = self.vms("baseline", "win10", "--yes", *hang, rc=124, COWORKER_VM_COMMAND_WAIT="1")
        self.assertLess((datetime.datetime.now() - began).total_seconds(), 30)
        self.assertIn("sh hadn't finished after 1 s (COWORKER_VM_COMMAND_WAIT) and was ended: nothing is saved", res.stderr)
        self.assertNotIn("exited", res.stderr)
        self.assertFalse(Path(self.env["FAKE_UP"]).exists())               # vms stopped the VM
        self.assertIn("docker stop -t 120 coworker-win10", self.log())
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertEqual((self.home / "vms" / "win10.lock").read_text(), "")
        self.assertFalse(Path(f"/proc/{pid.read_text().strip()}").exists())   # and what COMMAND started ended with it
        self.use()
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")

    def gone(self, pid, within=10):
        end = time.time() + within
        while Path(f"/proc/{pid}").exists() and time.time() < end:
            time.sleep(0.05)
        return not Path(f"/proc/{pid}").exists()

    def lock_is_free(self):
        return subprocess.run(["flock", "-n", str(self.home / "vms" / "win10.lock"), "true"]).returncode == 0

    def test_what_a_command_started_doesnt_outlive_it_or_keep_the_vms_lock(self):
        self.built()
        pid = self.tmp / "pid"
        deaf = f'trap "" TERM; echo $$ > {pid}; while :; do sleep 1; done'       # started by COMMAND, and it ignores TERM
        res = self.vms("baseline", "win10", "--yes", "--", "sh", "-c", f"sh -c '{deaf}' & wait", rc=124, COWORKER_VM_COMMAND_WAIT="1")
        self.assertIn("hadn't finished after 1 s", res.stderr)
        self.assertTrue(self.gone(pid.read_text().strip()))                # at the deadline
        self.assertTrue(self.lock_is_free())
        pid.unlink()
        self.vms("baseline", "win10", "--yes", "--", "sh", "-c", f"sh -c '{deaf}' & while [ ! -s {pid} ]; do sleep 0.1; done", rc=0)
        self.assertTrue(self.gone(pid.read_text().strip()))                # and when COMMAND ends by itself, leaving it behind
        self.assertTrue(self.lock_is_free())
        self.assertIn("by vms baseline -- sh", (self.vm / "baseline" / "saved").read_text())

    def test_the_group_kill_is_in_a_form_every_sh_takes(self):
        """dash's kill reads "-KILL -- -PID" as a bad number and kills nothing (bash takes it), which left what a
        COMMAND had started alive, holding the caller's pipes: the form is "-s KILL -- -PID", tried here with
        the machine's own sh on a process group."""
        text = (ROOT / "libexec" / "vms").read_text()
        self.assertIn('kill -s KILL -- "-$tpid"', text)
        self.assertNotIn("kill -KILL --", text)
        group = subprocess.Popen(["sleep", "300"], start_new_session=True)     # a group of its own, as timeout's is
        try:
            res = subprocess.run(["sh", "-c", 'kill -s KILL -- "-$1"', "sh", str(group.pid)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(group.wait(timeout=10), -signal.SIGKILL)
        finally:
            if group.poll() is None:
                group.kill()

    def test_what_a_command_left_outside_its_group_cant_hold_the_vms_lock(self):
        self.built()
        pid = self.tmp / "pid"
        away = f"setsid sh -c 'echo $$ > {pid}; exec sleep 300' > /dev/null 2>&1 & while [ ! -s {pid} ]; do sleep 0.1; done"   # a session of its own
        try:
            self.vms("baseline", "win10", "--yes", "--", "sh", "-c", away, rc=0)
            self.assertTrue(Path(f"/proc/{pid.read_text().strip()}").exists())    # out of vms' reach,
            self.assertTrue(self.lock_is_free())                           # but it was never given the lock
            self.use()                                                     # so the next run doesn't wait for it
            self.assertNotIn(" 9 ->", subprocess.run(["ls", "-l", f"/proc/{pid.read_text().strip()}/fd"], capture_output=True, text=True).stdout)
        finally:
            if pid.exists() and pid.read_text().strip():
                try:
                    os.kill(int(pid.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_a_signal_to_vms_ends_the_command_stops_the_vm_and_saves_nothing(self):
        self.built()
        pid = self.tmp / "pid"
        hang = ["--", "sh", "-c", f'sleep 300 & echo $! > {pid}; wait']
        proc = subprocess.Popen(["sh", VMS, "baseline", "win10", "--yes", *hang], env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        deadline = datetime.datetime.now() + datetime.timedelta(seconds=30)
        while not (pid.exists() and pid.read_text().strip()):
            self.assertLess(datetime.datetime.now(), deadline, "COMMAND never started")
            self.assertIsNone(proc.poll())
            time.sleep(0.05)
        proc.terminate()
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 130, out + err)
        self.assertFalse(Path(f"/proc/{pid.read_text().strip()}").exists())
        self.assertFalse(Path(self.env["FAKE_UP"]).exists())
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertIn("by vms create", (self.vm / "baseline" / "saved").read_text())

    def test_baseline_with_a_command_reads_what_vms_is_given_to_read(self):
        self.built()
        res = subprocess.run(["sh", VMS, "baseline", "win10", "--yes", "--", "sh", "-c", f"cat > {self.tmp}/read"], input="an answer\n",
                             capture_output=True, text=True, timeout=60, env=self.env)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((self.tmp / "read").read_text(), "an answer\n")

    def on_a_terminal(self, command, typed, stdin=None, **env):
        """vms baseline win10 --yes -- sh -c COMMAND in the foreground of a terminal of its own (a pseudo-terminal: its
        output, and its input unless STDIN is given). TYPED is typed there once COMMAND has asked "which version? "."""
        master, slave = pty.openpty()
        proc = subprocess.Popen(["sh", VMS, "baseline", "win10", "--yes", "--", "sh", "-c", command], env={**self.env, "COWORKER_VM_COMMAND_WAIT": "20", **env},
                                stdin=slave if stdin is None else stdin, stdout=slave, stderr=subprocess.PIPE, text=True, start_new_session=True,
                                preexec_fn=lambda: fcntl.ioctl(1, termios.TIOCSCTTY, 0))    # the terminal is its session's own
        os.close(slave)
        seen = b""
        deadline = time.time() + 30
        try:
            while b"which version? " not in seen:
                self.assertLess(time.time(), deadline, seen)
                if select.select([master], [], [], 0.2)[0]:
                    seen += os.read(master, 1024)
            os.write(master, typed)
            err = proc.communicate(timeout=60)[1]
        finally:
            if proc.poll() is None:
                proc.kill()
            os.close(master)
        return proc.returncode, err

    def test_baseline_with_a_command_reads_a_terminal_when_vms_is_given_one(self):
        """COMMAND asks its question on the terminal vms runs on and reads the answer typed there. In a process
        group of its own, as away from a terminal, it would be stopped at its first read, till the deadline."""
        self.built()
        rc, err = self.on_a_terminal(f'printf "which version? "; read answer; echo "$answer" > {self.tmp}/read', b"3.13\n")
        self.assertEqual(rc, 0, err)
        self.assertEqual((self.tmp / "read").read_text(), "3.13\n")
        self.assertIn("by vms baseline -- sh", (self.vm / "baseline" / "saved").read_text())

    def test_baseline_with_a_command_can_ask_on_the_terminal_whatever_vms_was_given_to_read(self):
        """vms run from a terminal with its input from a file (or a pipe): COMMAND still reads that input, and a
        question it asks on /dev/tty is answered there. What counts is that vms is in its terminal's foreground."""
        self.built()
        (self.tmp / "given").write_text("from a file\n")
        ask = f'printf "which version? " > /dev/tty; read answer < /dev/tty; echo "$answer" > {self.tmp}/read; cat > {self.tmp}/piped'
        with (self.tmp / "given").open() as given:
            rc, err = self.on_a_terminal(ask, b"3.13\n", stdin=given)
        self.assertEqual(rc, 0, err)                                       # it saves: not 124, stopped at its read till the deadline
        self.assertEqual((self.tmp / "read").read_text(), "3.13\n")
        self.assertEqual((self.tmp / "piped").read_text(), "from a file\n")
        self.assertIn("by vms baseline -- sh", (self.vm / "baseline" / "saved").read_text())

    def test_a_command_gets_a_group_of_its_own_when_vms_isnt_in_a_terminals_foreground(self):
        """In the background of a terminal (ps says another group is the terminal's), as with no terminal at all,
        COMMAND gets timeout's own group, which the deadline ends whole; it can't read the terminal there."""
        self.built()
        ask = f'printf "which version? "; read answer; echo "$answer" > {self.tmp}/read'
        rc, err = self.on_a_terminal(ask, b"3.13\n", FAKE_PS="4242 4343", COWORKER_VM_COMMAND_WAIT="3")
        self.assertNotEqual(rc, 0, err)
        self.assertFalse((self.tmp / "read").exists() and (self.tmp / "read").read_text() == "3.13\n")
        self.assertIn("by vms create", (self.vm / "baseline" / "saved").read_text())
        text = (ROOT / "libexec" / "vms").read_text()
        self.assertIn("ps -o tpgid= -o pgid= -p $$", text)
        self.assertNotIn("-t 0", text)                                     # not by vms' own input

    def test_vms_started_with_no_input_at_all_still_runs_the_command_stops_the_vm_and_saves(self):
        self.built()
        command = f'cat > {self.tmp}/read; echo "the tools" >> "$VM_HOME/storage/data.img"'
        res = subprocess.run(["sh", "-c", 'exec sh "$0" baseline win10 --yes -- sh -c "$1" <&-', VMS, command],
                             capture_output=True, text=True, timeout=60, env=self.env)
        self.assertFalse(Path(self.env["FAKE_UP"]).exists(), res.stderr)   # never left running with no one to stop it
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertNotIn("Bad file descriptor", res.stderr)
        self.assertEqual((self.tmp / "read").read_text(), "")              # COMMAND read an input with nothing in it
        self.assertEqual(self.disk("baseline"), "a new disk\nthe tools\n")
        self.assertEqual((self.home / "vms" / "win10.lock").read_text(), "")

    def test_the_commands_input_is_handed_over_in_a_way_every_sh_keeps(self):
        """dash gives a background command /dev/null whatever "<&0" says (the tests' sh may be bash, which
        doesn't): vms keeps its input as another descriptor and hands that over."""
        text = (ROOT / "libexec" / "vms").read_text()
        self.assertIn('exec 8<&0; else exec 8</dev/null; fi\n    timeout $fg -k 30 "$wait" "$@" <&8 8<&- 9>&- &', text)
        self.assertNotIn("<&0 &", text)

    def test_the_commands_trap_is_set_before_the_command_is_started(self):
        """A signal between COMMAND's start and a trap set after it would stop the VM under a running COMMAND."""
        text = (ROOT / "libexec" / "vms").read_text()
        trap, start = text.index("trap 'end_command; stop_started; exit 130' INT TERM HUP"), text.index('timeout $fg -k 30 "$wait" "$@"')
        self.assertLess(text.index('tpid=""\n', trap - 40), trap)
        self.assertLess(trap, start)
        self.assertIn('[ -n "$tpid" ] || return 0', text[text.index("end_command() {"):text.index("end_group() {")])
        shell = 'tpid=""; fg=""; STARTED=0; ' + text[text.index("end_command() {"):text.index("baseline_locked() {")] + text[text.index("stop_started() {"):text.index("# -- building and updating")]
        res = subprocess.run(["sh", "-euc", shell + "\nend_command; stop_started; echo ended"], capture_output=True, text=True)
        self.assertEqual((res.returncode, res.stdout), (0, "ended\n"), res.stderr)   # with nothing started yet, it ends nothing

    def test_a_signal_between_the_commands_start_and_its_pid_being_noted_still_ends_it(self):
        """The trap can run after "timeout ... &" and before "tpid=$!": tpid is empty, COMMAND is running. end_command
        takes the shell's last background job for it. Here: the trap's functions, a job started, tpid left empty."""
        text = (ROOT / "libexec" / "vms").read_text()
        shell = ('tpid=""; fg=""; STARTED=0; ' + text[text.index("end_command() {"):text.index("baseline_locked() {")]
                 + text[text.index("stop_started() {"):text.index("# -- building and updating")])
        pid = self.tmp / "pid"
        started = f"\ntimeout -k 30 300 sh -c 'echo $$ > {pid}; sleep 300' &\nwhile [ ! -s {pid} ]; do sleep 0.05; done\n"
        res = subprocess.run(["sh", "-euc", shell + started + "end_command; stop_started; echo ended"], capture_output=True, text=True, timeout=60)
        self.assertEqual((res.returncode, res.stdout), (0, "ended\n"), res.stderr)
        self.assertTrue(self.gone(pid.read_text().strip()))                # COMMAND, and timeout's group with it
        self.assertIn("tpid=${tpid:-${!:-}}", text)

    def test_a_command_that_exits_124_by_itself_is_a_command_that_failed_and_a_bad_deadline_is_refused(self):
        self.built()
        res = self.vms("baseline", "win10", "--yes", "--", "sh", "-c", "exit 124", rc=124)
        self.assertIn("sh exited 124: nothing is saved", res.stderr)
        self.assertNotIn("hadn't finished", res.stderr)
        for bad in ("soon", "0", "00", "000", "1.5", "-3", " 5", "5s"):   # 00 is 0, which to timeout is no deadline at all
            Path(self.env["FAKE_LOG"]).write_text("")
            res = self.vms("baseline", "win10", "--yes", *self.tools(), rc=2, COWORKER_VM_COMMAND_WAIT=bad)
            self.assertIn("COWORKER_VM_COMMAND_WAIT is the seconds COMMAND may take", res.stderr)
            self.assertEqual(self.log(), "")
        self.assertFalse((self.tmp / "found").exists())
        self.vms("baseline", "win10", "--yes", *self.tools(), rc=0, COWORKER_VM_COMMAND_WAIT="0060")   # 60, written with zeros

    def test_baseline_with_a_command_whose_stop_isnt_proven_clean_saves_nothing(self):
        self.built()
        for end, said in (("forced", "the guest didn't shut down by itself"), ("killed", "doesn't show a stop that finished")):
            res = self.vms("baseline", "win10", "--yes", *self.tools(), rc=1, FAKE_END=end)
            self.assertIn(said, res.stderr)
            self.assertIn("what sh did isn't saved; the next vms run restores the baseline as it was, unless it says --keep-state", res.stderr)
            self.assertEqual(self.disk("baseline"), "a new disk\n")
            self.assertIn("Run it again, which starts from the baseline and stops the VM once more: vms baseline win10 --yes -- sh ...", res.stderr)
            self.assertNotIn("a vms run with --keep-state does both", res.stderr)   # never a run and then a save by hand: a run could come between
        shutil.rmtree(self.vm / "baseline")                                # with no baseline to start again from, it says that
        res = self.vms("baseline", "win10", "--yes", *self.tools(), rc=1, FAKE_END="killed")
        self.assertIn("win10 has no baseline to start again from, so its disk is as sh left it", res.stderr)
        self.assertNotIn("--keep-state", res.stderr)

    def test_baseline_with_a_command_makes_a_first_baseline_from_the_vm_as_it_is(self):
        self.built()
        shutil.rmtree(self.vm / "baseline")
        (self.vm / "storage" / "data.img").write_text("the disk as it is\n")
        Path(self.env["FAKE_LOG"]).write_text("")
        out = self.vms("baseline", "win10", "--yes", *self.tools(), rc=0).stdout
        self.assertIn("win10 has no baseline", out)
        self.assertEqual((self.tmp / "found").read_text(), "the disk as it is\n")
        self.assertEqual(self.disk("baseline"), "the disk as it is\nthe tools\n")
        shutil.rmtree(self.vm / "baseline")
        res = self.vms("baseline", "win10", "--yes", *self.tools("exit 1"), rc=1)
        self.assertIn("win10 has no baseline, so its disk is as sh left it", res.stderr)
        self.assertFalse((self.vm / "baseline").exists())

    def test_baseline_with_a_command_looks_first_at_what_would_refuse_the_save(self):
        self.built()
        recipe = self.home / "recipes" / "win10" / "recipe.env"
        text = recipe.read_text()
        cases = (({"FAKE_POLICY": "always"}, 69, "restart policy 'always'", text),
                 ({"FAKE_IMAGE_ID": "sha256:" + "ab" * 32, "FAKE_IMAGE_REF": "dockurr/windows:latest"}, 1, "runs the image dockurr/windows:latest", text),
                 ({}, 1, "SHUTDOWN_CLEAN and SHUTDOWN_FORCED", "".join(l for l in text.splitlines(True) if not l.startswith("SHUTDOWN_CLEAN="))),
                 ({}, 1, "no recipe says what its baseline holds", "".join(l for l in text.splitlines(True) if not l.startswith("BASELINE="))),
                 ({"FAKE_INSPECT_FAILS": "1"}, 69, "docker doesn't say what state", text))
        for env, rc, said, recipe_text in cases:
            recipe.write_text(recipe_text)
            Path(self.env["FAKE_LOG"]).write_text("")
            res = self.vms("baseline", "win10", "--yes", *self.tools(), rc=rc, **env)
            self.assertIn(said, res.stderr)
            self.assertNotIn("docker start", self.log())                   # COMMAND's work isn't done for nothing
            self.assertNotIn("cp --reflink", self.log())
            self.assertFalse((self.tmp / "found").exists())
        recipe.write_text(text)
        Path(self.env["FAKE_UP"]).touch()                                  # nor on a VM someone left running
        (self.vm / "left-running").write_text("one\n")
        res = self.vms("baseline", "win10", "--yes", *self.tools(), rc=1)
        self.assertIn("win10 is running, left so by one (--keep-vm)", res.stderr)
        self.assertFalse((self.tmp / "found").exists())
        self.assertNotIn("docker stop", self.log())

    def test_baseline_with_a_command_and_no_baseline_yet_tries_the_save_before_the_vm_is_started(self):
        self.built()
        shutil.rmtree(self.vm / "baseline")
        Path(self.env["FAKE_LOG"]).write_text("")
        res = self.vms("baseline", "win10", "--yes", *self.tools(), rc=1, FAKE_NO_REFLINK="1")   # a filesystem with no reflinks
        self.assertIn("there is no copying in full instead", res.stderr)
        self.assertNotIn("docker start", self.log())
        self.assertFalse((self.tmp / "found").exists())                    # COMMAND's work isn't done for nothing
        (self.vm / "storage" / "windows.vars").rename(self.vm / "storage" / "elsewhere")
        Path(self.env["FAKE_LOG"]).write_text("")
        (self.vm / ".reflink-probe").write_text("a copy of the disk that a killed vms left\n")   # it goes, whatever comes next
        res = self.vms("baseline", "win10", "--yes", *self.tools(), rc=1)  # a file of the baseline that isn't there
        self.assertFalse((self.vm / ".reflink-probe").exists())
        self.assertIn(f"no {self.vm}/storage/windows.vars to save", res.stderr)
        self.assertNotIn("docker start", self.log())
        self.assertNotIn("cp --reflink", self.log())
        self.assertFalse((self.tmp / "found").exists())
        (self.vm / "storage" / "elsewhere").rename(self.vm / "storage" / "windows.vars")
        Path(self.env["FAKE_LOG"]).write_text("")
        self.vms("baseline", "win10", "--yes", *self.tools(), rc=0)        # both there: tried, then done
        log = self.log()
        self.assertLess(log.index(f"{self.vm}/storage/windows.vars {self.vm}/.reflink-probe"), log.index("docker start"))
        self.assertEqual(self.disk("baseline"), "a new disk\nthe tools\n")
        self.assertEqual([p.name for p in self.vm.iterdir() if "probe" in p.name], [])
        Path(self.env["FAKE_LOG"]).write_text("")
        self.vms("baseline", "win10", "--yes", *self.tools(), rc=0)        # a VM with a baseline has shown both by its restore
        self.assertNotIn("reflink-probe", self.log())

    def test_baseline_with_a_command_finishes_an_unfinished_restore_first(self):
        self.built()
        self.use()
        (self.vm / "restoring").touch()
        self.vms("baseline", "win10", "--yes", *self.tools(), rc=0)
        self.assertEqual((self.tmp / "found").read_text(), "a new disk\n")
        self.assertFalse((self.vm / "restoring").exists())

    def test_baseline_refuses_a_running_vm_and_one_without_a_recipe(self):
        self.built()
        Path(self.env["FAKE_UP"]).touch()
        res = self.save(rc=1)
        self.assertIn("win10 is running: vms baseline win10 -- COMMAND starts from its baseline, which takes a stopped VM", res.stderr)
        self.assertNotIn("cp ", self.log())
        self.assertNotIn("docker stop", self.log())
        Path(self.env["FAKE_UP"]).unlink()
        shutil.rmtree(self.home / "recipes" / "win10")
        self.assertIn("no recipe says what its baseline holds", self.save(rc=1).stderr)
        self.assertIn("no " + str(self.home / "vms" / "nosuch" / "vm.env"), self.vms("baseline", "nosuch", "--yes", "--", "true", rc=1).stderr)

    def test_a_run_restores_the_baseline_before_it_starts_a_stopped_vm(self):
        self.built()
        (self.vm / "storage" / "data.img").write_text("what a killed run left\n")
        (self.vm / "storage" / "windows.vars").write_text("its boot entry\n")
        (self.vm / "storage" / "windows.mac").write_text("dockurr's own\n")
        out = self.use().stdout
        self.assertIn("win10: restored to its baseline of", out)
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")
        self.assertEqual((self.vm / "storage" / "windows.vars").read_text(), "its variables\n")
        self.assertEqual((self.vm / "storage" / "windows.mac").read_text(), "dockurr's own\n")    # not the baseline's
        log = self.log()
        self.assertLess(log.index(f"cp --reflink=always --preserve=mode,timestamps {self.vm}/baseline/windows.vars"),
                        log.index("docker start coworker-win10"))
        self.assertEqual(self.disk(), "a new disk\nleft by a run\n")        # nothing is restored at a run's end
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.use()                                                          # ... the next run's start does it
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")
        self.assertEqual(sorted(p.name for p in (self.vm / "storage").iterdir()),
                         ["data.img", "vmctl.py", "windows.mac", "windows.vars"])

    def test_restoring_is_protocol_5_and_a_project_still_at_4_is_told_to_move(self):
        self.assertEqual((ROOT / "PROTOCOL").read_text().strip().split(".")[0], "5")   # a major: what vms run means changed
        self.built()
        self.use()
        Path(self.env["FAKE_LOG"]).write_text("")
        (self.tmp / "seen").unlink()
        res = self.use(rc=3, COWORKER_CLIENT_PROTOCOL="4.2")
        self.assertIn("this project's coworker is protocol 4.2 and the installed one is 5.", res.stderr)
        self.assertEqual(self.log(), "")                                    # nothing restored or started under it
        self.assertFalse((self.tmp / "seen").exists())
        self.assertEqual(self.disk(), "a new disk\nleft by a run\n")

    def test_a_vm_its_own_project_left_running_keeps_its_state_for_that_projects_runs(self):
        self.built()
        out = self.use("--keep-vm").stdout
        self.assertIn("win10 left running (--keep-vm): stopping it is one's", out)
        self.assertEqual((self.vm / "left-running").read_text(), "one\n")
        Path(self.env["FAKE_LOG"]).write_text("")
        out = self.use().stdout
        self.assertIn("win10 is already running, left so by one's own --keep-vm", out)
        self.assertIn("not restored to its baseline", out)
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\nleft by a run\n")
        for word in ("cp ", "docker start", "docker stop"):
            self.assertNotIn(word, self.log())
        self.assertTrue(Path(self.env["FAKE_UP"]).exists())               # found running, left running
        self.assertEqual((self.vm / "left-running").read_text(), "one\n")
        for res in (self.vms("update", "win10", rc=1), self.save(rc=1)):     # and neither saves one's state as everyone's
            self.assertIn("win10 is running, left so by one (--keep-vm)", res.stderr)
        self.assertNotIn("docker stop", self.log())

    def test_a_vm_another_project_left_running_is_stopped_and_restored(self):
        self.built()
        self.use("--keep-vm")
        Path(self.env["FAKE_LOG"]).write_text("")
        out = self.use(project="two").stdout
        self.assertIn("win10 is left running by one (--keep-vm): stopping it, so that this run starts from the baseline", out)
        self.assertIn("win10: restored to its baseline of", out)
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")   # two's run starts from the baseline
        log = self.log()
        self.assertLess(log.index("docker stop -t 120 coworker-win10"), log.index("cp --reflink=always"))
        self.assertLess(log.index("cp --reflink=always"), log.index("docker start coworker-win10"))
        self.assertEqual(log.count("docker stop"), 2)                      # two started it, so two's run stops it
        self.assertFalse(Path(self.env["FAKE_UP"]).exists())
        self.assertFalse((self.vm / "left-running").exists())
        self.use("--keep-vm", project="two")                               # now it is two's
        self.assertEqual((self.vm / "left-running").read_text(), "two\n")
        self.use(project="one")
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")
        self.assertFalse((self.vm / "left-running").exists())

    def test_a_running_vm_no_project_left_so_is_stopped_and_restored(self):
        self.built()
        self.use()
        Path(self.env["FAKE_UP"]).touch()                                  # started by hand, or left by a run before protocol 5
        out = self.use().stdout
        self.assertIn("win10 is running, and no project's --keep-vm left it so: stopping it", out)
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")
        self.use("--keep-vm")
        Path(self.env["FAKE_UP"]).unlink()                                 # one stopped it itself, as is its to do,
        (self.tmp / "up").touch()                                          # and it was started by hand: one's note is stale
        self.use(project="two")
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")

    def test_keep_state_takes_another_projects_running_vm_as_it_is(self):
        self.built()
        self.use("--keep-vm")
        Path(self.env["FAKE_LOG"]).write_text("")
        out = self.use("--keep-state", project="two").stdout
        self.assertIn("win10 is left running by one (--keep-vm): neither stopped nor restored (--keep-state)", out)
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\nleft by a run\n")
        for word in ("cp ", "docker start", "docker stop"):
            self.assertNotIn(word, self.log())
        self.assertFalse((self.vm / "left-running").exists())             # its state isn't only one's any more,
        self.assertTrue(Path(self.env["FAKE_UP"]).exists())
        out = self.use().stdout                                            # so one's next run starts from the baseline
        self.assertIn("no project's --keep-vm left it so: stopping it", out)
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")

    def test_keep_state_with_keep_vm_makes_another_projects_running_vm_this_projects(self):
        self.built()
        self.use("--keep-vm")
        out = self.use("--keep-state", "--keep-vm", project="two").stdout
        self.assertIn("win10 left running (--keep-vm): stopping it is two's now", out)
        self.assertEqual((self.vm / "left-running").read_text(), "two\n")
        self.assertTrue(Path(self.env["FAKE_UP"]).exists())
        self.use(project="two")                                            # two's runs go on from its state,
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\nleft by a run\nleft by a run\n")
        self.use(project="one")                                            # and one's starts from the baseline
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")

    def test_every_start_through_vms_clears_the_note_of_who_left_it_running(self):
        self.built()
        self.use("--keep-vm")
        Path(self.env["FAKE_UP"]).unlink()                                 # one stopped it, as is its to do: the note is stale
        self.assertEqual((self.vm / "left-running").read_text(), "one\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        self.vms("update", "win10", rc=0)                                  # restored, started, updated, stopped
        self.assertFalse((self.vm / "left-running").exists())
        Path(self.env["FAKE_UP"]).touch()                                  # started by hand after it: not "one's" to keep
        self.use(project="one")
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")
        (self.vm / "left-running").write_text("one\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        self.vms("create", "win10", "--yes", rc=0)                         # a new container: no one left it running
        self.assertFalse((self.vm / "left-running").exists())

    def test_another_projects_running_vm_is_not_stopped_for_a_restore_its_restart_policy_refuses(self):
        self.built()
        self.use("--keep-vm")
        Path(self.env["FAKE_LOG"]).write_text("")
        (self.tmp / "seen").unlink()
        res = self.use(project="two", rc=69, FAKE_POLICY="always")
        self.assertIn("has the restart policy 'always'", res.stderr)
        for word in ("docker stop", "docker start", "cp --reflink"):
            self.assertNotIn(word, self.log())
        self.assertTrue(Path(self.env["FAKE_UP"]).exists())               # one's VM is as one left it
        self.assertEqual((self.vm / "left-running").read_text(), "one\n")
        self.assertFalse((self.tmp / "seen").exists())
        self.use(project="one", FAKE_POLICY="always")                      # and one's own run, which copies nothing, goes on
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\nleft by a run\n")

    def test_another_projects_running_vm_that_wont_stop_is_not_run_on(self):
        self.built()
        self.use("--keep-vm")
        Path(self.env["FAKE_LOG"]).write_text("")
        (self.tmp / "seen").unlink()
        res = self.use(project="two", rc=69, FAKE_NO_STOP="1")
        self.assertIn("couldn't stop coworker-win10", res.stderr)
        self.assertFalse((self.tmp / "seen").exists())
        self.assertNotIn("cp --reflink", self.log())
        self.assertEqual(self.disk(), "a new disk\nleft by a run\n")

    def test_keep_state_starts_the_vm_as_it_was_left_and_the_next_run_restores(self):
        self.built()
        self.use()
        Path(self.env["FAKE_LOG"]).write_text("")
        out = self.use("--keep-state").stdout
        self.assertIn("win10: not restored to its baseline (--keep-state)", out)
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\nleft by a run\n")
        self.assertNotIn("cp ", self.log())
        self.assertIn("docker start coworker-win10", self.log())
        self.use("--keep-vm", "--keep-state", "--no-wait")                 # the flags in any order
        Path(self.env["FAKE_UP"]).unlink()
        self.use()
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")

    def test_a_failed_restore_stops_the_run_before_the_vm_starts(self):
        self.built()
        self.use()
        Path(self.env["FAKE_LOG"]).write_text("")
        (self.tmp / "seen").unlink()
        res = self.use(rc=69, FAKE_CP_FAIL="baseline/windows.vars")       # the disk copied, the variables not
        self.assertIn("No space left on device", res.stderr)
        self.assertIn("win10: its baseline couldn't be restored, so it isn't started", res.stderr)
        self.assertNotIn("docker start", self.log())
        self.assertFalse((self.tmp / "seen").exists())                    # COMMAND never ran
        self.assertEqual(self.disk(), "a new disk\nleft by a run\n")        # no file of the pair was replaced
        self.assertEqual(sorted(p.name for p in (self.vm / "storage").iterdir()), ["data.img", "vmctl.py", "windows.vars"])
        self.assertEqual((self.home / "vms" / "win10.lock").read_text(), "")
        out = self.use("--keep-state").stdout                              # an unfinished restore is finished first
        self.assertIn("the last restore didn't finish: restoring it, --keep-state or not", out)
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")
        self.assertFalse((self.vm / "restoring").exists())

    def test_a_restore_that_fails_while_renaming_leaves_its_mark_and_the_next_start_restores(self):
        self.built()
        self.use()
        (self.vm / "storage" / "windows.vars").unlink()
        (self.vm / "storage" / "windows.vars").mkdir()                     # the second rename can't be made
        Path(self.env["FAKE_LOG"]).write_text("")
        (self.tmp / "seen").unlink()
        res = self.use(rc=69)
        self.assertIn("win10: its baseline couldn't be restored, so it isn't started", res.stderr)
        self.assertEqual(self.disk(), "a new disk\n")                       # the first was: the disk is part old, part new
        self.assertTrue((self.vm / "storage" / "windows.vars").is_dir())
        self.assertEqual(list((self.vm / "storage" / "windows.vars").iterdir()), [])   # nor moved into it
        self.assertTrue((self.vm / "restoring").exists())
        self.assertNotIn("docker start", self.log())
        self.assertFalse((self.tmp / "seen").exists())
        self.assertEqual(sorted(p.name for p in (self.vm / "storage").iterdir()), ["data.img", "vmctl.py", "windows.vars"])
        self.use("--keep-state", rc=69)                                    # still not started on it
        self.assertNotIn("docker start", self.log())
        (self.vm / "storage" / "windows.vars").rmdir()
        out = self.use("--keep-state").stdout
        self.assertIn("the last restore didn't finish", out)
        self.assertEqual((self.vm / "storage" / "windows.vars").read_text(), "its variables\n")
        self.assertFalse((self.vm / "restoring").exists())

    def test_a_save_killed_between_its_two_renames_loses_no_baseline(self):
        self.built()
        self.use()
        (self.vm / "baseline").rename(self.vm / "baseline.old")            # the last one moved aside, the new one not yet in
        (self.vm / "baseline.new").mkdir()
        (self.vm / "baseline.new" / "data.img").write_text("a copy that was never finished\n")
        out = self.use().stdout
        self.assertIn("win10: restored to its baseline of", out)
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertFalse((self.vm / "baseline.old").exists())
        self.save("with the tools installed")                              # the next save clears the unfinished one
        self.assertEqual(self.disk("baseline"), "with the tools installed\n")
        self.assertEqual(sorted(p.name for p in self.vm.iterdir() if p.name.startswith("baseline")), ["baseline"])

    def test_the_real_cp_keeps_a_sparse_disk_sparse_and_its_mode(self):
        """The machine's own cp, where the tests' folder has reflinks: the disk's holes, size, mode and time
        come through a save and a restore."""
        self.built()
        disk = self.vm / "storage" / "data.img"
        size = 16 * 1024 * 1024
        holes = self.tmp / "holes"
        with holes.open("wb") as f:
            f.truncate(size)
        if holes.stat().st_blocks * 512 >= size // 2:
            self.skipTest("the tests' folder keeps no holes in a file")
        env = {k: v for k, v in self.env.items() if k != "COWORKER_CP"}
        if subprocess.run(["cp", "--reflink=always", str(self.vm / "vm.env"), str(self.tmp / "probe")], capture_output=True).returncode:
            self.skipTest("the tests' folder has no reflinks")

        def check(copy):
            st = copy.stat()
            self.assertEqual(st.st_size, size)
            self.assertLess(st.st_blocks * 512, size // 2)
            self.assertEqual(st.st_mode & 0o777, 0o640)
            self.assertEqual(int(st.st_mtime), 1_700_000_000)
            self.assertEqual(copy.read_bytes()[:19], b"the start of a disk")

        sparse = ("import os, sys; d = sys.argv[1]; os.unlink(d); f = open(d, 'wb'); f.write(b'the start of a disk'); "
                  f"f.truncate({size}); f.close(); os.chmod(d, 0o640); os.utime(d, (1_700_000_000, 1_700_000_000))")
        res = subprocess.run(["sh", VMS, "baseline", "win10", "--yes", "--", sys.executable, "-c", sparse, str(disk)],
                             capture_output=True, text=True, timeout=60, env=env)     # COMMAND leaves a sparse disk
        self.assertEqual(res.returncode, 0, res.stderr)
        check(self.vm / "baseline" / "data.img")
        disk.write_text("left by a run\n")
        disk.chmod(0o600)
        d = self.project("one", {"vms": {"win10": {"os": WIN}}})
        res = subprocess.run(["sh", VMS, "run", "win10", d, "--", "true"], capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        check(disk)

    def test_a_vm_that_wont_start_after_its_restore_is_refused_as_before(self):
        self.built()
        res = self.use(rc=69, FAKE_NO_START="1")
        self.assertIn("couldn't start coworker-win10", res.stderr)

    def refused_untouched(self, **env):
        """A run, an update and a baseline are each refused with 69, and nothing is copied, started or stopped."""
        Path(self.env["FAKE_LOG"]).write_text("")
        if (self.tmp / "seen").exists():
            (self.tmp / "seen").unlink()
        errs = [self.use(rc=69, **env).stderr, self.vms("update", "win10", rc=69, **env).stderr,
                self.save(rc=69, **env).stderr]
        log = self.log()
        for word in ("cp ", "docker start", "docker stop", "schtasks"):
            self.assertNotIn(word, log)
        self.assertFalse((self.tmp / "seen").exists())                    # COMMAND never ran
        self.assertEqual(self.disk(), "a new disk\nleft by a run\n")
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertFalse((self.vm / "restoring").exists())
        return errs

    def test_a_container_docker_cant_describe_is_not_taken_for_stopped(self):
        self.built()
        self.use()
        for err in self.refused_untouched(FAKE_INSPECT_FAILS="1"):
            self.assertIn("docker doesn't say what state coworker-win10 is in (Cannot connect to the Docker daemon)", err)

    def test_a_container_that_is_neither_running_nor_stopped_is_refused(self):
        self.built()
        self.use()
        for status in ("restarting", "paused", "dead"):
            for err in self.refused_untouched(FAKE_STATUS=status):
                self.assertIn(f"neither running nor stopped (docker says: {status})", err)

    def test_a_restart_policy_refuses_the_baselines_copies(self):
        self.built()
        self.use()
        for policy in ("always", "unless-stopped", "on-failure"):
            for err in self.refused_untouched(FAKE_POLICY=policy):
                self.assertIn(f"has the restart policy '{policy}'", err)
                self.assertIn("docker update --restart=no coworker-win10", err)
        self.use(FAKE_POLICY="")                                           # docker's other spelling of "no"
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")

    def asks(self):
        """Start counting vms' questions to docker again: FAKE_UP_AT_INSPECT names the one at which the container turns up running."""
        Path(self.env["FAKE_LOG"] + ".inspects").unlink(missing_ok=True)
        Path(self.env["FAKE_LOG"]).write_text("")
        (self.tmp / "seen").unlink(missing_ok=True)

    def test_a_container_started_outside_vms_before_the_restores_renames_keeps_its_whole_disk(self):
        self.built()
        self.use()
        (self.vm / "storage" / "windows.vars").write_text("the run's variables\n")
        self.asks()
        res = self.use(rc=69, FAKE_UP_AT_INSPECT="2")                      # 1: the run's look, 2: before the renames
        self.assertIn("coworker-win10 was started by something other than vms while its disk was being restored", res.stderr)
        self.assertEqual(self.disk(), "a new disk\nleft by a run\n")        # neither file was replaced
        self.assertEqual((self.vm / "storage" / "windows.vars").read_text(), "the run's variables\n")
        self.assertEqual(sorted(p.name for p in (self.vm / "storage").iterdir()), ["data.img", "vmctl.py", "windows.vars"])
        self.assertFalse((self.vm / "restoring").exists())
        self.assertFalse((self.tmp / "seen").exists())
        self.assertNotIn("docker start", self.log())

    def test_an_earlier_unfinished_restores_mark_outlives_a_restore_stopped_before_its_renames(self):
        self.built()
        self.use()
        (self.vm / "storage" / "windows.vars").unlink()
        (self.vm / "storage" / "windows.vars").mkdir()
        self.use(rc=69)                                                    # a restore that stops half way: the disk is in parts
        (self.vm / "storage" / "windows.vars").rmdir()
        (self.vm / "storage" / "windows.vars").write_text("the run's variables\n")
        self.assertTrue((self.vm / "restoring").exists())
        self.asks()
        res = self.use(rc=69, FAKE_UP_AT_INSPECT="2")                      # the next one, stopped before it renames anything
        self.assertIn("started by something other than vms", res.stderr)
        self.assertEqual((self.vm / "storage" / "windows.vars").read_text(), "the run's variables\n")
        self.assertTrue((self.vm / "restoring").exists())                 # the disk is still in parts, and still says so
        out = self.use("--keep-state").stdout                              # so the VM, now running, is stopped and restored
        self.assertIn("running on a disk whose restore didn't finish", out)
        self.assertEqual((self.vm / "storage" / "windows.vars").read_text(), "its variables\n")
        self.assertFalse((self.vm / "restoring").exists())

    def test_a_container_started_outside_vms_during_the_renames_is_not_used(self):
        self.built()
        self.use()
        self.asks()
        res = self.use(rc=69, FAKE_UP_AT_INSPECT="3")                      # 3: after the renames
        self.assertIn("started by something other than vms", res.stderr)
        self.assertFalse((self.tmp / "seen").exists())                    # COMMAND never ran
        self.assertTrue((self.vm / "restoring").exists())
        (self.vm / "left-running").write_text("one\n")                     # even its own project's run doesn't use it,
        out = self.use("--keep-state").stdout                              # --keep-state or not: it is stopped and restored
        self.assertIn("running on a disk whose restore didn't finish (it was started outside vms): stopping it", out)
        self.assertIn("docker stop -t 120 coworker-win10", self.log())
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\n")
        self.assertFalse((self.vm / "restoring").exists())

    def test_a_container_started_outside_vms_during_a_save_leaves_the_last_baseline(self):
        self.built()
        self.asks()         # vms' looks at the container: 1 at the start, 2 and 3 around the restore's renames, 4 before the save's copies, 5 after
        res = self.save("with the tools installed", rc=69, FAKE_UP_AT_INSPECT="5")
        self.assertIn("started by something other than vms while its disk was being saved", res.stderr)
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertEqual(sorted(p.name for p in self.vm.iterdir() if p.name.startswith("baseline")), ["baseline"])

    def test_a_guest_the_image_had_to_end_by_force_is_not_saved_as_the_baseline(self):
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        res = self.vms("create", "win10", "--yes", rc=1, FAKE_END="forced")    # the guest didn't shut down in time
        self.assertIn("the guest didn't shut down by itself when coworker-win10 was last stopped", res.stderr)
        self.assertIn("Forcefully terminating Windows", res.stderr)
        self.assertIn("win10 is built, with no baseline", res.stderr)
        self.assertFalse((self.vm / "baseline").exists())
        self.assertNotIn("cp --reflink", self.log())
        self.assertIn("docker logs --since T1 coworker-win10", self.log())
        self.assertIn("Have vms start it and stop it once more, and save it then: vms baseline win10 --yes -- true", res.stderr)
        self.save()                                                        # started and shut down cleanly since:
        self.assertIn("docker logs --since T2 coworker-win10", self.log())  # the forced end is before its last start
        (self.vm / "updated").write_text("2026-01-01 10.0.19045.6456\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        res = self.vms("update", "win10", rc=1, FAKE_END="forced", FAKE_DISK=str(self.vm / "storage" / "data.img"))
        self.assertIn("is still running, sending SIGTERM", res.stderr + self.stub_log())
        self.assertIn("the guest didn't shut down by itself", res.stderr)
        self.assertIn("the next run restores the one from before this update", res.stderr)
        self.assertIn("Run it again, which starts from the baseline and stops the VM once more: vms update win10", res.stderr)
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertEqual((self.vm / "updated").read_text(), "2026-01-01 10.0.19045.6456\n")
        self.assertIn("by vms baseline -- true", (self.vm / "baseline" / "saved").read_text())

    def test_the_stand_ins_ends_are_worded_as_the_pinned_images(self):
        self.built()
        clean = self.stub_log()
        self.assertIn("1 ❯ Received SIGTERM signal, sending ACPI shutdown signal...\n", clean)
        self.assertTrue(clean.endswith("1 ❯ Shutdown completed!\n"))
        self.assertNotIn("still running", clean)
        self.use(FAKE_END="forced")
        forced = self.stub_log()[len(clean):]
        for line in ("2 ❯ Received SIGTERM signal, sending ACPI shutdown signal...", "2 ❯ Windows is still running, sending SIGTERM... (95/100)",
                     "2 ❯ ERROR: Forcefully terminating Windows, reason: SIGTERM...", "2 ❯ Shutdown completed!"):
            self.assertIn(line + "\n", forced)
        self.assertLess(forced.index("Forcefully terminating"), forced.index("Shutdown completed!"))   # said after a forced end too
        self.use(FAKE_END="killed")
        self.assertEqual(self.stub_log()[len(clean) + len(forced):], "")    # a kill leaves no line at all
        self.use(FAKE_END="crashed")
        self.assertTrue(self.stub_log().endswith("4 ❯ ERROR: QEMU exited unexpectedly!\n"))

    # A save needs proof of a clean end (the High of the third read): an end the image never logged as
    # a finished stop is not one.

    def test_a_killed_container_is_not_saved_as_the_baseline_the_third_reads_high(self):
        self.built()
        res = self.save("with the tools installed", rc=1, FAKE_END="killed")   # docker's kill, the OOM killer, power loss
        self.assertIn('log since its last start doesn\'t show a stop that finished ("Shutdown completed!")', res.stderr)
        self.assertEqual(self.disk("baseline"), "a new disk\n", res.stdout)
        self.assertNotIn("cp --reflink", self.log().split("docker logs")[-1])
        self.save("with the tools installed")                              # the step once more, stopped as asked
        self.assertEqual(self.disk("baseline"), "with the tools installed\n")

    def test_a_guest_whose_qemu_ended_by_itself_is_not_saved_as_the_baseline_the_third_reads_high(self):
        self.built()
        res = self.save("with the tools installed", rc=1, FAKE_END="crashed")
        self.assertIn("doesn't show a stop that finished", res.stderr)
        self.assertEqual(self.disk("baseline"), "a new disk\n", res.stdout)

    def test_an_update_or_a_create_whose_stop_isnt_proven_clean_saves_none(self):
        self.built()
        (self.vm / "updated").write_text("2026-01-01 10.0.19045.6456\n")
        for end in ("killed", "crashed", "forced"):
            Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
            res = self.vms("update", "win10", rc=1, FAKE_END=end, FAKE_DISK=str(self.vm / "storage" / "data.img"))
            self.assertIn("the next run restores the one from before this update", res.stderr)
            self.assertEqual(self.disk("baseline"), "a new disk\n")
            self.assertEqual((self.vm / "updated").read_text(), "2026-01-01 10.0.19045.6456\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        res = self.vms("create", "win10", "--yes", rc=1, FAKE_END="killed")
        self.assertIn("win10 is built, with no baseline", res.stderr)
        self.assertFalse((self.vm / "baseline").exists())

    def test_a_recipe_without_its_images_clean_line_saves_none(self):
        self.built()
        recipe = self.home / "recipes" / "win10" / "recipe.env"
        recipe.write_text("".join(line for line in recipe.read_text().splitlines(True) if not line.startswith("SHUTDOWN_CLEAN=")))
        Path(self.env["FAKE_LOG"]).write_text("")
        res = self.save(rc=1)
        self.assertIn("SHUTDOWN_CLEAN and SHUTDOWN_FORCED", res.stderr)
        self.assertNotIn("docker start", self.log())

    def test_either_of_the_images_two_lines_refuses_the_save(self):
        self.built()
        for line in ("❯ Windows is still running, sending SIGTERM... (1/110)", "❯ ERROR: Forcefully terminating QEMU, reason: SIGTERM..."):
            res = self.save("with the tools installed", rc=1, FAKE_STOP_LINES=line + "\n❯ Shutdown completed!")
            self.assertIn(line, res.stderr)
            self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.save("with the tools installed", FAKE_STOP_LINES="❯ Waiting for Windows to shut down... (1/100)\n❯ Shutdown completed!")
        self.assertEqual(self.disk("baseline"), "with the tools installed\n")

    def test_shutdown_completed_after_a_forced_end_doesnt_make_it_a_clean_one(self):
        """The image's finish() prints "Shutdown completed!" at the end of every stop it was signalled for,
        after it forced the guest's end too: the forced lines before it are what count."""
        self.built()
        for forced in ("❯ Windows is still running, sending SIGTERM... (95/100)\n",
                       "❯ Windows is still running, sending SIGTERM... (95/100)\n❯ ERROR: Forcefully terminating Windows, reason: SIGTERM...\n"):
            res = self.save("with the tools installed", rc=1,
                            FAKE_STOP_LINES="❯ Received SIGTERM signal, sending ACPI shutdown signal...\n" + forced + "❯ Shutdown completed!")
            self.assertIn("the guest didn't shut down by itself", res.stderr)
            self.assertTrue(self.stub_log().endswith("❯ Shutdown completed!\n"))
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        for doc in (ROOT / "README.md", ROOT / "vms" / "win10" / "recipe.env"):   # and neither says a clean stop is what logs it
            text = " ".join(doc.read_text().replace("#", " ").split())
            self.assertIn("after a forced end too", text)
            self.assertNotIn("a clean stop logs", text)

    def test_a_log_docker_wont_give_refuses_the_save(self):
        self.built()
        res = self.save("with the tools installed", rc=1, FAKE_NO_LOGS="1")
        self.assertIn("docker doesn't give coworker-win10's log", res.stderr)
        self.assertEqual(self.disk("baseline"), "a new disk\n")

    def test_a_recipe_that_names_a_baseline_but_no_forced_end_saves_none(self):
        self.built()
        recipe = self.home / "recipes" / "win10" / "recipe.env"
        recipe.write_text("".join(line for line in recipe.read_text().splitlines(True) if not line.startswith("SHUTDOWN_FORCED=")))
        Path(self.env["FAKE_LOG"]).write_text("")
        res = self.save("with the tools installed", rc=1)
        self.assertIn("not how its image's log shows a clean end and a forced end (SHUTDOWN_CLEAN and SHUTDOWN_FORCED", res.stderr)
        self.assertNotIn("cp --reflink", self.log())
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        (self.vm / "updated").write_text("2026-01-01 10.0.19045.6456\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        res = self.vms("update", "win10", rc=1, FAKE_DISK=str(self.vm / "storage" / "data.img"))
        self.assertIn("SHUTDOWN_FORCED", res.stderr)
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        self.assertEqual((self.vm / "updated").read_text(), "2026-01-01 10.0.19045.6456\n")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        res = self.vms("create", "win10", "--yes", rc=1)
        self.assertIn("win10 is built, with no baseline", res.stderr)
        self.assertFalse((self.vm / "baseline").exists())

    PIN = "sha256:16fd7c39a3e48bb946d29c59dc6015942e5b900a1fa5d7e5552053bfc48ee2ea"

    def test_the_forced_ends_words_are_trusted_only_of_a_container_that_runs_their_image(self):
        self.built()
        other = "sha256:" + "ab" * 32
        for env in ({"FAKE_IMAGE_ID": other, "FAKE_IMAGE_REF": "dockurr/windows:latest"},         # made by hand, from a tag
                    {"FAKE_IMAGE_ID": other, "FAKE_IMAGE_REF": f"dockurr/windows@{other}"},       # made before the pin moved
                    {"FAKE_IMAGE_ID": other, "FAKE_IMAGE_REF": f"dockurr/windows@{self.PIN}extra"}):
            Path(self.env["FAKE_LOG"]).write_text("")
            res = self.save("with the tools installed", rc=1, **env)
            self.assertIn(f"coworker-win10 runs the image {env['FAKE_IMAGE_REF']} ({other})", res.stderr)
            self.assertNotIn("docker start", self.log())
            self.assertIn(f"were read from {self.PIN}", res.stderr)
            self.assertNotIn("docker logs", self.log())
            self.assertNotIn("cp --reflink", self.log())
        self.assertEqual(self.disk("baseline"), "a new disk\n")
        for env in ({"FAKE_IMAGE_ID": other, "FAKE_IMAGE_REF": f"dockurr/windows@{self.PIN}"},    # pinned: an ID of its own (docker's classic store)
                    {"FAKE_IMAGE_ID": self.PIN, "FAKE_IMAGE_REF": "dockurr/windows:latest"}):     # a tag that is that image (the containerd store)
            self.save("with the tools installed", **env)
        self.assertEqual(self.disk("baseline"), "with the tools installed\n")

    def test_a_recipe_whose_pin_moved_past_its_words_saves_none(self):
        recipe = self.home / "recipes" / "win10" / "recipe.env"
        moved = "sha256:" + "cd" * 32
        text = recipe.read_text()
        recipe.write_text(text.replace(f"IMAGE=dockurr/windows@{self.PIN}", f"IMAGE=dockurr/windows@{moved}"))
        self.assertIn(moved, recipe.read_text())
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        res = self.vms("create", "win10", "--yes", rc=1)                   # the new image's words haven't been read
        self.assertIn(f"runs the image dockurr/windows@{moved}", res.stderr)
        self.assertIn("win10 is built, with no baseline", res.stderr)
        recipe.write_text("".join(line for line in text.splitlines(True) if not line.startswith("SHUTDOWN_READ_FROM=")))
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        res = self.vms("create", "win10", "--yes", rc=1)                   # nor does a recipe that doesn't say whose they are
        self.assertIn("were read from no image it names (SHUTDOWN_READ_FROM)", res.stderr)
        self.assertFalse((self.vm / "baseline").exists())

    def test_the_forced_ends_words_were_read_from_the_image_the_recipe_pins(self):
        """The two phrases are the pinned image's own (its /run/utils.sh: lines 309 and 147 in this pin). A recipe
        that moves IMAGE fails here until its shutdown scripts are read again and SHUTDOWN_READ_FROM follows."""
        text = (ROOT / "vms" / "win10" / "recipe.env").read_text()
        image = [line for line in text.splitlines() if line.startswith("IMAGE=")][0].split()[0]
        read_from = [line for line in text.splitlines() if line.startswith("SHUTDOWN_READ_FROM=")][0].split("=", 1)[1]
        self.assertEqual(image.split("@")[1], read_from)
        self.assertEqual(read_from, "sha256:16fd7c39a3e48bb946d29c59dc6015942e5b900a1fa5d7e5552053bfc48ee2ea")
        self.assertIn('SHUTDOWN_FORCED="is still running, sending SIGTERM|Forcefully terminating"', text)
        self.assertIn('SHUTDOWN_CLEAN="Shutdown completed!"', text)

    # -- finding 1: the real image ends a clean stop with exit code 143, and a save goes by its log

    def test_create_saves_a_baseline_after_the_real_images_clean_stop_finding_1(self):
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        self.vms("create", "win10", "--yes", rc=0)
        self.assertIn("by vms create", (self.vm / "baseline" / "saved").read_text())
        self.assertIn("Shutdown completed!", self.stub_log())

    def test_update_saves_a_baseline_after_the_real_images_clean_stop_finding_1(self):
        self.built()
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        self.vms("update", "win10", rc=0)
        self.assertIn("by vms update", (self.vm / "baseline" / "saved").read_text())

    def test_baseline_saves_after_a_runs_clean_stop_of_the_real_image_finding_1(self):
        self.built()
        self.use()                                                         # the run stops the VM it started, cleanly
        self.save()
        self.assertIn("by vms baseline -- true", (self.vm / "baseline" / "saved").read_text())

    def stub_log(self):
        return Path(self.env["FAKE_EXISTS"] + ".log").read_text()

    def test_without_reflink_a_baseline_is_refused_and_there_is_no_full_copy(self):
        self.built()
        for env in ({}, {"COWORKER_VM_FULL_COPY": "1"}):                   # the setting it once had asks for nothing now
            Path(self.env["FAKE_LOG"]).write_text("")
            res = self.save("with the tools installed", rc=69, FAKE_NO_REFLINK="1", **env)   # refused at its restore
            self.assertIn("couldn't copy", res.stderr)
            self.assertIn("Operation not supported", res.stderr)
            self.assertIn("there is no copying in full instead", res.stderr)
            self.assertNotIn("FULL_COPY", res.stderr)
            self.assertEqual(self.disk("baseline"), "a new disk\n")          # the last one stays whole
            self.assertFalse((self.vm / "baseline.new").exists())
            res = self.use(rc=69, FAKE_NO_REFLINK="1", **env)              # as a run is
            self.assertIn("there is no copying in full instead", res.stderr)
            self.assertNotIn("docker start", self.log())
            self.assertEqual(self.log().count("cp "), self.log().count("cp --reflink=always"))   # no other kind of copy is tried
            self.assertEqual(sorted(p.name for p in (self.vm / "storage").iterdir()), ["data.img", "vmctl.py", "windows.vars"])
            self.assertTrue((self.vm / "restoring").exists())             # the refused restore's mark: the next start restores
            (self.vm / "restoring").unlink()
        self.assertNotIn("FULL_COPY", (ROOT / "libexec" / "vms").read_text() + (ROOT / "README.md").read_text())

    def test_update_without_reflink_saves_nothing_or_isnt_begun(self):
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        self.vms("create", "win10", "--yes", rc=1, FAKE_NO_REFLINK="1")    # built, with no baseline
        Path(self.env["FAKE_LOG"]).write_text("")
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        out = self.vms("update", "win10", rc=0, FAKE_NO_REFLINK="1").stdout   # no baseline: its work, exit 0, nothing copied
        self.assertIn("up to date, build", out)
        self.assertIn("vms update doesn't make the first one", out)
        self.assertNotIn("cp --", self.log())
        self.save()                                                        # a VM that has one, on a filesystem that lost its reflinks
        Path(self.env["FAKE_LOG"]).write_text("")
        (self.vm / "updated").write_text("2026-01-01 10.0.19045.6456\n")
        res = self.vms("update", "win10", rc=69, FAKE_NO_REFLINK="1")      # the restore is refused, and the update isn't begun
        self.assertIn("there is no copying in full instead", res.stderr)
        for word in ("docker start", "schtasks"):
            self.assertNotIn(word, self.log())
        self.assertEqual((self.vm / "updated").read_text(), "2026-01-01 10.0.19045.6456\n")

    def test_create_without_reflink_builds_the_vm_and_says_it_has_no_baseline(self):
        Path(self.env["FAKE_RESULTS"]).write_text("DONE installed=0 failed=0 reboot=0\n")
        res = self.vms("create", "win10", "--yes", rc=1, FAKE_NO_REFLINK="1")
        self.assertIn("win10 is built, with no baseline", res.stderr)
        self.assertFalse((self.vm / "baseline").exists())
        out = self.use().stdout                                            # and its runs go on as they did
        self.assertIn("win10 has no baseline (vms baseline win10 --yes -- COMMAND makes one): started as it was left", out)
        self.use()
        self.assertEqual((self.tmp / "seen").read_text(), "a new disk\nleft by a run\n")

    def test_the_real_cp_takes_the_copys_flags(self):
        """With the machine's own cp: a baseline where the tests' filesystem has reflink, the refusal where it hasn't."""
        self.built()
        probe = subprocess.run(["cp", "--reflink=always", str(self.vm / "vm.env"), str(self.tmp / "probe")], capture_output=True)
        env = {k: v for k, v in self.env.items() if k != "COWORKER_CP"}
        d = self.project("one", {"vms": {"win10": {"os": WIN}}})
        run = ["sh", VMS, "run", "win10", d, "--", "sh", "-c", 'cat "$VM_HOME/storage/data.img"']
        res = subprocess.run(["sh", VMS, "baseline", "win10", "--yes", "--", "sh", "-c", 'echo "with the tools installed" > "$VM_HOME/storage/data.img"'],
                             capture_output=True, text=True, timeout=60, env=env)
        if probe.returncode == 0:
            self.assertEqual(res.returncode, 0, res.stderr)
            (self.vm / "storage" / "data.img").write_text("left by a run\n")
            res = subprocess.run(run, capture_output=True, text=True, timeout=60, env=env)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("with the tools installed", res.stdout)
        else:
            self.assertEqual(res.returncode, 69, res.stdout)               # refused at its restore, the VM not started
            self.assertIn("there is no copying in full instead", res.stderr)
            res = subprocess.run(run, capture_output=True, text=True, timeout=60, env=env)
            self.assertEqual(res.returncode, 69, res.stdout)               # nor a restore: the VM isn't started
            self.assertIn("its baseline couldn't be restored", res.stderr)


if __name__ == "__main__":
    unittest.main()
