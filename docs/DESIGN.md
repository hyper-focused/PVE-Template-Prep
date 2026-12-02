# Design notes

Why pve-template-prep works the way it does. This is for people changing the code: each note is a decision that a future change has to argue with. What the program does, prompt by prompt, is in [MANPAGE.md](MANPAGE.md). What changed and when is in [CHANGELOG.md](CHANGELOG.md).

## Layout

```
pve-template-prep.py      entry point: arguments, preflight, running the job
pve_prep/
  job.py                  Job: everything one run will do. No I/O.
  prompts.py              the interview; fills a Job
  ui.py                   terminal widgets for the interview
  catalog.py              image catalog; reads distros/*.json. No network.
  distros/<distro>.json   one file per distribution; a release is a row
  download.py             download, verify, convert, publish. Stdlib only.
  safedir.py              root-only directories no other user can redirect
  customize.py            guest prep through virt-customize
  vm.py                   qm command builders and config parsers. No live qm calls.
  build.py                one function per build action
  update.py               version comparison and the install command
  enroll.py               one JSON enrollment file per VMID. No qm.
  cronscript.py           the cron wrapper; execs this program and nothing else
  termbg.py               light or dark terminal background
  palette.json            colors, as data
vendor/                   prompt_toolkit, questionary, wcwidth
```

The interview produces a `Job`; the build consumes it. Nothing the interview decides is recomputed later, and nothing in the build asks a question. `vm.py` builds and parses `qm` text but never runs it, so the parsing can be tested without a Proxmox host.

Adding a distribution or release is a data change in `distros/*.json`. Guest prep has one path per package family (`deb` and `el`), not one per distribution.

## Dependencies are vendored

`vendor/` holds questionary, prompt_toolkit, and wcwidth, pinned in `vendor/VERSIONS`. The install needs no pip and no `python3-venv`, and the target is a hypervisor that should not grow a toolchain. The wcwidth C extension is deliberately left out, and `install.sh` fails if it is present, so the tree is pure Python and identical on every node.

## File storage only

Every disk the tool writes is a file. `vm.is_file_storage` is the single rule: `dir`, `nfs`, `cifs`, `btrfs`, `cephfs`, `glusterfs`. Anything else, including an unreadable or empty type, is not file storage.

The rule is applied four times, because each is a different failure: the new-template storage menu leaves block storage out; the update VMID check refuses a boot disk on it; a recommended storage on it is dropped; and the build checks again before the download on a live run, in case the job was built some other way.

Before 1.3.0 a block storage was imported as raw. That path was removed rather than kept as an option: one rule (files only) is easier to hold than a rule with a block-storage branch. A standalone image imported in Proxmox is the supported way onto block storage.

## Extensions are the format

`.img` is only a name; Ubuntu's cloud `.img` is qcow2 inside. Proxmox reads the format from the extension: `images` accepts `raw`, `qcow2`, `vmdk`, and `subvol`, and `import/` accepts `ova`, `ovf`, `qcow2`, `raw`, and `vmdk`. A `.img` in `import/` is not listed and its volume ID does not parse. `published_name` therefore always writes `.qcow2` or `.raw`, so the extension never disagrees with the contents. Downloads are unaffected: `qemu-img convert` probes the source regardless of its name.

## A sparse publish

The cache is under `/var/tmp`; an import directory is often NFS or another mount. `os.replace` then fails with `EXDEV` and the file is copied. The copy seeks over every all-zero 1 MiB chunk and truncates to the full length at the end, so a 20 GB raw image holding 2 GB of data stays about 2 GB on ext4, XFS, and NFS. It writes to `.<name>.<pid>.partial`, syncs, then renames, so a reader never sees a half-written image.

## The first question is the job

The first question is what to build, because the VMID, storage, and format questions all depend on it.

`Job.mode` stays `template` or `image`. A standalone image is image mode with an empty VMID list, so the file is published. An update is image mode with a required template VMID, so the boot disk is replaced. There is no third mode and no `mode="existing"`. The interview does not fill `template_vmids` for an update; they are separate fields. On the update path, enrollment JSON is required: a unique distro/release match supplies the VMID without a free-form prompt; several matches must be chosen from that list; none aborts. Matching published and enrollment digests ask before a rebuild (default no). Create with an existing template VMID is a deliberate overwrite and does not consult that checksum gate.

An earlier version prepped a disk in place, applying the family you picked to a disk the tool never downloaded. That was removed. Templates this tool built already carry guest prep, and the family now comes only from the catalog row; the tool does not read `/etc/os-release` off a disk it did not build.

