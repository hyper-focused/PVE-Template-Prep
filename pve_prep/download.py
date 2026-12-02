# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Robert Tyree and hyper-focused
"""Download, verify, convert, and publish a cloud image. Stdlib only."""

from __future__ import annotations

import errno
import hashlib
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from . import __version__
from .catalog import ImageSpec, finalize_index
from .safedir import UnsafeDirError, prepare_private_dir, verify_private_dir
from .vm import is_disk_backup, qemu_img_convert_argv

_TIMEOUT = 120
_CHUNK = 1024 * 1024
_ZERO_CHUNK = bytes(_CHUNK)
_HEADERS = {"User-Agent": f"pve-prep/{__version__}"}
_ALG_LEN = {"256": 64, "512": 128}
# Local digest mismatch after a finished stream: re-download this many times total.
_CHECKSUM_MISMATCH_ATTEMPTS = 3
_BSD = re.compile(
    r"^SHA(?:256|512)\s+\((?P<name>[^)]+)\)\s*=\s*(?P<hex>[0-9A-Fa-f]+)\s*$",
    re.IGNORECASE,
)
_CORE = re.compile(r"^(?P<hex>[0-9A-Fa-f]+)\s+\*?(?P<name>\S.*?)\s*$")
_BARE = re.compile(r"[0-9A-Fa-f]+")
_COLLISIONS = {"backup", "overwrite", "skip"}


@dataclass(frozen=True)
class PublishResult:
    """Where a disk image file landed. backup is set when the old file was kept."""

    status: str
    backup: str = ""
    replaced: bool = False


class DownloadError(Exception):
    """Fetch, checksum, convert, or publish failed."""

    status: int | None = None

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _basename(name: str) -> str:
    text = name.strip()
    if text.startswith("*"):
        text = text[1:]
    return PurePosixPath(text).name


def _prefer(digests: list[str], alg: str) -> str | None:
    if not digests:
        return None
    want = _ALG_LEN.get(alg)
    if want is not None:
        sized = [item for item in digests if len(item) == want]
        if sized:
            return sized[-1]
    return digests[-1]


def _mentioned(text: str, filename: str) -> bool:
    return (
        re.search(rf"(?<![\w.+-])\*?{re.escape(filename)}(?![\w.+-])", text)
        is not None
    )


def _body_lines(text: str):
    in_signature = False
    for raw in text.splitlines():
        line = raw.strip()
        upper = line.upper()
        if upper.startswith("-----BEGIN PGP SIGNATURE"):
            in_signature = True
            continue
        if upper.startswith("-----END PGP SIGNATURE"):
            in_signature = False
            continue
        if in_signature or not line or line.startswith(("#", "-----")):
            continue
        if upper.startswith("HASH:"):
            continue
        yield line


def _parse_named(line: str) -> tuple[str, str] | None:
    matched = _BSD.match(line) or _CORE.match(line)
    if matched is None:
        return None
    return matched.group("hex"), _basename(matched.group("name"))


def parse_checksum_file(text: str, filename: str, alg: str) -> str | None:
    """Return the lowercase digest for filename, or None."""
    base = _basename(filename)
    named: list[str] = []
    bare: list[str] = []
    other_names = False
    for line in _body_lines(text):
        parsed = _parse_named(line)
        if parsed is None:
            if _BARE.fullmatch(line):
                bare.append(line.lower())
            continue
        digest, found = parsed
        if found == base:
            named.append(digest.lower())
        else:
            other_names = True
    chosen = _prefer(named, alg)
    if chosen:
        return chosen
    # A file that is only a digest has no foreign filenames, so it counts.
    stripped = text.strip()
    if _BARE.fullmatch(stripped):
        return _prefer([stripped.lower()], alg)
    if bare and (_mentioned(text, base) or not other_names):
        return _prefer(bare, alg)
    return None


