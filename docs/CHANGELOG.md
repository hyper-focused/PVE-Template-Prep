# Changelog

All notable changes to pve-template-prep. Newest first. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

An installed copy offers a new release when the version string on `main` changes. Changes merged without a version bump are listed under **Unreleased** and arrive only through a freshly downloaded `install.sh`, which upgrades in place.

## Unreleased

### Added
- **Install-time and per-run detail logging policy.** `install.sh --logs=auto` (default) keeps interactive runs quiet and still writes `/var/log/pve-template-prep/<vmid>.log` for unattended VMIDs that changed or failed. `--logs=on` logs every VMID touched on interactive runs too. `--logs=off` turns interactive file logs off. `pve-template-prep --logs=on` forces file logs for that session; `--logs=off` only suppresses when install used `--logs=on`. Unattended refreshes always log changed or failed VMIDs. The choice is stored in `/etc/pve-template-prep/logging`.

### Changed
- **Checksum mismatch after download retries and keeps enrollment.** A finished stream whose digest does not match the published checksum is re-downloaded up to two more times. If it still fails, unattended leaves the enrollment in place so the next schedule can retry (the existing disk is unchanged). Error text distinguishes local downloaded-byte mismatches from a missing or unreadable published checksum/catalog. Previously a single mismatch removed the enrollment.
- **Boot-disk finish lines name the file and the storage once.** Every distro/release reports `{label} VM disk image {filename} created and installed at {storage}.` on one line (storage id only, not a host path or full volid), then either `Backup of prior disk image saved in …` or `No backup of prior disk image was retained.` on the next. The old `created and imported` / `Template kept` / `Old disk saved` wording is gone.
- **In-place template disk swaps restore ownership and mode.** Before replacing a file-storage boot disk, the parent directory must be root-owned (or owned by this process) and not group/world-writable unless sticky. After the rename, the new file gets the previous owner; `base-*` template images are set to mode `0444` with `chattr +i` when the filesystem supports it (matching `qm template`), and non-base disks keep the prior mode.

## 1.4.1 - 2026-11-11

### Changed
- **Success green is green.** The `success` palette role was cyan (xterm 37 / ANSI 36), so the confirm-gate `YES` and typed `y`/`yes` looked teal. Dark theme success is now xterm 78 / bright green; light theme is xterm 28 / green. A yes/no field's `(y/n) [Yes]` hint is drawn as `success` from the first paint (not the cyan question color); typed `y`/`yes` matches it. `(y/n) [No]` stays note grey; VMID defaults like `[9001]` stay highlight blue.
- **Update disk images uses enrollment JSON for VMIDs.** After distro and release are chosen, a unique `/var/lib/pve-template-prep/<vmid>.json` for that pair is taken without a free-form VMID prompt (`Using enrolled VMID …`). Several matches are listed and one of those VMIDs must be typed. No matching enrollment aborts: update only refreshes templates this tool created or enrolled.
- **Interactive Update checks the enrollment storage and disk fingerprint.** Same pin an unattended refresh uses: before accepting a VMID and again before the disk swap, the live boot-disk storage and SHA-256 must still match the enrollment. A moved or replaced disk is refused; recovery is Create/replace that template and re-enroll. Create a new VM template does not use this pin.
- **Update asks before rebuilding an unchanged source image.** When the published upstream checksum still matches the enrollment digest, the session warns and asks `Rebuild this template anyway?` with default No. Create a new VM template never asks: typing an existing template VMID on that path is an intentional overwrite and skips the checksum gate.
- **Enrollment `schedule` is per template: `weekly`, `monthly`, or `none`.** Every finished template gets a JSON file. Unenrolling (or picking no automated updates) keeps `schedule` `none` so interactive Update can still identify the Template; cron cleanup for that choice is silent. Returning runs say `These Templates are enrolled…` with keep / change / unenroll. Picking weekly for a new set no longer rewrites earlier monthly enrollments. Only `/etc/cron.weekly/pve-template-prep` is installed: `--unattended weekly` refreshes weekly records every run and monthly records on calendar days 1–7. `--unattended monthly` still forces monthly-only. A leftover monthly cron wrapper this tool wrote is removed.
- **Same-storage template updates replace the boot-disk file in place.** The new image is staged beside the live volume, the live file is renamed aside, the staged file takes its name, and the aside copy is deleted. The VM config volid and template flag stay put. No `qm importdisk`, no swap marker, and no `qm template` round-trip when the enrolled storage already holds that file. A replacement onto a different storage still uses the import/attach path. Linked clones are still refused.
- `install.sh` and preflight also require **`dhcpcd-base`**. On PVE 9 / Debian trixie, `guestfs-tools` and `libguestfs-tools` still do not Depend on it (upstream fix is in `1:1.54.1-2+deb13u1`, still in proposed-updates). Without it the libguestfs appliance has no DHCP client, `virt-customize --install` hangs on DNS/apt, and the progress bar freezes at `Installing packages`. Prefer `dhcpcd-base` over `dhcpcd` so the host does not get a DHCP client service. The missing-package hint names all three packages. After installing any of those packages, `install.sh` clears `/var/tmp/.guestfs-*` so the next appliance build includes `dhcpcd` (a cache built earlier still hangs even with the package present).
- **Deb guest prep forces apt onto IPv4 before `--install`.** Ubuntu archive AAAA records often black-hole inside the libguestfs appliance while Debian mirrors still work, so the progress bar freezes at `Installing packages` on Ubuntu only. The tool writes `Acquire::ForceIPv4` plus short acquire timeouts into `/etc/apt/apt.conf.d/` before installing packages. If package install stays silent for seven minutes, virt-customize is stopped and the captured log is printed instead of requiring Ctrl-C.
- **EL guest prep forces dnf/yum onto IPv4 before `--install`.** Alma/Fedora mirrors can black-hole on AAAA inside the libguestfs appliance the same way Ubuntu apt did, freezing the bar near the end of `Installing packages`. Before `--install`, the tool writes `ip_resolve=4` drop-ins under `/etc/dnf/libdnf5.conf.d/` and `/etc/dnf/dnf.conf.d/`, and appends `ip_resolve=4` to `/etc/dnf/dnf.conf` and `/etc/yum.conf` when those files exist.