## Guest prep is one pass on the downloaded file

It always runs, on the file, before import or publish. Packages install first. The last shared command clears history, logs, `/tmp`, leases, the random seed, and persistent NIC rules, after `cloud-init clean`, the machine-id reset, and removal of `ssh_host_*`. The SSH drop-in is appended after that cleanup so the cleanup cannot remove it.

`virt-sysprep` is not used. A second generalize pass runs another boot and can delete users, CA certificates, and sshd configuration, undoing the drop-in and the other files the first pass just wrote. The cleanup list is explicit and does not touch `sshd_config.d`, `cloud.cfg.d`, or account databases.

`LIBGUESTFS_BACKEND=direct` is the default so libguestfs launches qemu itself instead of asking libvirt for permission.

## Storage and format follow the disk that stays

An update reads both from `qm config` and does not ask. A wrong storage, or qcow2 imported onto a raw disk, breaks the VM configuration, and a question invites exactly that mistake. `format=` wins; otherwise the filename suffix decides. A volume name with no dot is a block volume, so that VMID is refused before the format matters. Any other `format=` value, including `vmdk`, comes back empty and the VMID is asked again, as does unreadable storage or a missing OS disk. The tool does not guess qcow2.

A template replaced from the create path still asks for storage, because that path is where a template is moved: the new disk is imported onto the storage picked here, so the storage is a real choice. The current disk's storage is moved to the first row and Enter keeps it. The menu widget ignores a default argument, so the recommendation is row order, not a prefilled value. Unreadable storage on that path is a note, not a re-ask.

A standalone image takes its storage from `storage.cfg` entries whose content includes `import` and that have a `path`. When `pvesm status` returns storages, an ID absent from it is dropped; an empty status keeps every import storage from the file. No import storage ends the interview rather than falling back to a typed directory, which would invite pointing a template at an arbitrary path.

## Fields stay empty; the default is in the brackets

A prefilled VMID had to be backspaced before it could be replaced. Fields are empty, the default shows in brackets, and Enter accepts it. This applies to the create-path VMID and to every yes/no.

For free IDs, "in use" means a VM or container on any node, read from `/etc/pve/.vmlist`. The file lists the whole cluster in one instant read. Probing with `qm status` cost about a second per ID, and each suggestion probed 32 candidates, which is where a 15-second wait before every field came from. The probe survives only as a fallback when the file cannot be read. It asks `qm status` and then `pct status`, because `qm` has never heard of a container and would call its ID free; an ID is free only when both say the config does not exist.

Yes/no questions are text fields on a terminal and on a pipe. A confirm widget would accept Enter without showing the bracket. Menus stay menus, and `YES` and `DELETE` stay typed words.

## The summary is a table

The summary was once a line per release (`debian 12 -> insert VMID 910 storage local qcow2 disk=overwrite ...`), then a line per replaced VMID, then the list again on the delete screen. It is now one table whose columns follow the job, so a standalone image has no VMID column to leave blank. `Existing` is the only column that can delete something, so it is the only one that turns red. The VMID list is not repeated on the last screen, which states the consequence in a sentence and asks for the word.

## Backups live outside the cache

Backups used to sit in the download cache. `/var/tmp` is not promised to survive a reboot, and cache cleanup is a routine yes/no, so a backup there could vanish with the downloads. Backups go to `/var/backups/pve-template-prep` (`0700`, root), which cleanup never opens. The copy runs before the new image is downloaded and counts only if `qemu-img convert` exits 0 and the file is non-empty, so a failed copy cannot be mistaken for protection.

## The whole cache path is checked

The cache lives under `/var/tmp`, which every user can write. Checking only the cache directory for a symlink left its parent open: a local user who created `/var/tmp/pve-template-prep` first owned it, so they could swap `cache` for a symlink after root had checked it, during the download, and replace the verified image before it was imported. `pve_prep/safedir.py` now walks every directory from `/` to the cache, both as written and as resolved, and requires each to belong to root and to be writable by nobody else unless sticky. Once that holds, no other user can rename anything on the path, so the check stays true for the rest of the run. A parent someone else owns is refused with its uid rather than repaired: deleting another user's files as root is the operator's call. The backup directory uses the same check.

## Imports are found by difference

`qm importdisk` puts the new volume in the next free `unusedN` slot. Taking the first `unusedN` line attached whatever was already unused and deleted the old boot disk, leaving the new image unused. The import is now the one unused volume that was not in the config read before the import. None, or more than one, is a failed import. Only the live config counts; `[snapshot]` sections are skipped by every parser that reads keys.