def file_digest(path: Path, alg: str) -> str:
    """Streaming lowercase hex digest. alg is '256' or '512'."""
    if alg == "256":
        hasher = hashlib.sha256()
    elif alg == "512":
        hasher = hashlib.sha512()
    else:
        raise DownloadError(f"unsupported checksum alg: {alg}")
    with Path(path).open("rb") as handle:
        while True:
            chunk = handle.read(_CHUNK)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _open(url: str):
    request = urllib.request.Request(url, headers=_HEADERS)
    try:
        return urllib.request.urlopen(request, timeout=_TIMEOUT)
    except urllib.error.HTTPError as exc:
        raise DownloadError(f"HTTP {exc.code} for {url}", status=exc.code) from exc
    except urllib.error.URLError as exc:
        raise DownloadError(f"fetch failed for {url}: {exc.reason}") from exc


def _read_text(url: str) -> str:
    with _open(url) as response:
        return response.read().decode("utf-8", "replace")


def _stream(url: str, dest: Path) -> None:
    with _open(url) as response, dest.open("wb") as handle:
        while True:
            chunk = response.read(_CHUNK)
            if not chunk:
                break
            handle.write(chunk)
        handle.flush()
        os.fsync(handle.fileno())


def _prepare_cache(cache_dir: Path) -> None:
    """Root-only cache that no other user can swap during a long download.

    /var/tmp is world-writable. A parent another user created first, or a
    symlink anywhere on the path, would let them replace a verified image.
    """
    try:
        prepare_private_dir(cache_dir)
    except (UnsafeDirError, OSError) as exc:
        raise DownloadError(f"unsafe cache dir {cache_dir}: {exc}") from exc


def cache_may_be_cleared(resolved: Path) -> bool:
    """True only for a real .../pve-template-prep/cache directory."""
    forbidden = {Path("/"), Path("/var"), Path("/var/tmp"), Path("/tmp")}
    if resolved in forbidden:
        return False
    return resolved.name == "cache" and resolved.parent.name == "pve-template-prep"


def clear_cache(cache_dir: str | Path) -> None:
    """Delete the working files inside the prep cache. Leave the directory.

    A disk backup (vm-<id>-<bus>.bak.<stamp>.qcow2) is never deleted, even
    when the name is a symlink or a directory. Other child symlinks are
    unlinked and not followed. The cache dir itself must not be a symlink,
    no other user may control a directory above it, and it must resolve to
    .../pve-template-prep/cache.
    """
    path = Path(cache_dir)
    if path.is_symlink():
        raise DownloadError(f"cache dir is a symlink: {path}")
    if not path.exists():
        return
    if not path.is_dir():
        raise DownloadError(f"cache dir is not a directory: {path}")
    try:
        resolved = verify_private_dir(path)
    except (UnsafeDirError, OSError) as exc:
        raise DownloadError(f"refusing to clear {path}: {exc}") from exc
    if not cache_may_be_cleared(resolved):
        raise DownloadError(f"refusing to clear {resolved}")
    for child in resolved.iterdir():
        if is_disk_backup(child.name):
            continue
        if child.is_symlink() or not child.is_dir():
            child.unlink()
        else:
            shutil.rmtree(child)


def _refuse_symlink(path: Path) -> None:
    if path.is_symlink():
        raise DownloadError(f"refusing symlink: {path}")


def _checksum_for(text: str, filename: str, alg: str, url: str) -> str:
    published = parse_checksum_file(text, filename, alg)
    if not published:
        raise DownloadError(f"published checksum missing for {filename} in {url}")
    return published


def _local_mismatch_message(filename: str, got: str, expected: str) -> str:
    """Downloaded bytes failed the published digest. Upstream lookup already succeeded."""
    return (
        f"downloaded image checksum mismatch for {filename}: "
        f"got {got} expected {expected}"
    )