### Added
- **Fedora 45** is in the catalog (`Fedora-Cloud-Base-Generic` from `download.fedoraproject.org`).

## 1.4.0 - 2026-10-29

### Changed
- The cache question asks `Retain the working files in /var/tmp/pve-template-prep/cache? (y/n) [Yes]:`. Enter and `y` keep the files. `n` deletes them. A failed release still says the download is there, and Enter still keeps it.
- On a yes/no field, a typed `y` or `yes` is the success color. `n` stays the plain text color. A value typed into any other field, such as a VMID, uses that same color. A pipe stays plain.
- On the confirm gate, `YES` is the success color. The quotes around it stay with the question. A pipe stays plain.
- An unattended refresh mails one sentence per guest. A matching image says the VMID is current. A finished swap says `SUCCESSFUL` and names `/var/backups/pve-template-prep/`. A failure says `FAILED` and what was left in place: the existing disk was not changed, the guest is running or missing or not a template, the boot disk is on block storage, guest preparation failed, or the new disk is attached and `qm template` still has to be run. A swap that left the previous disk unused stays `SUCCESSFUL` and says so. The build narration and the `virt-customize` log are not mailed. A failure, and that leftover-disk case, replaces `/var/log/pve-template-prep/<vmid>.log` (mode `0600`) and the sentence names the file.
- `install.sh` breaks the closing notes into the download line, the install line, and a short footer. The success line is a medium light green, the two labels are cyan, and the commands are bold. A pipe, `NO_COLOR`, or `TERM=dumb` stays plain.
- `install.sh` prints the version it is installing. The string is `__version__` in that archive's `pve_prep/__init__.py`, the same one `-V` reports. An archive without an `x.y.z` version stops before it writes the install directory.
- `install.sh` ships `cronscript.py`, `enroll.py`, `offer.py`, `runlog.py`, and `unattended.py`. It copies only the modules it names, so a branch install that omitted them would place the new entry script and then fail on import. The install check imports those modules.

### Added
- **A template this tool just created can be enrolled for a weekly or monthly disk refresh.** The question comes after the builds finish and before the cache question, on a run that finished a template. The default is no (Enter installs nothing), and that answer applies to every template finished in the run. Standalone images and a create left as a normal VM are not asked and are not enrolled. The record is a root-only JSON file per VMID under `/var/lib/pve-template-prep/`, not a Proxmox tag. A template with no file is never selected. The cron file is `/etc/cron.weekly/pve-template-prep` or `/etc/cron.monthly/pve-template-prep`, mode `0755`, and its body only execs `pve-template-prep --unattended` for that schedule. It does not download or call `qm`. Different text already at that path is left unchanged; later enrollments only add record files. `--unattended` skips the self-update prompt and the interview. A matching published checksum prints that the VMID is current. A different one backs up the live boot disk, attaches a newly prepped image, then deletes the old volume and runs `qm template`. The stored digest is rewritten only after that swap succeeds.

