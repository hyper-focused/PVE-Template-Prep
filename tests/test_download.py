# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Robert Tyree and hyper-focused
"""Checksum parsing, publish, convert, and dry-run fetch. No network."""

from __future__ import annotations

import hashlib
import json
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import mock

from privtmp import private_tempdir
from pve_prep.catalog import releases_for
from pve_prep.download import (
    DownloadError,
    _CHECKSUM_MISMATCH_ATTEMPTS,
    cache_may_be_cleared,
    clear_cache,
    convert,
    fetch_verified,
    file_digest,
    parse_checksum_file,
    publish,
)


def _by_release(distro: str, release: str):
    return next(spec for spec in releases_for(distro) if spec.release == release)


class ParseChecksumTests(unittest.TestCase):
    def test_three_dialects_and_pgp(self) -> None:
        image = "image.qcow2"
        sha256 = "ab" * 32
        sha512 = "cd" * 64
        other = "ef" * 32

        debian = f"{sha512.upper()}  debian-12-genericcloud-amd64.qcow2\n"
        self.assertEqual(
            parse_checksum_file(debian, "debian-12-genericcloud-amd64.qcow2", "512"),
            sha512,
        )

        ubuntu = (
            f"{sha256} *ubuntu-22.04-server-cloudimg-amd64.img\n"
            f"{other} *ubuntu-22.04-server-cloudimg-amd64.manifest\n"
        )
        self.assertEqual(
            parse_checksum_file(
                ubuntu,
                "ubuntu-22.04-server-cloudimg-amd64.img",
                "256",
            ),
            sha256,
        )

        alma = (
            "# AlmaLinux-9-GenericCloud-latest.x86_64.qcow2: 12 bytes\n"
            f"SHA256 (AlmaLinux-9-GenericCloud-latest.x86_64.qcow2) = {sha256.upper()}\n"
        )
        self.assertEqual(
            parse_checksum_file(
                alma,
                "AlmaLinux-9-GenericCloud-latest.x86_64.qcow2",
                "256",
            ),
            sha256,
        )

        fake = "ff" * 32
        pgp = (
            "-----BEGIN PGP SIGNED MESSAGE-----\n"
            "Hash: SHA256\n"
            "\n"
            f"SHA256 ({image}) = {sha256}\n"
            "-----BEGIN PGP SIGNATURE-----\n"
            "\n"
            f"SHA256 ({image}) = {fake}\n"
            "-----END PGP SIGNATURE-----\n"
        )
        self.assertEqual(parse_checksum_file(pgp, image, "256"), sha256)
        self.assertIsNone(parse_checksum_file(alma, "missing.qcow2", "256"))

    def test_alg_length_preference(self) -> None:
        name = "AlmaLinux-9-GenericCloud-latest.x86_64.qcow2"
        sha256 = "11" * 32
        sha512 = "22" * 64
        text = f"SHA256 ({name}) = {sha256}\nSHA512 ({name}) = {sha512}\n"
        self.assertEqual(parse_checksum_file(text, name, "256"), sha256)
        self.assertEqual(parse_checksum_file(text, name, "512"), sha512)

    def test_bare_digest_only_without_foreign_names(self) -> None:
        digest = "a1" * 32
        self.assertEqual(parse_checksum_file(digest + "\n", "file.qcow2", "256"), digest)
        mixed = f"{'bb' * 32}  other.qcow2\n{digest}\n"
        self.assertIsNone(parse_checksum_file(mixed, "file.qcow2", "256"))


class FileDigestTests(unittest.TestCase):
    def test_file_digest_matches_hashlib(self) -> None:
        payload = b"cloud-image"
        with private_tempdir() as tmp:
            path = Path(tmp) / "disk.img"
            path.write_bytes(payload)
            self.assertEqual(file_digest(path, "256"), hashlib.sha256(payload).hexdigest())
            self.assertEqual(file_digest(path, "512"), hashlib.sha512(payload).hexdigest())
            with self.assertRaises(DownloadError):
                file_digest(path, "md5")