def _dry_name(spec: ImageSpec) -> str:
    if spec.filename:
        return spec.filename
    if spec.source == "cloudlinux-catalog":
        return f"cloudlinux-{spec.release}-openstack.qcow2"
    return f"Fedora-Cloud-Base-Generic-{spec.release}.qcow2"


def _expected_digest(spec: ImageSpec) -> tuple[str | None, str]:
    """Return the checksum-file text, when there is one, and the expected digest.

    CloudLinux puts the SHA256 on the catalog row. Other images publish a SUM file.
    An embedded digest is not reused for an alternate filename.
    """
    embedded = spec.checksum.strip().lower()
    if embedded:
        want = _ALG_LEN.get(spec.checksum_alg)
        if want is None or re.fullmatch(rf"[0-9a-f]{{{want}}}", embedded) is None:
            raise DownloadError(
                f"published catalog checksum invalid for {spec.filename or spec.url}"
            )
        return None, embedded
    if not spec.checksum_url:
        raise DownloadError(f"published checksum URL missing for {spec.url}")
    try:
        text = _read_text(spec.checksum_url)
    except DownloadError as exc:
        raise DownloadError(
            f"published checksum file unreadable at {spec.checksum_url}: {exc}"
        ) from exc
    digest = _checksum_for(text, spec.filename, spec.checksum_alg, spec.checksum_url)
    return text, digest


def fetch_verified(
    spec: ImageSpec,
    cache_dir: Path,
    *,
    dry_run: bool = False,
    quiet: bool = False,
) -> Path:
    """Download spec into cache_dir and verify it. Reuse a matching cache hit."""
    cache_dir = Path(cache_dir)
    if dry_run:
        dest = cache_dir / _dry_name(spec)
        if not spec.filename and spec.source == "cloudlinux-catalog":
            print(
                f"resolve {spec.url} -> cloudlinux {spec.release} "
                "minimal openstack qcow2"
            )
            print(f"download <resolved url> -> {dest}")
        else:
            print(f"download {spec.url} -> {dest}")
        return dest

    _prepare_cache(cache_dir)
    if not spec.filename:
        spec = finalize_index(spec, _read_text(spec.url))
        if not quiet:
            print(f"resolved {spec.distro} {spec.release} -> {spec.url}")
    filename = spec.filename
    source = spec.url
    checksum_text, published = _expected_digest(spec)
    final = cache_dir / filename
    _refuse_symlink(final)
    if final.is_file() and file_digest(final, spec.checksum_alg) == published:
        print(f"reuse {final}")
        return final

    partial = final.with_name(final.name + ".partial")
    _refuse_symlink(partial)
    last_mismatch: DownloadError | None = None
    try:
        for attempt in range(_CHECKSUM_MISMATCH_ATTEMPTS):
            try:
                try:
                    _stream(source, partial)
                except DownloadError as exc:
                    if exc.status != 404 or not spec.alt_url:
                        raise
                    if checksum_text is None:
                        raise DownloadError(
                            f"published checksum file missing for alternate "
                            f"{spec.alt_url}"
                        ) from exc
                    filename = PurePosixPath(spec.alt_url).name
                    published = _checksum_for(
                        checksum_text,
                        filename,
                        spec.checksum_alg,
                        spec.checksum_url,
                    )
                    partial.unlink(missing_ok=True)
                    final = cache_dir / filename
                    partial = final.with_name(final.name + ".partial")
                    _refuse_symlink(final)
                    _refuse_symlink(partial)
                    source = spec.alt_url
                    _stream(source, partial)
                got = file_digest(partial, spec.checksum_alg)
                if got == published:
                    os.replace(partial, final)
                    return final
                last_mismatch = DownloadError(
                    _local_mismatch_message(filename, got, published)
                )
                partial.unlink(missing_ok=True)
                if attempt + 1 < _CHECKSUM_MISMATCH_ATTEMPTS and not quiet:
                    print(
                        f"retry download {filename} after local checksum mismatch "
                        f"(attempt {attempt + 1}/{_CHECKSUM_MISMATCH_ATTEMPTS})"
                    )
            except DownloadError:
                partial.unlink(missing_ok=True)
                raise
        assert last_mismatch is not None
        raise last_mismatch
    except Exception:
        partial.unlink(missing_ok=True)
        raise