- **Catalog `available` dates.** A catalog row can carry an `available` date (`YYYY-MM-DD`); before that day the release is not listed and is refused by name. That lets a release ship in the catalog ahead of its publish day.
- **Stale automated-update records are removed.** At the start of every live run, a record whose VMID is gone from the cluster, or is now a normal VM, an LXC container, or a linked clone, is removed with one line saying why. The check reads `/etc/pve/.vmlist` and the guest's config on its node. If either cannot be read, nothing is removed. A guest whose disk swap did not finish keeps its record.
- **One run at a time.** A live run, interactive or unattended, takes an exclusive lock on `/run/pve-template-prep.lock` before it asks anything or reads any record. A second run stops with `Another pve-template-prep run is in progress` and changes nothing. A locked-out unattended run prints `Automated update skipped` and exits 0. A dry run does not take the lock.

### Fixed
- **Replacing a template from the create path no longer destroys it.** The old VM was destroyed before the new image was imported, so any later failure left no template. A replace is now the update path's disk swap on the existing template: the new disk is attached first, the old one is deleted last, and `qm set` then applies the name, memory, cores, and bridge from this run. The VMID, firewall rules, and other options stay. If that last `qm set` fails, the template is already on the new disk and the result says those settings were not updated.
- **A missing working image stops the release before any guest changes.** Two runs at once shared the cache, and one run's cleanup deleted the image the other was about to import, which `qm importdisk` reported as `non-existent or non-regular file`. Besides the run lock, `qemu-img convert` must now leave a regular, non-empty file, and the image is checked again right before `qm create` or a disk swap.
- **No automated-update record is written until the operator picks weekly or monthly.** The answer now covers every template the run finished, including an existing template whose disk was replaced, and it replaces any earlier record for that VMID. No, `1`, or Enter removes an earlier record for those VMIDs. End of input changes no record. A dry run removes nothing.
- **Enrollment pins storage and a disk fingerprint.** Each record stores the file-storage id and a SHA-256 of the boot-disk file left at enrollment, alongside the existing distro, release, and upstream digest. An unattended run and interactive Update both refuse the guest when the live storage or disk fingerprint no longer matches, so a moved disk or a disk someone else replaced is not overwritten. Older records missing those fields are removed with a note to enroll again. Distro and release drive the catalog fetch and are not checked against the guest's name or tags.
- **Returning create/update asks about already-enrolled VMIDs before download.** Keep, change schedule, or turn off is recorded for the run and applied only to successful builds. Templates that had no prior record still get the post-build weekly/monthly/no prompt. Standalone image jobs ask neither. One schedule applies to the host; the other cron wrapper is removed. When the last enrollment for a schedule is gone, our cron script for that schedule is removed too.
- **An unattended update stops retrying a broken source.** A downloaded image that does not match its published checksum removes that record, leaves the existing disk unchanged, and the mail says how to enroll again. A failed lookup, an HTTP error, or a 404 from a mirror that has not synced keeps the record for the next run.

### Documentation
- `docs/DESIGN.md` and this changelog carry the same Apache License 2.0 notice as the README and the man page.

## 1.3.6 - 2026-10-27

### Changed
- `install.sh` installs `guestfs-tools` and `libguestfs-xfs` with `--no-install-recommends`, each only when dpkg says it is not installed. On PVE 9 (trixie) `libguestfs-tools` is a metapackage, and `guestfs-tools` Recommends it along with `virt-p2v`; skipping Recommends drops `libguestfs-tools`, `guestfish`, `guestmount`, and `virt-p2v` (20 packages down to 13 on a test node), none of which this tool calls. `libguestfs-xfs` is named explicitly so XFS root filesystems (RHEL-family guests) still mount. It no longer asks apt for `qemu-utils`: `qemu-img` already ships with `pve-qemu-kvm`, and `qemu-utils` is a real Debian package that could conflict with it. The "missing tool" error message gives the same command.
- README rewritten as a friendly overview: the problem, requirements, install, auto-update, a walkthrough, and troubleshooting. Technical detail moved into the new `docs/MANPAGE.md`.

