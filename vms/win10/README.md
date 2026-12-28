# The recipe of `win10`, the shared Windows 10 VM

What `vms create win10` builds the VM from, and `vms update win10` keeps it at (the coworker README,
"VM recipes"). It's installed as `$COWORKER_HOME/recipes/win10/`. The VM itself, with its own
`README.md` (when it was built, its account, how to reach it), is `$COWORKER_HOME/vms/win10/`.

| File | What it is |
|---|---|
| `recipe.env` | the image by its digest, the Windows version, size, account and ports, the OpenSSH zip and the last cumulative update by their SHA-256, and the files the baseline holds |
| `oem/` | what runs in the guest at the end of setup (`install.bat`: OpenSSH, the key, `settings.ps1`) |
| `settings.ps1` | the Windows settings the guest is to have (the coworker README, "What `win10` is set to") |
| `update.ps1`, `install-msu.ps1` | Windows Update, and the cumulative update the recipe pins, as SYSTEM |
| `ssh.sh`, `scp.sh`, `shot.sh`, `keys.sh` | helpers copied into the VM's folder |

## The baseline

The VM runs in the container `coworker-win10` (`dockurr/windows`), which keeps everything in the
VM's `storage/` folder. Two files there are the machine as a run changes it, and they are the
baseline (`BASELINE` in `recipe.env`):

| File | What it is |
|---|---|
| `data.img` | the disk: a sparse raw file of the recipe's `DISK` size (64 GB, about 20 GB of it used) |
| `windows.vars` | the UEFI variables (the boot entries Windows writes) |

The other files in `storage/` are dockurr's own notes of what it installed (`windows.base`,
`windows.boot`, `windows.mac`, `windows.rom`, `windows.ver`) and `vmctl.py`; they stay as they are,
so the container sees an installed Windows and never starts setup again.

`vms create win10` and `vms update win10` save the baseline when they finish, `vms baseline win10
--yes -- COMMAND` saves it on a human's say-so at the end of `COMMAND`'s work in the guest, and `vms run win10 ...` copies it back before it starts the
stopped VM (the coworker README, "A VM's baseline"). Each copy is a reflink (`cp --reflink=always`),
so the filesystem under `$COWORKER_HOME/vms` needs reflinks (`xfs_info` shows `reflink=1`).
The copies are of a stopped VM, so `coworker-win10` is started only through `vms` (never `docker
start`), and has no restart policy: `vms create` gives it none.

**What the baseline holds for everyone** is Windows as the recipe sets and updates it, and the
third-party tools the projects' runs use (Git for Windows, the pinned Python, and the like). The
recipe doesn't install those: after a `create` they are installed and saved in one step, `vms
baseline win10 --yes -- COMMAND`, where `COMMAND` installs them over the VM's SSH (the coworker
README has an example). The VM's own `README.md` lists them, with their versions.
An `update` keeps them: it starts from the baseline and saves the next one.

**What a run leaves** in the guest (its installed build, its files in `C:\Users\Public\<project>-…`,
its registry keys, a changed setting) is gone when `vms` next starts the VM. A project copies its
evidence to the host before its run ends.