## A disk swap leaves a marker until it is done

Swapping a template's boot disk clears the template flag for the edit. If putting it back fails, the guest is a normal VM. The `qm set` that clears the flag also adds the tag `pve-prep-swap-<vmid>`, in one config write, so a half-swapped guest always says what happened. The tag does not make the guest count as a template. Anyone who can edit tags can set it, and treating it as a template let the create path `qm destroy` a guest that was not one, or let an update replace a normal VM's boot disk. A guest with its own tag and no template flag is refused on both paths with a message to run `qm template <vmid>` and then update again. That costs one command in a rare case; the tool keeps its rule of never touching a normal VM. The guest's own tags are written back once it is a template again, which also clears a tag an earlier run left. A failed attach also deletes the volume it just imported, if that volume is still unused, so retries do not pile up orphans. Deleting the previous volume happens after the new disk is the boot disk. If that delete fails, the swap is already done: `qm template` still runs, the marker comes off, and the result says the template was updated and old disk cleanup failed. The previous volume stays unused. The run still counts as an updated template, because the guest is on the new image.

## The enrollment record is a file, not a tag

An unattended refresh has to know which guests this tool created and converted, which digest was applied, and which SSH answers were used. Interactive Update also needs that file to map a distro/release to a VMID. A Proxmox tag cannot be that record. Anyone who can edit tags can set one. That is why `pve-prep-swap-<vmid>` does not make a guest count as a template: a tag is guest configuration, and treating it as authority let the tool destroy or rewrite a guest it did not create. The proof is a root-only JSON file, `/var/lib/pve-template-prep/<vmid>.json`, written after this run finished the template (or kept an earlier enrollment through a returning create/update). `schedule` is `weekly`, `monthly`, or `none`. none still identifies the guest for interactive Update; weekly and monthly are selected by the single weekly cron (monthly only on days 1–7). A standalone image and a create left as a normal VM get no file. A template with no file is never selected on Update, so a guest this tool did not create cannot be enrolled by tagging it. The file holds `vmid`, `distro`, `release`, `digest`, `checksum_alg`, `disk_digest`, `storage`, `password_auth`, `permit_root`, and `schedule`. `digest` is the upstream published checksum. `disk_digest` is a SHA-256 of the boot-disk file this tool left on `storage`. `distro` and `release` drive the catalog fetch; they are not checked against the guest's name, tags, or disk contents. Reading storage from the live guest alone is not enough: an admin can move the disk, convert it to block storage, or replace it with another image, and a cron job that trusted only the VMID would follow that change. Interactive Update and the unattended path therefore both refuse when the live storage or the live disk fingerprint no longer matches the record (`pin_mismatch_reason`). Interactive Update checks at VMID accept and again immediately before the swap. Newer means the upstream checksum differs from the stored digest. The upstream digest and the disk fingerprint are rewritten only after the disk swap succeeds, so a failed run leaves the old values in place and tries again next time.

## The operator's answer wins over a record

A record on disk is an earlier decision. The person at the terminal is the current one. On create or update, after VMIDs are known and before any download, selected Templates that already have a record are asked keep, change schedule, or unenroll. That choice is stored for the run and applied only to builds that succeed. Templates finished in the same run that had no prior record get the weekly / monthly / none question after the builds; every finished template gets a JSON file. Each enrollment keeps its own schedule preference: picking weekly for a new set does not rewrite earlier monthly enrollments. One `/etc/cron.weekly` wrapper serves both: weekly every run, monthly on days 1–7. Unenrolling (or choosing none) sets `schedule` to `none` and keeps the JSON so Update can still find the Template; cron removal after that choice is invisible and only happens when nothing remains on weekly or monthly. Standalone image jobs ask neither question. End of input at a prompt installs nothing new.

## Records follow the cluster, and only a definite answer removes one

A record whose VMID is gone, or is now a normal VM, a container, or a linked clone, can never be updated again, and retrying it every week only produces failure mail. Every live run removes those records first. The check reads `/etc/pve/.vmlist` and the guest's config on its node, not `qm`, because `qm status` only sees the local node and a template on another node would look missing. If either file cannot be read, the record stays: an outage must not silently turn off updates. A guest whose disk swap did not finish keeps its record, because it is still a template once `qm template` runs.