### Security
- **The download cache can no longer be redirected by a local user.** Only the cache directory itself was checked for a symlink. A user who created `/var/tmp/pve-template-prep` first could swap `cache` for a symlink during a download and replace the verified image before import. Every directory on the path, as written and as resolved, must now belong to root and be writable by nobody else unless sticky. The backup directory and cache cleanup use the same check.
- **The swap tag no longer counts as a template.** A guest tagged `pve-prep-swap-<vmid>` without `template: 1` counted as a template, so the create path could `qm destroy` it and an update could replace its boot disk. Anyone who can edit tags could put that tag on a normal VM. Only `template: 1` counts now. A guest with only the tag is refused on both paths.

### Fixed
- **A template update that only fails to delete the old disk says so.** Once the new disk is the boot disk, deleting the previous volume is cleanup. That failure used to be reported as "the template flag was restored," which described a rollback. The guest is a template on the new image, the swap marker is removed, and the message says the template was updated and old disk cleanup failed. The previous volume stays unused. A failure before the new disk is attached still restores the template flag.
- **A template update attaches the image it imported.** It took the first `unusedN` line, so a template that already had an unused disk got that disk as its boot disk, and the old boot disk was deleted. The import is now the unused volume that is new since the import began. Snapshot sections are ignored.
- **A failed template update says how to finish.** The disk swap tags the template `pve-prep-swap-<vmid>` while its template flag is cleared. If the flag cannot be restored, the tag stays and the tool refuses the guest with `its disk update did not finish`: run `qm template <vmid>`, then update again. A failed attach deletes the volume it imported. The template's own tags are put back.
- **XFS support is installed on hosts that already have `virt-customize`.** `libguestfs-xfs` is only a Recommends of `libguestfs0`, and the installer skipped apt entirely when `virt-customize` was present. It now checks each package. Preflight stops with the install command when `libguestfs-xfs` is missing, or when `dpkg-query` cannot answer, instead of failing at mount time after the download.
- **Fedora picks the newest respin.** The release index is sorted as text, so `1.9` came after `1.10` and won. Composes are now compared as numbers, and the CHECKSUM file is the one for the chosen compose.
- **A container ID is no longer offered as free** when `/etc/pve/.vmlist` cannot be read. The fallback asked only `qm`, which reports a container's ID as missing; it now asks `pct` too.
- **VMID fields appear straight away.** Free VMIDs are read once from `/etc/pve/.vmlist` instead of one `qm status` per candidate. Each suggestion used to take 15 seconds or more. A container's ID now counts as taken too. The old per-ID probe remains as a fallback if the file cannot be read.
- **The installer checks modules by name** and removes any module or distro file the release does not ship. Running an older `install.sh` over a newer install used to stop with `pve_prep is missing modules`.

### Documentation
- Added `docs/MANPAGE.md` (technical reference), `docs/DESIGN.md` (decisions and reasoning), and this changelog. They replace `docs/reference.md`.

## 1.3.5 - 2026-10-20

### Added
- Licensed under Apache 2.0. `LICENSE` and `NOTICE` are installed next to the entry script, and every source file carries an SPDX identifier.

### Changed
- The update path asks for template VMIDs under the same **Template VMID(s)** section as the create path.

## 1.3.4 - 2026-10-20

### Changed
- The create path has a **Template VMID(s)** section with a two-line note, and every VMID field reads `<release> VM Template ID`.
- Defaults are shown as a `Setting` / `Default` table, drawn like the summary.
- The hardware question reads `Use this VM template config?`.
- The backup directory is named once, as the last line of the run, and only when a backup was written. The cache question no longer mentions backups.

### Fixed
- Keys typed ahead during a slow host lookup were printed twice. Terminal echo is now off while the interview runs.

## 1.3.3 - 2026-10-20

### Changed
- SSH is two questions: **SSH Password Authentication** and **Root SSH Access**. Each yes writes its own line into `00-enableroot.conf`. Two yeses write the same file as before. The summary shows `Password SSH` and `Root SSH`.

## 1.3.2 - 2026-10-20