def convert(
    src: Path,
    dest: Path,
    disk_format: str,
    *,
    dry_run: bool = False,
    run=None,
) -> None:
    """qemu-img convert -O raw|qcow2. dry_run prints argv and does not call run."""
    if disk_format not in {"raw", "qcow2"}:
        raise DownloadError(f"unsupported disk format: {disk_format}")
    src = Path(src)
    dest = Path(dest)
    argv = qemu_img_convert_argv(str(src), str(dest), disk_format)
    if dry_run:
        print(" ".join(argv))
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    # qm importdisk rejects a symlink. A leftover link must not stay as the work file.
    if dest.is_symlink():
        dest.unlink()
    elif dest.exists() and not dest.is_file():
        raise DownloadError(f"{dest} is not a regular file")
    proc = subprocess.run(argv, check=False) if run is None else run(argv)
    code = getattr(proc, "returncode", 1)
    if code != 0:
        raise DownloadError(f"qemu-img convert failed ({code})")
    if dest.is_symlink() or not dest.is_file() or dest.stat().st_size <= 0:
        raise DownloadError(f"qemu-img convert exited 0 but {dest} is missing or empty")


def _backup_path(dest: Path) -> Path:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    candidate = Path(f"{dest}.bak.{stamp}")
    counter = 1
    while candidate.exists():
        candidate = Path(f"{dest}.bak.{stamp}.{counter}")
        counter += 1
    return candidate


def _copy_sparse(inp, out) -> None:
    """Copy inp to out and leave all-zero chunks as holes.

    A raw image is mostly zeros. A plain copy to another filesystem would
    allocate every byte. truncate sets the length when the file ends in a hole.
    """
    size = 0
    while True:
        chunk = inp.read(_CHUNK)
        if not chunk:
            break
        if chunk == _ZERO_CHUNK[: len(chunk)]:
            out.seek(len(chunk), os.SEEK_CUR)
        else:
            out.write(chunk)
        size += len(chunk)
    out.truncate(size)


def _move_file(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dest)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise DownloadError(f"publish failed: {exc}") from exc
    temporary = dest.parent / f".{dest.name}.{os.getpid()}.partial"
    try:
        with src.open("rb") as inp, temporary.open("wb") as out:
            _copy_sparse(inp, out)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, dest)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise
    src.unlink()


def publish(src: Path, dest: Path, collision: str, *, dry_run: bool = False) -> PublishResult:
    """Place src at dest. collision is backup, overwrite, or skip."""
    if collision not in _COLLISIONS:
        raise DownloadError(f"unknown collision policy: {collision}")
    src = Path(src)
    dest = Path(dest)
    if collision == "skip" and dest.exists():
        print(f"skip {dest}")
        return PublishResult("skipped")
    if dry_run:
        backup = ""
        replaced = False
        if dest.exists() and collision == "backup":
            backup = f"{dest}.bak.<UTC>"
            print(f"backup {dest} -> {backup}")
        elif dest.exists() and collision == "overwrite":
            replaced = True
        print(f"move {src} -> {dest}")
        return PublishResult("written", backup, replaced)

    backup_path = ""
    replaced = collision == "overwrite" and dest.exists()
    if collision == "backup" and dest.exists():
        backup = _backup_path(dest)
        os.replace(dest, backup)
        backup_path = str(backup)
        print(f"backup {dest} -> {backup}")
    try:
        _move_file(src, dest)
    except Exception:
        if backup_path and not dest.exists():
            try:
                os.replace(backup_path, dest)
            except OSError:
                pass
        raise
    return PublishResult("written", backup_path, replaced)