The checksum policy treats a local digest mismatch like other transient download faults. The download is retried a few times; if the bytes still do not match the published digest, the record is kept and the mail says the existing disk was left alone so the next schedule can retry. A failed lookup, an unreadable checksum/catalog file, an HTTP error, or a 404 from a mirror that has not synced also keeps the record. Neither case touches the existing disk: the checksum is verified before the image is converted, and the swap does not start without a verified image.

## A template is never destroyed

The create path used to replace a template by `qm destroy` and then `qm create`. Any failure after the destroy, including a working image that had disappeared from the cache, left the operator with no template at all. A replace is now the update path's disk swap on the existing template, followed by one `qm set` for the name, memory, cores, and bridge the operator asked for. The old disk is deleted only after the new one is attached, so every earlier failure leaves the template as it was. The settings step comes last because it cannot lose data: if it fails, the template is already on the new image and the result says which settings were not applied. Building a whole second VM and swapping VMIDs was considered and set aside: it imports the image twice, and moving a VMID is not atomic either.

`qm create --scsi0 <storage>:0,import-from=<path>` would fold the create and the import into one call on PVE 7.2 and later. The create path keeps `qm importdisk` and the import-by-difference rule, because the swap path needs them anyway and one import route is easier to reason about than two.

## Positive file checks before any guest changes

`qm importdisk` refuses anything that is not a regular file. Learning that after the guest was changed is too late. `qemu-img convert` must leave a regular, non-empty file, or the release fails even when it exits 0. The working image is checked again, by `lstat`, right before `qm create` or the disk swap: a missing, empty, symlinked, or non-regular file stops the release while every template is still whole. A symlink left at the working path is unlinked before conversion, so the converter never writes through it.

## One run at a time

Two runs share `/var/tmp/pve-template-prep/cache`. The end of one run, interactive with a delete answer or any unattended run, cleared the cache while the other was about to import from it, which is how a working image went missing between conversion and `qm importdisk`. A live run, interactive or unattended, takes an exclusive `flock` on `/run/pve-template-prep.lock` before it asks anything or reads any record. A second run stops at once and changes nothing. An unattended run that finds the lock exits 0, because a busy host is not a failure and the next schedule runs again. `flock` is released by the kernel when the process exits, so a crash cannot leave a stale lock, and the file is opened with `O_NOFOLLOW` so a symlink at that path is refused. A dry run changes nothing, so it does not take the lock.

## A release is listed from its release day

A catalog row may carry `available`, a `YYYY-MM-DD` date. Before that day on the host's clock, the release is not in the menu and is refused by name. That lets a release ship in the catalog ahead of its publish day without offering a download that does not exist yet. A slipped release fails at download with an HTTP error, before any guest is touched, and the record-keeping rules above treat that as transient.

## The cron script is a wrapper

Cron must not grow a second copy of the download, the guest prep, or the `qm` commands. Only `/etc/cron.weekly/pve-template-prep` (mode `0755`) is installed. Its whole body is:

```sh
#!/bin/sh
exec /usr/local/sbin/pve-template-prep --unattended weekly
```

The script does not download and it does not call `qm`. `--unattended weekly` runs this program, refreshes weekly enrollments every time, and on calendar days 1–7 also refreshes monthly enrollments, so one wrapper covers both preferences. `--unattended monthly` remains as a manual monthly-only force. If the weekly path already exists with different text, it is left unchanged. The tool does not overwrite a script it did not write. A leftover monthly wrapper this tool wrote is removed. When the last weekly or monthly enrollment is gone, the weekly wrapper is removed too. A dry run prints the script and the record and writes neither.

## Same-storage updates replace the file in place

When the replacement stays on the storage that already holds the boot disk, the tool does not call `qm importdisk`. It writes the new image beside the live file (`*.pve-prep-new.<pid>`), optionally backs up the live file, renames the live file aside, renames the staged file onto the live name, then deletes the aside copy. The config volid and template flag never change, so there is no swap marker and no `qm template` round-trip. Before the swap, the parent directory must be trusted (root or this process, not group/world-writable unless sticky), and `chattr -i` clears an immutable bit Proxmox may have set on a template base image. After the rename, ownership is restored and `base-*` files are set to mode `0444` with `chattr +i` when the filesystem allows it—the same posture `qm template` leaves. Other disks keep their prior mode. A failed stage leaves the live file alone. A failed install rename puts the aside copy back when it can. The run lock already serializes the mutation.

A replacement onto a different storage still imports a new volume, attaches it, then deletes the old unused disk and runs `qm template`, with the swap marker while the template flag is cleared. Detach-then-attach is not used: that would leave the guest with no boot disk if the attach failed. Block storage is still refused. Linked clones are still refused. Memory, cores, bridge, name, and firewall are not rewritten.