### Changed
- **Disk backups moved** to `/var/backups/pve-template-prep` (mode `0700`, root). They used to share the download cache under `/var/tmp`, which is not promised to survive a reboot. Cache cleanup never opens the new directory and still skips a backup an older release left in the cache.
- Text fields show their parts in different styles: the question, the `(y/n) [Yes]` hint, and what you type. On the delete gate, `DELETE` is red.

## 1.3.1 - 2026-10-20

### Changed
- Every interview step is a section: a heading, a rule, then the question. A menu is erased once answered, leaving one line that names the choice.
- The summary is a table with an `Existing` column that says `new`, `replace`, or `delete VM` (with `back up,` in front when there is a backup). A disk that goes without a backup is red. The last screen is **Confirm Selections**.
- Dark and light palettes live in `pve_prep/palette.json`. The theme follows the terminal background, or `PVE_PREP_THEME`.
- Menu labels come from each distro file (AlmaLinux, not `alma`).

## 1.3.0 - 2026-10-20

### Added
- **What to build is the first question:** create templates, update a template's disk, or write standalone images.
- Standalone images can be qcow2 or raw.
- A raw file stays sparse when published across filesystems, such as the cache onto NFS.

### Changed
- **File storage only.** Every disk is a `.qcow2` or `.raw` file on directory, NFS, CIFS, btrfs, CephFS, or GlusterFS storage. ZFS, LVM, LVM-thin, RBD, and iSCSI are left out of the storage menu, and a template whose boot disk is on one is refused. Standalone images are the route onto block storage.
- A replaced boot disk stays on its current storage in its current format; those questions are not asked.
- Defaults appear in brackets on the VMID and yes/no questions. The field itself stays empty.
- `virt-customize` is given `--format` instead of probing the file.
- A terminal shows `Converting...` and `Preparing...` progress. `-v` shows the full `virt-customize` log.

### Removed
- In-place guest prep of a disk the tool did not download.
- Block-storage import as a raw volume.
- The `.img` extension for standalone files. Proxmox does not list `.img` in `import/`.

## 1.2.0 - 2026-10-17

### Changed
- Shorter questions, terminal color, and `qemu-img` convert progress.

## 1.1.3 - 2026-10-17

### Changed
- Replacing a template or its boot disk asks about a backup once, after the other options. Yes copies every disk first and confirms with `YES`. No deletes without a copy and confirms with `DELETE`.

### Fixed
- A normal VM is refused, and a linked clone is refused on template replace, disk replace, and stopped-VM prep.

## 1.1.2 - 2026-10-17

### Added
- Optional root password SSH, written to a `00-` drop-in so it wins over the image defaults.

## 1.1.1 - 2026-10-10

### Added
- An installed copy checks `main` for a newer version before the first question and offers to update.

### Fixed
- Volumes are listed even when `pvesm` rejects `--output-format` (PVE 9.2 prints the usage line last). The retry falls back to the text table, so a template with no linked clones can be replaced.

## 1.1.0 - 2026-10-10

### Added
- **Replace a template's boot disk** while keeping the template's config. Linked clones on any cluster node block both that swap and a full template replace.
- Each release asks for its own VMID. Enter assigns the next free ID from 9001.
- The volume format (qcow2 or raw) is chosen after the storage.

## 1.0.1 - 2026-10-09

### Changed
- Cache cleanup deletes working files but leaves disk backups in place, and the interview says so.

### Removed
- Fedora 42, which stopped building.

## 1.0.0 - 2026-10-09

First numbered release.

### Added
- Releases are loaded from one JSON file per distribution.
- `--version`, the startup line, and the download User-Agent share one version string. Each release being built is named on its own line.

### Removed
- Debian 11, whose security archive no longer ships `qemu-guest-agent`.

## Before 1.0.0

Initial development as `pve-cloud-prep`, 2026-10-08: Proxmox VE 9 cloud-image prep with an installer that fetches the runtime into `/opt`, prompts that explain themselves, menus on a terminal, a 16-color palette, new VMs set to `q35` and `x86-64-v2-AES`, and confirmation before converting a VM or deleting the prep cache. The entry script was renamed `pve-template-prep.py`.

## License

Apache License 2.0. Copyright 2026 Robert Tyree and hyper-focused. `LICENSE` holds the license text and `NOTICE` the attribution; redistribution carries `NOTICE` (section 4(d)). Running the program owes nothing. `vendor/` keeps its own licenses in `vendor/LICENSES`: prompt_toolkit is BSD-3-Clause; questionary and wcwidth are MIT.
