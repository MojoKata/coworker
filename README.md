# coworker

How projects that share one development machine share its big, slow-to-make things (installer
ISOs and other large downloads, virtual machines) without stepping on each other, and say what the
machine must have installed and reachable for them. The shared thing
records who uses it, so no project's documents need to name another.

This repository is the source. Each project carries it as a **git submodule** at `coworker/`, and
the commands are **installed** from there into the machine's coworker home, which also holds the
shared things. A project calls coworker through its submodule, which checks the installed coworker
and hands the call to it ([Protocol](#protocol)).

| Where | What |
|---|---|
| a project's `coworker/` (a submodule of this repository) | the launcher (`bin/coworker`, and `bin/deps`, `bin/vms`, `bin/downloads` linked to it), what it installs (`libexec/`, `install.sh`), and `PROTOCOL` |
| `$COWORKER_HOME` (`~/coworker` unless set) | the installed commands and the shared things |
| `$COWORKER_HOME/bin/downloads` | shares large downloads ([Downloads](#downloads)) |
| `$COWORKER_HOME/bin/vms` | shares virtual machines ([VMs](#vms)) |
| `$COWORKER_HOME/bin/deps` | checks what the projects need installed and reachable ([Dependencies](#dependencies)) |
| `$COWORKER_HOME/bin/containers` | the container images the projects declare, and the ones no project claims ([Container images](#container-images)) |
| `$COWORKER_HOME/.coworker/deps.json` | coworker's own needs, installed from this checkout's |
| `$COWORKER_HOME/projects/` | each project `deps` has seen: `<project>` holds its checkout's path |
| `$COWORKER_HOME/downloads/` | the downloads, with their checksums and claims |
| `$COWORKER_HOME/vms/` | the VMs' folders, with their claims (each project's needs of the VM) and locks |
| `$COWORKER_HOME/VERSION` | what's installed (`git describe` of the checkout it came from) |
| `$COWORKER_HOME/PROTOCOL` | the installed protocol, `MAJOR.MINOR` ([Protocol](#protocol)) |

`COWORKER_HOME` is the one setting a machine needs; the commands use `${COWORKER_HOME:-$HOME/coworker}`.
`COWORKER_UNATTENDED=1` is for CI, where there's no human ([A new machine](#a-new-machine)).

## Installing

From any project that carries coworker, and only as a human's call (or on their say-so):

    coworker/bin/coworker install [--change]

It runs the submodule's `install.sh`, which copies `libexec/downloads`, `libexec/vms` and
`libexec/deps` into `$COWORKER_HOME/bin` (copies, not links), `.coworker/deps.json` into
`$COWORKER_HOME/.coworker/` and `PROTOCOL` beside it, writes `VERSION`, and creates `downloads/` and
`vms/` if they're missing. It never touches what's in them. Over an install of another protocol it
needs `--change` ([Protocol](#protocol)); without it, it says what would change for which projects
and exits 3. No separate clone of coworker is needed; one is only for working on coworker. Versions
are this repository's tags.

(Versions 1 and 2 of the protocol lived as a `coworker/` folder copied into each project; version 2
made a run that starts a VM stop it; version 3 added `deps` and a project's `.coworker/deps.json`;
version 4 made `coworker/` a submodule that checks the install and hands over.)

## In a project

- **Its name.** A project's name is its checkout directory's name (`~/MyProject` claims as
  `MyProject`): letters, digits, `-` and `_`. `deps` and `vms run` take it from the directory; a script
  that calls `downloads` or `vms claim` itself passes the same (`"$(basename "$HERE")"`).
- **Carrying coworker.** `git submodule add https://github.com/MojoKata/coworker.git coworker`, and
  a bump is `git -C coworker checkout <tag>` and a commit. The machine's projects move to a new
  protocol together ([Protocol](#protocol)).
- **Calling the commands.** Always through the submodule; never the installed copies directly (they
  refuse to change shared state for a caller that doesn't say its protocol). The first line of each
  script:

      "$HERE/coworker/bin/deps" register "$HERE"

  then `"$HERE/coworker/bin/vms" ...` and `"$HERE/coworker/bin/downloads" ...`. Nothing else: the
  submodule finds the install, checks it and says what to do when it's missing or doesn't match.
  `register` never fails a script, even with nothing installed (a project's own container), so a
  script that runs itself again in a container needs no check of its own.
- **Its first step on a machine** is `coworker/bin/coworker status` ([A new machine](#a-new-machine)).

- **What it needs of the machine.** `.coworker/deps.json` in the project's checkout, version-controlled
  with the project ([Dependencies](#dependencies)).
- **Where it's written down.** The project's own documents say what it claims and why. Nothing here
  names a project.

## Protocol

`PROTOCOL` holds `MAJOR.MINOR`. A minor adds something and keeps every earlier client of the same
major working; a major changes the shared state or what a command means.

**The handshake.** Every call through a project's submodule reads the installed `PROTOCOL` and:

| Installed vs the project's submodule | Result |
|---|---|
| same major, installed minor ≥ the submodule's | hands the call to `$COWORKER_HOME/bin/<command>`, with `COWORKER_CLIENT_PROTOCOL` (the submodule's) and `COWORKER_HOME` |
| older minor, or another major (or protocol 3, which wrote no `PROTOCOL`) | exit 3: both numbers, the machine's projects, and `coworker/bin/coworker install --change` |
| nothing installed | `deps register`: one line on stderr, exit 0. Anything else: exit 3 and `coworker/bin/coworker install` |

The installed commands check from their side too: `vms run`, `claim`, `release`, `lock`, `downloads
fetch`, `claim`, `release`, `vms create`, `update`, `baseline`, and `deps register`, `status` refuse
(exit 3) a call that doesn't carry a protocol they serve. Looking (`list`, `env`, `check`, `hosts`, `install`) is anyone's.

What the launcher reads of an install, `${COWORKER_HOME:-~/coworker}`, its `bin/<command>` and its
`PROTOCOL`, stays the same in every version, so any launcher can talk to any install.

**Moving to a new protocol.** All the machine's projects move together, with the install, and
nothing changes the install by itself: the machine's owner bumps each project's submodule, then runs
`coworker/bin/coworker install --change` once. A project that was missed gets exit 3 and what to do.

**Protocol 5.0** is a major because it changes what a command means: `vms run` puts a shared VM's
disk back to its baseline before it starts the VM ([A VM's baseline](#a-vms-baseline)), so what a
run leaves in the guest no longer reaches the next run, and `vms update` works from that baseline.
A VM that one project's `--keep-vm` left running is stopped and restored by another project's run.
It adds `vms baseline` and `vms run --keep-state`. Every project's coworker submodule moves to 5.0
with the install: a project still at 4.x gets exit 3 from its calls (the handshake above) until its
submodule is bumped, and a 5.0 project gets the same from a 4.x install. Before moving, a project
checks that its runs copy their evidence out of the guest before they end.

**Exit 3** always means "waiting on a human", with the command to run. The commands' other codes:
1 and 2 for errors, 65, 69 and 75 for VMs ([The command](#the-command)).

## A new machine

    coworker/bin/coworker status [--no-network] [DIR]

is a project's first step on any machine (`DIR`: the project the submodule is in). It does the
handshake, registers the project, does what needs no human, and lists what's waiting on one, each
with its command (exit 3; 0 when nothing waits). The rule: what changes what other projects use,
needs root, or is costly to undo is a human's call; what's read-only or the project's own is
automated.

| Step | Who |
|---|---|
| `git clone --recurse-submodules`, or `git submodule update --init coworker` | automated (the project's own folder) |
| `coworker status`: the handshake, `deps check` | automated (read-only) |
| Installing coworker on the machine for the first time | **asked**: the machine joins, and `COWORKER_HOME` is a machine-wide choice |
| Any change to the installed coworker | **asked** ([Protocol](#protocol)) |
| `deps register` | automated (adds this project, changes nothing for others) |
| The project's own `.venv`, build caches, images | automated |
| Pips (the user's site) and tools (`~/.local/bin`, an SDK, Nix) | **asked**: the machine's projects share them |
| Host packages (`deps install --sudo`, root) | **the human runs it** |
| Claiming a VM or download, `vms run` under the lock | automated |
| Downloading a missing ISO | automated (claimed, and removed with its last claim) |
| Creating a VM | **asked**: hours and big disks, and the VM is shared |
| Saving a VM's baseline by hand (`vms baseline VM -- COMMAND`) | **asked**: every project's runs start from it |
| A protocol mismatch | **asked** |

**Unattended (CI).** With `COWORKER_UNATTENDED=1`, set explicitly (never inferred from `CI`), every
**asked** step is done instead: the launcher installs coworker (with `--change`) rather than exit 3,
and `status` runs `deps install`, each missing tool's `how`, and the host packages through `sudo -n`
(which fails rather than prompts). Nothing waits: what still can't be done exits 1. A client's CI:

    - uses: actions/checkout@<sha>
      with: { submodules: true }
    - run: COWORKER_UNATTENDED=1 coworker/bin/coworker status

## Downloads

One folder, `$COWORKER_HOME/downloads`, for every large download the projects need (installer ISOs
above all), so each is downloaded once, checked once, and deleted only when no project needs it any
more.

| File | What it is |
|---|---|
| `<file>` | the download, complete and checked |
| `<file>.sha256` | its SHA-256, as `<hash>  <file>` (what `sha256sum -c` reads) |
| `<file>.<project>` | an empty file: that project needs it (a *claim*) |
| `<file>.part` | a download in progress or stopped; `fetch` resumes it |
| `<file>.lock` | held while `fetch` downloads that file, so a second one waits |
| `<file>.bad` | a copy that failed its SHA-256 and was set aside; delete it once looked at |

A project isn't named `sha256`, `sha256sum`, `part`, `lock` or `bad`.

    downloads fetch   FILE PROJECT URL SHA_URL
    downloads claim   FILE PROJECT
    downloads release FILE PROJECT
    downloads list    [--verify]

- **`fetch`** downloads `URL` as `FILE.part`, checks its SHA-256 against `SHA_URL`, renames it into
  place and claims it for `PROJECT`. `SHA_URL` may be the one hash or a mirror's list that names the
  file (a `sha256sum.txt`); the hash is kept as `FILE.sha256`. Run the same command again after a
  failure and it resumes from the `.part`. A file already there and matching is only claimed; one
  that doesn't match is set aside as `.bad` and fetched again. A host the machine can't reach
  directly is fetched through a container (`curlimages/curl`), when Docker is there.
- **`claim`** records that a project needs a file already there (or about to be).
- **`release`** removes a project's claim; with the last claim gone it removes the file and its
  `.sha256`, `.part`, `.bad` and `.lock`.
- **`list`** lists every file, there or claimed and still on its way, with its size and claims;
  `--verify` checks each against its SHA-256 (it reads every file: a minute or two).

Rules:

- **Never** download into a project's own folders, and never delete a file a project still claims:
  `release` is the only way a download leaves.
- A project checks a file's SHA-256 before using it (`sha256sum -c --status <file>.sha256` in the
  folder); `fetch` does on every download.
- A project claims what it uses when it starts using it (its scripts can run `claim` each time: it's
  idempotent), and releases it when it's done with it for good, not after each run.

Maintenance:

- **What's there and who needs it:** `downloads list`. A file listed *unclaimed* is needed by no
  project: ask the machine's owner, then delete it (or `claim` it for the project that does need it).
- **Leftovers:** a `.part` no download is running for can be resumed (`fetch`, same arguments) or
  deleted; a `.bad` can be deleted once looked at; a `.lock` with no file is harmless.
- **Replacing a file with a newer release:** fetch the new one under its own name, move each
  project's claim to it as that project moves (`claim` the new, `release` the old), and the old one
  goes with its last claim.
- **A file a VM boots from** belongs to the VM's folder; a hard link to it in `downloads/`, claimed
  like any other, shares the space instead of keeping two copies.

## VMs

A VM that more than one project tests on (a Windows VM, say) is kept in `$COWORKER_HOME/vms`,
described once, and used by one project at a time. A VM only one project uses stays in that
project's own folders; this is for the shared ones.

| File | What it is |
|---|---|
| `<vm>/` | the VM's folder: its disks, its `README.md` and its `vm.env` |
| `<vm>/README.md` | what the VM is, how it was built, how to rebuild it, and what it keeps for everyone |
| `<vm>/vm.env` | how a project reaches it (below) |
| `<vm>/baseline/` | the copy of its disk that every run starts from ([A VM's baseline](#a-vms-baseline)) |
| `<vm>/left-running` | the project whose `--keep-vm` left the VM running, written under the lock |
| `<vm>.<project>` | an empty file: that project needs the VM (a *claim*) |
| `<vm>.lock` | held while a project uses the VM; while held, it names the holder |

A VM's name is letters, digits, `-`, `_` and `.`; a project isn't named `lock`.

A VM that runs in a Docker container has the container named `coworker-<vm>` (the VM `win10`
runs as `coworker-win10`), so `docker ps` says which containers are the shared VMs. Its `vm.env`
names it as `VM_CONTAINER`, and scripts use that rather than the name itself.

### `vm.env`

Shell assignments; paths are relative to the VM's folder.

| Setting | What it is |
|---|---|
| `VM_OS` | what runs in it, e.g. `Windows 10 Pro 22H2` |
| `VM_CONTAINER` | the Docker container that runs it, if one does: `coworker-<vm>` (`docker start` starts it) |
| `VM_SSH_HOST` | where its SSH server is reached (default `127.0.0.1`) |
| `VM_SSH_PORT` | that port (required) |
| `VM_SSH_USER` | the account a project's scripts sign in as (required) |
| `VM_SSH_KEY` | the private key for it (required) |
| `VM_KNOWN_HOSTS` | the VM's host key, as `ssh` keeps it (default `known_hosts`) |

The account, password, key and ports are the VM's, not a project's: every project uses the same
ones, and a rebuild keeps them.

### The command

    vms run     VM DIR [--keep-vm] [--keep-state] [--no-wait] -- COMMAND [ARG...]
    vms claim   VM PROJECT
    vms release VM PROJECT
    vms lock    VM PROJECT [--no-wait] -- COMMAND [ARG...]
    vms env     VM
    vms list
    vms create  VM [--yes]
    vms update  VM
    vms baseline VM [--yes] -- COMMAND [ARG...]

- **`run`** is the one call a project's script makes: `DIR` is the project's checkout. It
  1. claims the VM for the project (named after its checkout directory) with what the project needs of the VM
     (its `"vms"` entry, [below](#what-a-project-needs-of-a-vm)) written into the claim;
  2. merges every claimant's needs, and stops (exit **65**) if they can't all hold;
  3. checks that the host has what using the VM takes (exit **1**: `deps install`); the project's
     other needs are only mentioned;
  4. takes the lock (waiting for another project's run; `--no-wait`: exit **75**);
  5. if the VM's container is down, restores the VM's [baseline](#a-vms-baseline) (unless
     `--keep-state`; exit **69**, the VM not started, if it can't be restored) and starts it. A VM
     that another project's `--keep-vm` left running is stopped first, so that this run starts
     from the baseline too; one this project left running is used as it is. Then it waits
     for SSH (`COWORKER_VM_BOOT_WAIT`, 900 s), and checks the guest against the merged needs (exit
     **69** if it falls short);
  6. runs `COMMAND` with `COWORKER_VM_LOCKED=<vm>` and every `vms env` setting exported;
  7. stops the VM if this run started it, pass or fail (or Ctrl-C), unless `--keep-vm`.

  The exit is `COMMAND`'s otherwise. A script re-runs itself under it:

      [ -n "${COWORKER_VM_LOCKED:-}" ] || exec "$HERE/coworker/bin/vms" run win10 "$HERE" -- sh "$0" "$@"

- **`claim`** records that a project needs the VM. A script can run it each time: it's idempotent.
- **`release`** removes a project's claim. It never deletes a VM: with the last claim gone it says
  so, and the machine's owner decides.
- **`lock`** runs a command holding the VM's lock, and nothing more: it neither starts the VM nor
  restores its baseline (`run` does both). A second project's run waits, after saying whose
  run it waits for (`--no-wait`: exits 75 instead). `COMMAND` sees `COWORKER_VM_LOCKED=<vm>`, so a
  script can re-run itself under it:

      [ -n "${COWORKER_VM_LOCKED:-}" ] || exec "$HERE/coworker/bin/vms" lock win10 myproject -- "$0" "$@"

- **`env`** prints how to reach the VM, for a script to `eval "$("$HERE/coworker/bin/vms" env win10)"`:
  `VM_HOME` (the VM's folder) and each `vm.env` setting, with the key and known-hosts paths made
  absolute.
- **`list`** lists each VM, what it is, its claims, and who holds it now.

Rules:

- **One project at a time.** Hold the lock for the whole use, from starting the VM to the last file
  copied back. The projects share its ports, its desktop and its signed-in session.
- **Every run starts from the baseline, so copy out what you want to keep.** `vms run` puts the
  VM's disk back to its [baseline](#a-vms-baseline) before it starts the stopped VM: what the run
  before left in the guest is gone, whether it passed, failed or was killed. A run's evidence (logs,
  screen captures, crash dumps, built files) is copied to the host before the run ends; nothing in
  the guest outlives the VM's next start.
- **Leave it as you found it.** It still holds: a VM a project left running (`--keep-vm`) isn't
  restored for that project's next run, and a VM with no baseline never is. A setting changed for a run (the
  screen's size, say) is put back or not saved. A project's files go in folders named after the
  project (on Windows, `C:\Users\Public\<project>-…`). What a project installs, it uninstalls,
  unless the VM's `README.md` lists it as kept for everyone (those are in the baseline).
- **A run that starts the VM stops it.** `vms run` starts the VM if it isn't running, and then
  stops it when the run ends, pass or fail, still holding the lock: an idle VM holds its memory for
  nothing. `--keep-vm` keeps it running, for that project's runs back to back: the project is
  noted in `<vm>/left-running`, its own later runs find the VM running and leave it running, and
  the VM is that project's to stop. Another project's run doesn't wait for that: it stops the VM,
  restores the baseline and starts it, and stops it at its end like any VM it started. (A VM with
  no baseline, found running, is used and left running by any project's run, as before protocol
  5.0.)
- **Needs are merged, and a clash stops the run.** Each project says what it needs of a VM in its
  own `deps.json`; `vms run` combines them all and refuses (65, 69, 1) rather than run on a VM some
  project can't use. The agent working at the time sorts it out: in coworker, the project, the VM or
  the system, with the machine's owner where it's theirs.
- **The VM itself is everyone's.** Its account, password, key, ports, operating-system version and
  update policy change only by the machine's owner, through its `README.md`, and a rebuild keeps
  what `vm.env` says.

Maintenance:

- **What's there, who needs it, who's using it:** `vms list`. A VM listed *unclaimed* is needed by
  no project: ask the machine's owner before deleting it.
- **A held lock with no run behind it** can't happen: the lock is a `flock` on `<vm>.lock`, and it
  goes with the process that holds it. The file's text is only the last holder's name.
- **Adding a VM:** its folder in `vms/`, with `README.md` and `vm.env` (and, if a container runs
  it, the container named `coworker-<vm>`); then each project that needs it claims it.

### A VM's baseline

A VM's **baseline** is a copy of its disk as every run is to find it (protocol 5.0): the operating
system, updated, with the third-party tools the projects' runs use (Git for Windows, the pinned
Python, and the like) installed. It's kept in `<vm>/baseline/`: a copy of each file of `<vm>/storage/`
that the VM's recipe names (`BASELINE` in `recipe.env`; for `win10`, `data.img`, the disk, and
`windows.vars`, the UEFI variables), and `saved`, which says when it was saved and by what.

- **Saved** from the stopped VM, under its lock, by `vms create` and `vms update` when they finish,
  and by `vms baseline VM -- COMMAND` (below), the only save by hand. That last is a human's call,
  as `create` is: without `--yes` it says what it would replace and for which projects, and exits
  3 (`COWORKER_UNATTENDED=1` counts as yes). There is no saving a stopped VM as someone left it: a
  disk is saved only at the end of a step that `vms` started from the baseline and stopped itself
  (`vms baseline VM --yes` with no `COMMAND` is refused, exit 2). Every save refuses a VM that is
  running (the copy would be of a disk in use), and one with no recipe to name the files. No save
  takes a disk the guest didn't close: a save needs proof of a clean end. Before it, `vms` reads
  the container's log since its last start (`docker logs --since` its `StartedAt`), which must
  show the image's line for a stop that finished (the recipe's `SHUTDOWN_CLEAN`; for `win10`,
  `Shutdown completed!`) and none of its lines for a forced end (`SHUTDOWN_FORCED`: `is still
  running, sending SIGTERM` or `Forcefully terminating`; the image prints `Shutdown completed!`
  after a forced end too, so that line alone proves nothing). Anything else refuses the save (exit
  1, the last baseline kept): a container that was killed or lost power (no line at all), a QEMU
  that ended by itself (`QEMU exited unexpectedly!`), a log docker won't give, a container never
  started since it was made, and a recipe that names `BASELINE` without those words. So a guest
  shut down from inside Windows can't be saved either: the image logs a finished stop only when it
  was asked to stop, and `vms` always stops the VM itself before a save (`create`, `update` and
  `baseline` do). After a refusal the step is run again, and the refusal names it: `vms update`,
  the same `vms baseline VM --yes -- COMMAND`, or after a `create`, `vms baseline VM --yes --
  true`, which starts the VM and stops it once more and saves it. The words are one image's, so the recipe names it (`SHUTDOWN_READ_FROM`, the digest of the
  image they were read from), and a save is refused when the container runs another: one made
  before the recipe's pin moved, or by hand. The container's exit code isn't read: the image ends
  a clean stop with 143, the signal's code, as it does a forced one. A new baseline replaces the last one
  whole, or not at all.
- **Saved by hand, and a tool added for everyone, in one step:** `vms baseline VM --yes -- COMMAND
  [ARG...]`. `COMMAND` is what makes the guest as every run is to find it; `true` changes nothing,
  for the first baseline of a VM that is so already. Under
  one hold of the lock it restores the baseline (a VM with none yet is used as it is), starts the
  VM and waits for SSH, runs `COMMAND` as `vms run` runs one (`COWORKER_VM_LOCKED` and every `vms
  env` setting exported), stops the VM, and saves the result as the baseline. It saves only if
  `COMMAND` exited 0 and the stop is proven clean; otherwise nothing is saved, the exit is
  `COMMAND`'s (or the save's), and the next run restores the baseline as it was. `COMMAND` reads
  what `vms` was given to read (a pipe, a file, the terminal). `COMMAND` has a
  deadline, since it runs holding the lock that every project's runs wait for:
  `COWORKER_VM_COMMAND_WAIT` seconds (3600 unless set). A `COMMAND` still running then (an
  installer waiting for an answer no one gives) is ended with what it started (`timeout`: TERM, and
  KILL 30 s later for `COMMAND`; then whatever is left of `COMMAND`'s process group is killed, as
  it is whenever `COMMAND` ends, so nothing it started outlives it), the VM is stopped, nothing is
  saved, and the exit is **124**. That is also the exit of a `COMMAND` that exits 124 by itself
  before the deadline: the message tells them apart (`hadn't finished after N s` for the deadline,
  `exited 124` for the other). Run in the foreground of a terminal (whatever `vms`' own input is: `COMMAND` may ask on
  `/dev/tty`), `COMMAND` stays in the terminal's foreground process group so that it can read it,
  and only `COMMAND` itself is ended: what it started there is left
  running, for the person at the terminal to end (Ctrl-C reaches it). Nothing left behind, there
  or in a session of its own, can keep the VM's lock: `COMMAND` isn't given it. Until a start
  restores it, what `COMMAND` did is still on the stopped disk: a run that says `--keep-state`
  starts on it (a save by hand doesn't take it: it restores first). What would refuse
  the save anyway (a running VM, a restart policy, a recipe without its words, a container of
  another image; and for a VM with no baseline yet, a file of the baseline missing from `storage/`
  or a filesystem without reflinks, found by a throwaway copy) is looked at before the VM is
  started, so `COMMAND`'s work isn't done for nothing.
  No run comes in between the install and the save, since both are under the one lock. For
  example, a script that copies an installer to the guest and runs it there, with the VM's own
  `scp.sh` and `ssh.sh`:

      #!/bin/sh
      # install-python.sh, run as: coworker/bin/vms baseline win10 --yes -- ./install-python.sh
      set -eu
      exe=python-3.13.1-amd64.exe
      "$VM_HOME/scp.sh" "$exe" "$VM_SSH_USER@127.0.0.1:C:/coworker/"
      "$VM_HOME/ssh.sh" "\$p = Start-Process -Wait -PassThru C:\\coworker\\$exe -ArgumentList '/quiet','InstallAllUsers=1'
                         Remove-Item C:\\coworker\\$exe
                         exit \$p.ExitCode"
      "$VM_HOME/ssh.sh" "& 'C:\\Program Files\\Python313\\python.exe' --version"

  The guest's SSH shell is PowerShell, which starts a graphical installer and comes straight back:
  `Start-Process -Wait -PassThru` waits for it and gives its exit code, which the script passes on
  so that a failed install saves nothing. The tool is checked by its full path, since a session's
  `PATH` is the one it began with, and the uploaded installer is removed so it isn't saved too.
  The VM's own `README.md` lists what its baseline holds for everyone, so add the tool there too.
- **Restored** by `vms run` before it starts a stopped VM, under the lock it holds: at the start of
  a run rather than its end, so a run that crashed or was killed never leaves its state for the
  next. It's said in the run's output (`win10: restored to its baseline of <when>`). `vms update`
  restores it too before it starts the VM, and saves the next baseline only from that: an update
  is made on the baseline, so it never saves what a run left.
- **The first baseline is made by hand.** `vms update` saves a baseline only for a VM that already
  has one. For a VM without (one built before protocol 5.0, or whose save failed), it updates the
  VM as it finds it, saves nothing, and says to run `vms baseline VM --yes -- COMMAND`: that disk
  holds whatever the runs before left, and only a human can say what makes the guest clean of it
  and gives it the tools everyone needs (`COMMAND`; `true` if it is so already). (`vms create` does save one: a newly installed guest has had no runs.)
- **Not restored** for the project that left the VM running: a run that finds the VM running,
  left so by its own project's `--keep-vm` (`<vm>/left-running` says whose), starts on the state
  the VM is in, and says so; that is what `--keep-vm` is for. **Every other run starts from the
  baseline:** a VM that another project left running, or that is running with no project's
  `--keep-vm` behind it (started by hand), is stopped (`docker stop -t 120`; exit 69 if it won't
  stop), restored and started, and the run says whose VM it stopped. So no project's run starts on
  what another project left, and a project that leaves the VM running loses the guest's state to the
  next project's run: what it wants to keep is copied out, as at the end of any run. With
  `--keep-state` a run takes the running VM as it is, whoever left it; the note of who left it
  running goes then (its state is no longer only theirs), so the run after starts from the
  baseline, unless this run says `--keep-vm` too and so makes the VM its own project's. The note
  goes as well whenever `vms` starts the container (`run`, `update`, `create`). `vms baseline` refuses a
  running VM (exit 1, naming who left it running), and so does `vms update` of a VM that has a
  baseline, rather than save a project's state as everyone's: stop it first. A VM with no baseline (none saved yet, or a recipe that names no
  `BASELINE`, or no recipe or container) is updated as it is found, running or not, and left as it
  was found: nothing of it is saved.
- **`--keep-state`** starts the stopped VM as it was left, without restoring (to look at what a
  failed run left, or to carry state from one run to the next). It's that run's choice only: the
  next run restores as usual unless it says `--keep-state` too.
- **Restarts inside a run** are the run's own (a script may restart Windows as often as it likes):
  the baseline is restored only when `vms` starts a stopped VM.
- **A restore that fails** (a full disk, say) stops the run with exit 69 before the VM is started,
  and no file of the disk is replaced until every one is copied, so no run sees a disk that is part
  old, part new. Until a restore has finished, the next start restores again, `--keep-state` or not.
- **The container is started only through `vms`** (`vms run`, `vms update`), never by `docker
  start`, a compose file or a restart policy: `vms` copies the disk of a stopped VM under its lock,
  and a start from outside is the one thing the lock doesn't hold off. `vms` refuses to copy when
  the container has a restart policy (exit 69, with `docker update --restart=no`), and it looks at
  the container again around the copies: one started meanwhile stops the run or the save (exit 69),
  a save keeps the last baseline, and a VM started while its files were being put back isn't used:
  the next run stops it and restores it again, whoever's it is and `--keep-state` or not.
- **A copy is a reflink** (`cp --reflink=always`): instant, and it costs only the blocks that change
  afterwards, so a 64 GB disk's baseline takes no time and, at first, no space. It needs a
  filesystem that has reflinks under `$COWORKER_HOME/vms` (XFS made with `reflink=1`, Btrfs; `xfs_info`
  says). Where there are none, saving and restoring are refused, with the reason, and there is no
  copying in full instead: a baseline is meant to be cheap, so it fails where it can't be rather
  than copy 20 GB at every run. There `create` builds the VM and then exits 1, saying it has no
  baseline, and `vms baseline` exits 1 before it starts the VM; a VM with no baseline is started as it was left, as before
  protocol 5.0 (each run says so), and `update` updates it as it finds it, saves nothing and exits
  0. A VM that has a baseline and is moved to such a filesystem isn't started by `vms` at all (exit
  69 at the restore) until its `baseline/` is removed.
- **What it costs:** the blocks a run changes, until the next restore gives them back; and after
  `update` or `baseline`, whatever changed since the last baseline.

## Dependencies

Each project says in its own `.coworker/deps.json` what the machine must have for it: host packages,
pips in the system Python, tools from their own installers, and network hosts it reaches. `deps` reads those files, and coworker's
own, and says what's missing, installs it, and lists the hosts for the machine's firewall. The
install has two halves: what the user can install (the pips), which an agent runs, and the host
packages, which need root and which the machine's owner runs with `sudo`.

    deps check   [--no-network] [DIR...]
    deps install [--dry-run] [DIR...]                 as the user, never root
    sudo ~/coworker/bin/deps install --sudo [--dry-run] [DIR...]   as root only
    deps hosts   [DIR...]
    deps register DIR
    deps status  [--no-network] DIR                   through coworker status

- **`check`** lists every need with what's installed and whether it's met, and whether each host
  answers. Exit 1 if anything is missing, out of range or unreachable; 2 if a `deps.json` is wrong or
  two projects' needs clash.
- **`install`** (as the user; it refuses to run as root) installs the missing pips into the user's
  site (`pip install --user`, after `ensurepip --user` when the Python has no pip), checks again, and
  says which host packages are left for the `--sudo` run. Exit 0 only when nothing is left.
- **`install --sudo`** (as root; it refuses otherwise, except with `--dry-run`, which says so on
  stderr and prints the commands anyway) installs the missing host packages with one
  `dnf install` (or `apt-get install`), checks them again, and writes nothing in the user's home.
  An installed `deps` uses the home it's installed in (`<home>/bin/deps` beside `<home>/VERSION`), so
  root sees the same projects whether it comes by `sudo` or a root login:
  `/home/<user>/coworker/bin/deps install --sudo`. (A copy run from a checkout falls back to
  `SUDO_USER`'s `~/coworker` under `sudo`.)
- **`--dry-run`** (`-n`) prints the commands that half would run, one per line on stdout, and runs
  nothing; what's left for the other half (and the tools' installers) goes to stderr as `#` lines.
  Each half stops at the first command that fails.
- **`hosts`** lists every network host the projects need, whether it answers, and why it's needed:
  what to open on a firewall. `BLOCKED` is no answer (or not as far as the probe goes);
  `CERTIFICATE` is an answer with a certificate the system doesn't accept for that name, which a
  firewall rule doesn't fix.

- **`register`** is for the first line of a project's scripts: it remembers the checkout and, if the
  host lacks any of the project's needs, says so in one line on stderr. It never fails the script
  (exit 2 only for a broken `deps.json`): a script that uses a shared VM gets its real check from
  `vms run`, and a project's other needs are for whoever runs `deps check`.

      "$HERE/coworker/bin/deps" register "$HERE"

- **`status`** is what `coworker status` runs after the handshake ([A new machine](#a-new-machine)).

A `DIR` is a project's checkout. Coworker's own `deps.json` (installed with the commands) always
counts too. Each `DIR` is remembered in `$COWORKER_HOME/projects/<project>` (a file holding the
checkout's path), so with no `DIR` every project the machine has seen counts: setting up a machine
is `coworker/bin/coworker status` in each project, and what it lists ([A new machine](#a-new-machine)). A remembered
checkout that's gone is skipped and said; delete its file when the project is.

### `.coworker/deps.json`

```json
{
  "host": [
    { "package": "libglvnd-glx", "platform": "rocky-10*", "min": "1.7.0", "why": "Qt's libGL, for the tests" },
    { "package": "libgl1", "platform": "ubuntu*", "why": "Qt's libGL, for the tests" }
  ],
  "pips": [
    { "pip": "pillow", "min": "13.0.0", "why": "screenshots: its PNGs measured the best size and quality" }
  ],
  "network": [
    { "host": "github.com", "why": "the project's releases" },
    { "host": "deb.debian.org", "port": 80, "why": "apt in the containers, over plain HTTP" },
    { "host": "internal.example", "port": 22, "probe": "tcp", "why": "an SSH service" }
  ]
}
```

| Key | What it is |
|---|---|
| `project` | optional: if present, it must be the checkout directory's name (a project's name is its directory's) |
| `host` | host packages: `package` is the distribution's name for it (`dnf`/`apt`) |
| `pips` | pips in the system Python (`python3`): `pip` is the distribution name (`pillow`, not `PIL`) |
| `tools` | what comes from its own installer, not the package manager (an SDK, Nix): `tool`, found by `command` (on `PATH`) or `path` (`~` allowed), and `how` to install it, which `deps install` prints and never runs (`status` runs it only unattended) |
| `network` | hosts it reaches: `host`, `port` (443), `probe` (how it's tried: `tls`, or `http` on port 80; `tcp` for anything else) |
| `platform` | which machines an entry is for: a glob over `ID-VERSION_ID` from `/etc/os-release` (`rocky-10.2`, `ubuntu-24.04`); every machine if left out |
| `min`, `max` | the versions it accepts, inclusive; `pin`, exactly one (not with `min` or `max`) |
| `why` | required: what needs it, so nobody has to rediscover the reason |

Rules:

- **First match.** In a file, the first entry whose `platform` matches the machine wins for its
  name; later entries with that name are not read. A name with no matching entry isn't needed there.
  So a list can go from the most specific platform to `*`.
- **Projects combine.** The same name in two projects needs both: the highest `min`, the lowest `max`.
  Two different pins, or a `min` above a `max`, is a clash: `deps` reports which projects and stops
  (exit 2). The agent working at the time sorts it out with the machine's owner.
- **Versions** compare as the package manager does (rpm's or dpkg's rules), without the packaging
  revision (`2.15.0-7.el10` meets a pin of `2.15.0`); pips by their release numbers.
- **A host answers** when it gets as far as its real client would: `tls`, a TLS handshake naming
  it finishes; `http`, a request naming it gets a status line back; `tcp`, the connection opens. A
  firewall that filters by name lets the connection open and then never answers, so a connection
  alone proves nothing for HTTPS or HTTP.
- **`sudo` is the owner's.** An agent runs `deps install` and never the `--sudo` half; when host
  packages are missing it asks the owner to run `sudo ~/coworker/bin/deps install --sudo` (or, as root, the full path).

### What a project needs of a VM

A project's `deps.json` says, under `"vms"`, what it needs of each shared VM it uses:

```json
"vms": {
  "win10": {
    "os": { "family": "windows", "name": "Windows 10 Pro", "version": "22H2", "min": "10.0.19045",
            "why": "the Windows the project supports" },
    "pips": [ { "pip": "pillow", "min": "13.0.0", "why": "shot.sh: its PNGs measured the best size and quality" } ]
  }
}
```

| Key | What it is |
|---|---|
| `os` | what the guest must be: `family` (`windows` or `linux`: how it's asked), `name` (contained in the guest's product name), `version` (the version people call it: `22H2`, `24.04`), and `min`, `max` or `pin` of its build (`10.0.19045.6456` on Windows, `VERSION_ID` on Linux); `updated_within_days`, a whole number: `vms update` must have left it with nothing to install within that many days (protocol 4.1); `why` |
| `host`, `pips`, `network` | what the host needs to use the VM (as at the top level of `deps.json`) |

`vms run` writes the project's entry into its claim (`<vm>.<project>`, beside the VM's folder), so
the merge sees every project that uses the VM without knowing where their checkouts are. Merging:
the same `family` and `version` (else a clash), names one inside the other (`Windows 10` and
`Windows 10 Pro`: the longer counts), the highest `min` and the lowest `max` of
the build, one `pin`, the smallest `updated_within_days`; the host needs as at the top level.

## VM recipes

A shared VM that coworker can build has a **recipe** in this repository, `vms/<vm>/`, installed as
`$COWORKER_HOME/recipes/<vm>/` (protocol 4.1). A recipe is everything the VM is made from, pinned:
`recipe.env` (the image by its digest, the Windows version, size, account and ports, the
OpenSSH zip by its SHA-256, and the files its [baseline](#a-vms-baseline) holds), `oem/` (what runs at the end of setup), `settings.ps1` (the Windows
settings the guest is to have, below), `update.ps1`, and the helpers
copied into the VM's folder (`ssh.sh`, `scp.sh`, `shot.sh`, `keys.sh`). A change to a recipe is a
change to every project's test machine: the machine's owner's call, through a PR here.

    vms create VM [--yes]
    vms update VM
    vms baseline VM [--yes] -- COMMAND [ARG...]     (A VM's baseline, above)

- **`create`** builds the VM from its recipe, replacing the one in `vms/<vm>/`, under the VM's
  lock. Without `--yes` it says what it would replace and for which projects, and exits 3: it's a
  human's call (`COWORKER_UNATTENDED=1` counts as yes). It keeps the folder's `password.txt` and
  `vm_key` (or makes them), checks the OpenSSH zip, writes `vm.env`, keeps the old disk as
  `storage-<date>-old` (delete it once the new VM works), starts the container and waits for SSH
  (`COWORKER_VM_INSTALL_WAIT`, 2 h). It then writes `known_hosts` from the host keys the guest says
  it has, as they answer on the port, runs `update`, notes the build in `history`, stops the VM and
  saves its [baseline](#a-vms-baseline) (the old one goes with the old disk, into
  `storage-<date>-old`). A new VM has only what the recipe installs: the tools the projects' runs
  use are installed next, and saved, with `vms baseline VM --yes -- COMMAND`.
  The VM's own files that aren't in the recipe (a project's helper scripts, its `README.md`) stay.
- **`update`** brings the guest up to date, under the VM's lock: it restores the VM's baseline,
  starts it, and when the update is done stops it and saves the result as the next baseline (such
  a VM found running is refused, exit 1: stop it first). A VM with no baseline yet is updated as
  it is found, started and stopped only if it was down, and nothing is saved: the first baseline
  is `vms baseline VM --yes -- COMMAND`'s, a human's. If that baseline can't be saved, `<vm>/updated`
  is put back to what it said, since runs go on from the baseline before the update. It first makes the recipe's settings (`settings.ps1`, as SYSTEM through a
  scheduled task; [below](#what-win10-is-set-to)) and restarts the guest when one of them is read
  only as Windows starts, so an existing VM is brought to what a new one has. When the recipe pins a last cumulative update (`LCU_URL`, `LCU_SHA256`,
  `LCU_BUILD`) and the guest is older, it fetches it (kept in `<vm>/updates/`), installs it with
  `wusa` as SYSTEM and restarts: Windows 10 is past its end of support, and Windows Update offers its
  cumulative updates only to machines with Extended Security Updates. Then it runs `update.ps1` as SYSTEM through a scheduled
  task (the update API refuses an SSH session), restarts the guest when an update asks, and goes
  round again (at most 8 rounds; each may take up to 3 h, `COWORKER_VM_UPDATE_WAIT`). When a round
  finds nothing to install, and the build is at least `LCU_BUILD`, it writes `<vm>/updated` (the
  day and the build), which a project's
  `updated_within_days` need reads. Exit 1 when updates keep failing (`C:\coworker\update.log` in
  the guest says which).

Both reach Microsoft (`deps hosts` lists the hosts): `create` for the ISO, unless
`downloads/<ISO>` holds it, and `update` for Windows Update.

### What `win10` is set to

`settings.ps1` sets each of these only when it differs, and says which it changed
(`C:\coworker\settings.result`). Setup runs it (`oem/install.bat`), and `create` and `update` run it
again, restarting the guest for what Windows reads only as it starts.

- **UAC is on**, as Windows ships (`EnableLUA` 1; the `dockurr/windows` answer file turns it off),
  and an administrator is elevated without a prompt (`ConsentPromptBehaviorAdmin` 0), so nothing
  unattended waits on one. The VM's account is an administrator. Its SSH sessions are elevated
  (OpenSSH for Windows gives an administrator its full token: High integrity level, Administrators
  enabled). A process started for it with a limited token (`schtasks ... /it /rl LIMITED`, or
  anything started from its desktop) gets the token a user has: Administrators as a deny-only
  group, Medium integrity level. A project that needs a process elevated in the desktop session
  asks for it (`/rl HIGHEST`, or `Start-Process -Verb RunAs`, which doesn't prompt).
- **The clock is right from the boot** (`RealTimeIsUniversal` 1). QEMU gives the guest a hardware
  clock in the container's time, UTC (`dockurr/windows` runs it with `-rtc base=localtime`, and
  `create` gives the container `TZ=UTC`), and Windows reads a hardware clock as local time in its own
  zone unless told it's UTC. The guest's zone is Pacific time (the answer file names none), so it
  started 8 hours fast (7 in summer) and its time service put it right in the middle of a run. The
  zone itself is left as it is.
- **sshd keeps no penalty against the host** (`PerSourcePenaltyExemptList` in the guest's
  `sshd_config`, before its first `Match` block). The host's connections all reach the guest from
  one address, the container's gateway on docker's network (docker forwards the port from there,
  and `dockurr/windows` passes it on to the guest unchanged); `create` and `update` ask an SSH
  session which address that is (`SSH_CONNECTION`) and hand it to `settings.ps1`, which checks the
  file with `sshd -t` before restarting sshd, and puts the old one back if sshd refuses it. Without
  it, sshd's penalty against an address whose connections close without signing in (OpenSSH 9.8 and
  later) counted anything on the host that only connects to the port against every project's real
  connections, and refused them. Coworker's own probes of the port (`vms run`'s wait for SSH,
  `create`'s and `update`'s) sign in with the VM's key, so they earn none.

## Container images

A project declares the container images it uses in its `deps.json` (protocol 4.2); declaring is
claiming, so nothing else records who needs an image:

```json
"container_images": [
  { "image": "ubuntu:22.04@sha256:b8b6ee6a…", "why": "builds the AppImage (glibc 2.35)" },
  { "image": "myproject-tier1", "built": "scripts/test-tier1.sh", "from": ["ubuntu:24.04@sha256:00817…"],
    "why": "tier 1: the release's Python on Ubuntu 24.04" }
]
```

| Key | What it is |
|---|---|
| `image` | an image a project pulls, by its tag and, best, its digest (a bare name is refused: it means whatever `:latest` is); or, with `built`, the repository of one a project builds, without a tag (its tag changes as its recipe does) |
| `built` | the script that builds it |
| `from` | the images it's built from, each by tag or digest: claimed too |
| `platform`, `why` | as for the other lists |

`"containers"` is kept for long-lived named containers, should a project have one; the containers
a project runs and removes (`docker run --rm`) aren't declared. A VM's own image is its recipe's
(`IMAGE` in `recipe.env`), claimed by the VM.

- **`deps check`** lists each declared image and whether it's here. One that isn't is no problem:
  docker pulls a pulled image when a script first runs it, and a built one's script builds it
  (a built image named as another's base is that one, never pulled). Only no docker is a problem.
  `deps install` pulls the missing ones ahead, say before going offline. `coworker status` doesn't:
  CI runs it in every job, and pulling every declared image there would cost gigabytes each time.

      containers list
      containers remove [--yes]

- **`list`** reads the declarations of every project the machine has seen, coworker's own and the
  VM recipes', and shows each image here with its size and who claims it, or why no one does:
  *superseded* (an older build of a built image: the newest counts), *near miss* (the repository of
  a declared image, at another tag or digest: a pin that moved on), *undeclared*, or *dangling* (no
  tag). Then the declared images that aren't here, the build cache and volumes, and what
  `remove` would free.
- **`remove`** deletes the images no project claims (superseded, near misses, undeclared,
  dangling), never a claimed one, never the build cache or volumes. It's a human's call: without
  `--yes` it lists them and exits 3 (`COWORKER_UNATTENDED=1` counts as yes). An image a container
  still uses is kept and said.

## Tests

    python3 -m unittest discover -s tests

Standard library only; they need `sh`, `flock` (util-linux), for `fetch`, `curl`, and for the
network checks, `openssl` (a throwaway certificate). Each test
uses a throwaway `COWORKER_HOME`, so they never touch the machine's. `tests/test_protocol.py` runs the
launcher from a project holding a copy of this checkout as its `coworker/`.

## Repository settings

`repo-admin.sh check` reads this repository's GitHub settings back (exit 1 when one differs); `repo-admin.sh
apply`, run by an admin with `gh` logged in, sets them: a ruleset on `main` (a pull request to
merge, squash only, no force push or deletion, the `test` check), squash merging only with the branch deleted once merged, the Actions token
read-only, actions pinned by SHA, fork pull requests' runs approved first, and private vulnerability
reporting. Each MojoKata repository has the same script; only its settings block differs.