The run assumes the boot disk was not customized after creation. It does not look for those edits. A newer published checksum replaces the disk, and the backup is what remains of the previous one.

Cron is not a terminal, so a pipe would otherwise mail the guest-prep log and the build narration. An unattended run hides both. The mail is one sentence. A matching checksum says the VMID is current. A finished swap says the update was successful and names `/var/backups/pve-template-prep/`. A failure says it failed and what was left in place: the existing disk was not changed, the guest is running or missing or not a template, the boot disk is on block storage, guest preparation failed, or the new disk is attached and `qm template` still has to be run. A marker left by a swap that did not finish says to run `qm template` and that this run left the disk as it found it. Deleting the old volume is still cleanup, so that sentence stays a success and says the previous disk was left unused. The virt-customize log and the raw error go to `/var/log/pve-template-prep/<vmid>.log`, mode `0600`, replaced on the next write for that VMID. Unattended refreshes also write that file for a successful disk change; cron mail still names the path only on failure or leftover-disk cleanup. Interactive runs follow `/etc/pve-template-prep/logging` (`auto` / `on` / `off` from `install.sh --logs=…`) with optional `--logs=on|off` for one session. The sentence names that path. If the file cannot be written, the sentence says so and keeps the reason.

## Linked clones

A linked clone depends on the template's base volume, so replacing that volume under it corrupts the clone. The check reads every guest configuration under `/etc/pve/nodes`, not just the local node, plus the storage volume list, because clones on shared storage may live anywhere in the cluster. If either source cannot be read the guest is left alone: refusing a safe replacement costs a retry; allowing an unsafe one costs data.

## Colors follow the background

One dark palette was unreadable on a light terminal, so the tool asks the terminal. It sends OSC 11 (background color) and then DA1 (`CSI c`). Every terminal answers DA1, so a DA1 reply with no OSC 11 reply before it means "unsupported" and the probe returns without waiting. Only a terminal that answers nothing at all waits out the one-second cap, which is sized for an SSH round trip across an ocean. The terminal is restored with `TCSAFLUSH` so a late reply is discarded instead of landing in the first prompt. The fallbacks are `COLORFGBG`, then dark.

`termbg.py` does this with the standard library. `term-background` on PyPI was considered and rejected: it does not send OSC 11, its `COLORFGBG` check reports `0;15` as dark, and it is GPL-3.0-or-later while `vendor/` is MIT and BSD.

The palette is data. Each role has one 256-color index and one ANSI fallback per theme. A 24-bit terminal gets that index's exact xterm RGB so it matches the 256-color look; a 16-color terminal gets ANSI names, not the nearest hex. prompt_toolkit's own style reverses a selected row; the menus turn that off in favor of a marker.

## Progress output

`virt-customize` prints `[  15.6]` as elapsed seconds, not percent, so showing its log as a progress bar would lie. On a terminal the tool shows one estimated line instead and hides the log, which `-v` restores. A pipe gets the log, since there is no line to rewrite. On failure the captured log is printed before the error so the cause is not lost with the progress line. An unattended run captures that log and does not print it. The file named in the cron sentence is where it goes.

## Updates compare the version string, not the commit

The update check reads `__version__` from `main` and compares it with the installed copy. That keeps the check to a single small request that sends nothing, and it lets a release be a deliberate act: commits that do not bump the version are not offered. The cost is that a fix merged without a bump reaches users only when they rerun `install.sh`, which is why the installer upgrades in place and removes files a release no longer ships. A git checkout is never updated, since replacing a working tree under a developer is rude.

`install.sh` compares module names rather than a count so that running an older script over a newer install reports the file that differs instead of a bare mismatch.

## Installer ownership checks

The install runs as root and the tool later runs as root, so the code it loads must not be writable by anyone else. `install.sh` checks that the files are root-owned and not group- or world-writable, refuses a symlinked destination, and refuses system directories such as `/usr` as `DEST`. It treats `pve_prep/*.py` and `distros/*.json` as owned by the installer, because the catalog loads every JSON it finds.

## License

Apache License 2.0. Copyright 2026 Robert Tyree and hyper-focused. `LICENSE` holds the license text and `NOTICE` the attribution; redistribution carries `NOTICE` (section 4(d)). Running the program owes nothing. `vendor/` keeps its own licenses in `vendor/LICENSES`: prompt_toolkit is BSD-3-Clause; questionary and wcwidth are MIT.