def _seek_gap_is_a_hole(root: Path) -> bool:
    probe = root / "probe"
    with probe.open("wb") as out:
        out.write(b"x")
        out.seek(8 * 1024 * 1024)
        out.write(b"x")
    allocated = probe.stat().st_blocks * 512
    probe.unlink()
    return allocated < 4 * 1024 * 1024


class PublishTests(unittest.TestCase):
    def test_backup_skip_and_overwrite(self) -> None:
        with private_tempdir() as tmp:
            root = Path(tmp)
            dest = root / "disk.qcow2"
            dest.write_bytes(b"old")

            src = root / "incoming.qcow2"
            src.write_bytes(b"new")
            saved = publish(src, dest, "backup")
            self.assertEqual(saved.status, "written")
            self.assertFalse(saved.replaced)
            self.assertEqual(dest.read_bytes(), b"new")
            self.assertFalse(src.exists())
            backups = list(root.glob("disk.qcow2.bak.*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(saved.backup, str(backups[0]))
            self.assertRegex(backups[0].name, r"^disk\.qcow2\.bak\.\d{8}T\d{6}Z$")
            self.assertEqual(backups[0].read_bytes(), b"old")

            kept = root / "kept.qcow2"
            kept.write_bytes(b"keep-me")
            src = root / "ignored.qcow2"
            src.write_bytes(b"nope")
            self.assertEqual(publish(src, kept, "skip").status, "skipped")
            self.assertEqual(kept.read_bytes(), b"keep-me")
            self.assertEqual(src.read_bytes(), b"nope")

            src = root / "replace.qcow2"
            src.write_bytes(b"replaced")
            replaced = publish(src, kept, "overwrite")
            self.assertEqual(replaced.status, "written")
            self.assertTrue(replaced.replaced)
            self.assertEqual(replaced.backup, "")
            self.assertEqual(kept.read_bytes(), b"replaced")
            self.assertFalse(src.exists())
            self.assertEqual(list(root.glob("kept.qcow2.bak.*")), [])

            fresh = root / "fresh.qcow2"
            src = root / "first.qcow2"
            src.write_bytes(b"first")
            fresh_result = publish(src, fresh, "skip")
            self.assertEqual(fresh_result.status, "written")
            self.assertFalse(fresh_result.replaced)
            self.assertEqual(fresh.read_bytes(), b"first")

    def test_cross_filesystem_publish_keeps_holes(self) -> None:
        import errno
        import os

        real_replace = os.replace
        calls = {"n": 0}

        def replace(src, dest):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError(errno.EXDEV, "cross-device link")
            return real_replace(src, dest)

        mib = 1024 * 1024
        with private_tempdir() as tmp:
            root = Path(tmp)
            for tail in (b"end", b""):
                src = root / "incoming.raw"
                with src.open("wb") as out:
                    out.write(b"boot")
                    out.truncate(16 * mib)
                    if tail:
                        out.seek(0, os.SEEK_END)
                        out.write(tail)
                expected = src.read_bytes()
                dest = root / f"disk-{len(tail)}.raw"
                calls["n"] = 0
                with mock.patch("pve_prep.download.os.replace", side_effect=replace):
                    publish(src, dest, "overwrite")
                self.assertFalse(src.exists())
                self.assertEqual(dest.read_bytes(), expected)
                # A plain copy allocates all 16 MiB. The holes stay holes on a
                # filesystem that makes one from a seek gap (ext4, XFS, NFS; not APFS).
                if _seek_gap_is_a_hole(root):
                    self.assertLess(dest.stat().st_blocks * 512, 4 * mib)

    def test_unknown_collision_and_dry_run(self) -> None:
        with private_tempdir() as tmp:
            root = Path(tmp)
            dest = root / "disk.qcow2"
            dest.write_bytes(b"old")
            src = root / "incoming.qcow2"
            src.write_bytes(b"new")
            with self.assertRaises(DownloadError):
                publish(src, dest, "merge")
            with redirect_stdout(StringIO()):
                self.assertEqual(publish(src, dest, "skip", dry_run=True).status, "skipped")
            self.assertEqual(dest.read_bytes(), b"old")
            self.assertTrue(src.exists())


class ConvertTests(unittest.TestCase):
    def test_dry_run_does_not_call_run(self) -> None:
        called: list[list[str]] = []

        def run(argv: list[str]):
            called.append(argv)
            raise AssertionError("dry_run must not call run")

        with private_tempdir() as tmp:
            dest = Path(tmp) / "nested" / "disk.raw"
            with redirect_stdout(StringIO()) as buffer:
                convert(Path("in.qcow2"), dest, "raw", dry_run=True, run=run)
            self.assertEqual(called, [])
            self.assertFalse(dest.parent.exists())
            self.assertIn("qemu-img convert -O raw", buffer.getvalue())

    def test_nonzero_and_bad_format(self) -> None:
        def run(argv: list[str]):
            return subprocess_result(argv, 7)

        with self.assertRaises(DownloadError):
            convert(Path("in.img"), Path("out.qcow2"), "qcow2", run=run)
        with self.assertRaises(DownloadError):
            convert(Path("in.img"), Path("out.raw"), "vmdk", dry_run=True, run=run)

    def test_exit_zero_needs_a_non_empty_regular_file(self) -> None:
        def writes(content: bytes | None):
            def run(argv: list[str]):
                if content is not None:
                    Path(argv[-1]).write_bytes(content)
                return subprocess_result(argv, 0)

            return run

        with private_tempdir() as tmp:
            dest = Path(tmp) / "disk.qcow2.work"
            for content in (None, b""):
                dest.unlink(missing_ok=True)
                with self.assertRaises(DownloadError) as caught:
                    convert(Path("in.img"), dest, "qcow2", run=writes(content))
                self.assertIn("missing or empty", str(caught.exception))
            convert(Path("in.img"), dest, "qcow2", run=writes(b"QFI"))
            self.assertEqual(dest.read_bytes(), b"QFI")

    def test_leftover_symlink_is_replaced_and_its_target_kept(self) -> None:
        with private_tempdir() as tmp:
            target = Path(tmp) / "elsewhere.qcow2"
            target.write_bytes(b"keep")
            dest = Path(tmp) / "disk.qcow2.work"
            dest.symlink_to(target)

            def run(argv: list[str]):
                self.assertFalse(Path(argv[-1]).is_symlink())
                Path(argv[-1]).write_bytes(b"QFI")
                return subprocess_result(argv, 0)

            convert(Path("in.img"), dest, "qcow2", run=run)
            self.assertFalse(dest.is_symlink())
            self.assertEqual(target.read_bytes(), b"keep")
            folder = Path(tmp) / "dir.work"
            folder.mkdir()
            with self.assertRaises(DownloadError):
                convert(Path("in.img"), folder, "qcow2", run=run)


class FetchDryRunTests(unittest.TestCase):
    def test_fetch_verified_dry_run_skips_network(self) -> None:
        debian = _by_release("debian", "12")
        fedora = _by_release("fedora", "44")
        with private_tempdir() as tmp:
            cache = Path(tmp) / "cache"
            with redirect_stdout(StringIO()) as buffer:
                dest = fetch_verified(debian, cache, dry_run=True)
            self.assertEqual(dest, cache / debian.filename)
            self.assertFalse(cache.exists())
            self.assertIn(f"download {debian.url} -> {dest}", buffer.getvalue())

            with redirect_stdout(StringIO()) as buffer:
                fed_dest = fetch_verified(fedora, cache, dry_run=True)
            self.assertEqual(fed_dest.name, "Fedora-Cloud-Base-Generic-44.qcow2")
            self.assertIn(fedora.url, buffer.getvalue())
            self.assertFalse(cache.exists())
            self.assertFalse(fed_dest.exists())

            cloudlinux = _by_release("cloudlinux", "9")
            with redirect_stdout(StringIO()) as buffer:
                cl_dest = fetch_verified(cloudlinux, cache, dry_run=True)
            text = buffer.getvalue()
            self.assertEqual(cl_dest.name, "cloudlinux-9-openstack.qcow2")
            self.assertIn(f"resolve {cloudlinux.url}", text)
            self.assertIn("download <resolved url> ->", text)
            self.assertFalse(cache.exists())
            self.assertFalse(cl_dest.exists())


class CloudLinuxFetchTests(unittest.TestCase):
    def test_catalog_digest_is_checked_and_no_sum_file_is_fetched(self) -> None:
        payload = b"qcow-bytes"
        digest = hashlib.sha256(payload).hexdigest()
        filename = "cloudlinux-9.8-x86_64-openstack-20261007.qcow2"
        href = f"/images/openstack/cloudlinux/nopanel/9-amd64/{filename}"
        catalog = json.dumps(
            {
                "productVersions": [
                    {
                        "systemName": "CloudLinux",
                        "major": 9,
                        "panels": [
                            {
                                "name": "nopanel",
                                "rows": [
                                    {
                                        "brand": "openstack",
                                        "checksum": digest,
                                        "action": {"kind": "download", "href": href},
                                    }
                                ],
                            }
                        ],
                    }
                ]
            }
        )
        spec = _by_release("cloudlinux", "9")
        reads: list[str] = []
        streams: list[str] = []

        def read_text(url: str) -> str:
            reads.append(url)
            return catalog

        def stream(url: str, dest: Path) -> None:
            streams.append(url)
            dest.write_bytes(payload)

        with private_tempdir() as tmp:
            cache = Path(tmp) / "cache"
            with (
                mock.patch("pve_prep.download._read_text", read_text),
                mock.patch("pve_prep.download._stream", stream),
                redirect_stdout(StringIO()),
            ):
                dest = fetch_verified(spec, cache)
            self.assertEqual(reads, [spec.url])
            self.assertEqual(streams, ["https://images.cloudlinux.com" + href])
            self.assertEqual(dest.name, filename)
            self.assertEqual(dest.read_bytes(), payload)

            streams.clear()
            with (
                mock.patch("pve_prep.download._read_text", read_text),
                mock.patch("pve_prep.download._stream", stream),
                redirect_stdout(StringIO()),
            ):
                again = fetch_verified(spec, cache)
            self.assertEqual(again, dest)
            self.assertEqual(streams, [])

            dest.unlink()

            streams.clear()

            def bad_stream(url: str, dest: Path) -> None:
                streams.append(url)
                dest.write_bytes(b"nope")

            with (
                mock.patch("pve_prep.download._read_text", read_text),
                mock.patch("pve_prep.download._stream", bad_stream),
                redirect_stdout(StringIO()),
            ):
                with self.assertRaises(DownloadError) as caught:
                    fetch_verified(spec, cache)
            self.assertEqual(len(streams), _CHECKSUM_MISMATCH_ATTEMPTS)
            message = str(caught.exception)
            self.assertIn("downloaded image checksum mismatch", message)
            self.assertIn("got ", message)
            self.assertIn("expected ", message)
            self.assertEqual(list(cache.glob("*.partial")), [])
            self.assertFalse(dest.exists())


class ChecksumRetryTests(unittest.TestCase):
    def test_mismatch_retries_then_succeeds(self) -> None:
        payload = b"good-bytes"
        digest = hashlib.sha256(payload).hexdigest()
        filename = "AlmaLinux-9-GenericCloud-latest.x86_64.qcow2"
        checksum = f"SHA256 ({filename}) = {digest}\n"
        spec = _by_release("alma", "9")
        streams: list[str] = []

        def read_text(url: str) -> str:
            self.assertEqual(url, spec.checksum_url)
            return checksum

        def stream(url: str, dest: Path) -> None:
            streams.append(url)
            if len(streams) < 3:
                dest.write_bytes(b"corrupt")
            else:
                dest.write_bytes(payload)

        with private_tempdir() as tmp:
            cache = Path(tmp) / "cache"
            with (
                mock.patch("pve_prep.download._read_text", read_text),
                mock.patch("pve_prep.download._stream", stream),
                redirect_stdout(StringIO()) as buffer,
            ):
                dest = fetch_verified(spec, cache)
            self.assertEqual(len(streams), 3)
            self.assertEqual(dest.read_bytes(), payload)
            self.assertIn("local checksum mismatch", buffer.getvalue())

    def test_mismatch_exhausts_attempts_and_names_local_bytes(self) -> None:
        digest = hashlib.sha256(b"wanted").hexdigest()
        filename = "AlmaLinux-9-GenericCloud-latest.x86_64.qcow2"
        checksum = f"SHA256 ({filename}) = {digest}\n"
        spec = _by_release("alma", "9")
        streams: list[str] = []

        def read_text(url: str) -> str:
            return checksum

        def stream(url: str, dest: Path) -> None:
            streams.append(url)
            dest.write_bytes(b"bad")

        with private_tempdir() as tmp:
            cache = Path(tmp) / "cache"
            with (
                mock.patch("pve_prep.download._read_text", read_text),
                mock.patch("pve_prep.download._stream", stream),
                redirect_stdout(StringIO()),
            ):
                with self.assertRaises(DownloadError) as caught:
                    fetch_verified(spec, cache)
            self.assertEqual(len(streams), _CHECKSUM_MISMATCH_ATTEMPTS)
            message = str(caught.exception)
            self.assertIn("downloaded image checksum mismatch", message)
            self.assertIn(filename, message)
            self.assertNotIn("published checksum missing", message)
            self.assertNotIn("published checksum file unreadable", message)
            self.assertEqual(list(cache.glob("*.partial")), [])

    def test_missing_published_checksum_is_not_a_local_mismatch(self) -> None:
        filename = "AlmaLinux-9-GenericCloud-latest.x86_64.qcow2"
        checksum = f"SHA256 (other-file.qcow2) = {'ab' * 32}\n"
        spec = _by_release("alma", "9")
        streams: list[str] = []

        def read_text(url: str) -> str:
            return checksum

        def stream(url: str, dest: Path) -> None:
            streams.append(url)
            dest.write_bytes(b"unused")

        with private_tempdir() as tmp:
            cache = Path(tmp) / "cache"
            with (
                mock.patch("pve_prep.download._read_text", read_text),
                mock.patch("pve_prep.download._stream", stream),
                redirect_stdout(StringIO()),
            ):
                with self.assertRaises(DownloadError) as caught:
                    fetch_verified(spec, cache)
            self.assertEqual(streams, [])
            message = str(caught.exception)
            self.assertIn("published checksum missing", message)
            self.assertIn(filename, message)
            self.assertNotIn("downloaded image checksum mismatch", message)

    def test_unreadable_published_checksum_file_is_named(self) -> None:
        spec = _by_release("alma", "9")
        streams: list[str] = []

        def read_text(url: str) -> str:
            raise DownloadError(f"HTTP 503 for {url}", status=503)

        def stream(url: str, dest: Path) -> None:
            streams.append(url)

        with private_tempdir() as tmp:
            cache = Path(tmp) / "cache"
            with (
                mock.patch("pve_prep.download._read_text", read_text),
                mock.patch("pve_prep.download._stream", stream),
                redirect_stdout(StringIO()),
            ):
                with self.assertRaises(DownloadError) as caught:
                    fetch_verified(spec, cache)
            self.assertEqual(streams, [])
            message = str(caught.exception)
            self.assertIn("published checksum file unreadable", message)
            self.assertIn(spec.checksum_url, message)
            self.assertNotIn("downloaded image checksum mismatch", message)


class ClearCacheTests(unittest.TestCase):
    def test_roots_are_refused_before_anything_is_deleted(self) -> None:
        for path in (Path("/"), Path("/var"), Path("/var/tmp"), Path("/tmp")):
            self.assertFalse(cache_may_be_cleared(path))

    def test_clears_children_and_does_not_follow_a_symlink(self) -> None:
        with private_tempdir() as tmp:
            root = Path(tmp)
            cache = root / "pve-template-prep" / "cache"
            cache.mkdir(parents=True)
            (cache / "image.qcow2").write_text("img")
            nested = cache / "workdir"
            nested.mkdir()
            (nested / "partial").write_text("part")
            outside = root / "keep-me.txt"
            outside.write_text("safe")
            (cache / "linked").symlink_to(outside)
            clear_cache(cache)
            self.assertTrue(cache.is_dir())
            self.assertEqual(list(cache.iterdir()), [])
            self.assertEqual(outside.read_text(), "safe")

    def test_disk_backups_are_never_deleted(self) -> None:
        with private_tempdir() as tmp:
            root = Path(tmp)
            cache = root / "pve-template-prep" / "cache"
            cache.mkdir(parents=True)
            backup = cache / "vm-910-scsi0.bak.20261009T153045Z.qcow2"
            backup.write_text("disk")
            other = cache / "vm-9001-nvme0.bak.20261009T153045Z.qcow2"
            other.write_text("nvme")
            work = cache / "debian-12-genericcloud-amd64.qcow2"
            work.write_text("img")
            lookalike = cache / "vm-910-scsi0.bak.not-a-stamp.qcow2"
            lookalike.write_text("nope")
            nested = cache / "workdir"
            nested.mkdir()
            (nested / "partial").write_text("part")
            outside = root / "keep-me.txt"
            outside.write_text("safe")
            linked = cache / "vm-910-virtio1.bak.20261009T153045Z.qcow2"
            linked.symlink_to(outside)
            decoy = cache / "vm-42-ide0.bak.20261009T153045Z.qcow2"
            decoy.mkdir()
            (decoy / "inside").write_text("keep")
            clear_cache(cache)
            self.assertEqual(backup.read_text(), "disk")
            self.assertEqual(other.read_text(), "nvme")
            self.assertTrue(linked.is_symlink())
            self.assertEqual(outside.read_text(), "safe")
            self.assertEqual((decoy / "inside").read_text(), "keep")
            self.assertFalse(work.exists())
            self.assertFalse(lookalike.exists())
            self.assertFalse(nested.exists())

    def test_refuses_a_symlink_and_a_wrong_directory(self) -> None:
        with private_tempdir() as tmp:
            root = Path(tmp)
            real = root / "pve-template-prep" / "cache"
            real.mkdir(parents=True)
            (real / "secret").write_text("keep")
            link = root / "alias"
            link.symlink_to(real)
            with self.assertRaises(DownloadError):
                clear_cache(link)
            self.assertEqual((real / "secret").read_text(), "keep")

            wrong = root / "cache"
            wrong.mkdir()
            (wrong / "file").write_text("stay")
            with self.assertRaises(DownloadError):
                clear_cache(wrong)
            self.assertEqual((wrong / "file").read_text(), "stay")

            missing = root / "pve-template-prep" / "missing-cache"
            clear_cache(missing)
            self.assertFalse(missing.exists())


def subprocess_result(argv: list[str], code: int):
    class _Result:
        returncode = code

        def __init__(self) -> None:
            self.args = argv

    return _Result()


if __name__ == "__main__":
    unittest.main()
