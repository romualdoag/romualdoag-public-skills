#!/usr/bin/env python3
"""PATH-P11: path comparisons must be realpath + NFC + case-insensitive.

Guards covered (behavioural: every test FAILS on the pre-fix scripts and
passes after):
  - shared ml.path_inside (new helper: realpath + NFC + casefold, fail-closed)
  - media-dedup scan.walk: `Fotos.PHOTOSLIBRARY` root refused (was
    case-sensitive substring); nested `X.PhotosLibrary` pruned (was descended)
  - media-dedup scan.is_reference: case/NFD/symlink variants protected
    (was a case-sensitive, non-NFC normpath prefix)
  - media-dedup apply.is_under: case/NFD/symlink variants (was abspath prefix)
  - media-dedup cross_root_report.norm/inside: case variants match (normcase
    is identity on macOS and POSIX)

SYNTHETIC fixtures only, inside a temp dir. P7: HOME/XDG pointed at tmp.
Run: python3 -I plugins/media-dedup/tests/test_path_guards.py
"""
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock as mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "media-dedup", "scripts")
sys.path.insert(0, SCRIPTS)
import medialib as ml  # noqa: E402
import scan as dscan  # noqa: E402
import apply as dapply  # noqa: E402
import cross_root_report as xrep  # noqa: E402

NFC_CAFE = "caf\u00e9"          # NFC: e + U+00E9
NFD_CAFE = "cafe\u0301"        # NFD: e + U+0301 (different bytes, same folder on macOS)


def touch(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b"synthetic")
    return path


class PathInside(unittest.TestCase):
    def test_exact_and_child(self):
        self.assertTrue(ml.path_inside("/m/ref", "/m/ref"))
        self.assertTrue(ml.path_inside("/m/ref/x.jpg", "/m/ref"))
        self.assertTrue(ml.path_inside("/m/ref/sub/x.jpg", "/m/ref"))

    def test_case_variants_are_inside(self):
        self.assertTrue(ml.path_inside("/M/REF/x.jpg", "/m/ref"))
        self.assertTrue(ml.path_inside("/m/ref/x.jpg", "/M/REF"))
        self.assertTrue(ml.path_inside("/M/Ref", "/m/rEF"))

    def test_nfc_nfd_are_inside(self):
        self.assertTrue(ml.path_inside("/m/%s/x.jpg" % NFD_CAFE, "/m/%s" % NFC_CAFE))
        self.assertTrue(ml.path_inside("/m/%s/x.jpg" % NFC_CAFE, "/m/%s" % NFD_CAFE))

    def test_prefix_sibling_is_not_inside(self):
        self.assertFalse(ml.path_inside("/m/ref2/x.jpg", "/m/ref"))
        self.assertFalse(ml.path_inside("/m/refx", "/m/ref"))
        self.assertFalse(ml.path_inside("/other/x.jpg", "/m/ref"))

    def test_symlink_is_resolved(self):
        with tempfile.TemporaryDirectory(prefix="p11-inside-") as tmp:
            real = os.path.join(tmp, "real")
            os.makedirs(real)
            link = os.path.join(tmp, "link")
            try:
                os.symlink(real, link)
            except OSError:
                self.skipTest("cannot create symlinks here")
            self.assertTrue(ml.path_inside(os.path.join(link, "x.jpg"), real))
            self.assertTrue(ml.path_inside(os.path.join(real, "x.jpg"), link))


def _fake_stat_patch(mapping):
    """Patch ml.os.stat so each alias path in `mapping` stats its real target."""
    real_stat = os.stat
    targets = {os.path.normcase(os.path.abspath(k)): os.path.abspath(v)
               for k, v in mapping.items()}

    def fake_stat(path, *a, **kw):
        try:
            key = os.path.normcase(os.path.abspath(os.fspath(path)))
        except TypeError:
            key = None
        if key in targets:
            return real_stat(targets[key], *a, **kw)
        return real_stat(path, *a, **kw)

    return mock.patch.object(ml.os, "stat", side_effect=fake_stat)


class PathInsideIdentity(unittest.TestCase):
    """PATH-ALIAS #648: identity up the parent chain, fail-closed when unsure."""

    def test_unc_localhost_and_loopback_spellings_are_inside(self):
        # On Windows os.name/os.sep are already nt/backslash; on POSIX patch
        # them so the Windows admin-share canonicalization is exercised here.
        with mock.patch.object(ml.os, "name", "nt"), \
                mock.patch.object(ml.os, "sep", "\\"):
            self.assertTrue(ml.path_inside("\\\\localhost\\C$\\lib\\x.jpg", "C:\\lib"))
            self.assertTrue(ml.path_inside("\\\\127.0.0.1\\C$\\lib\\x.jpg", "C:\\lib"))
            self.assertTrue(ml.path_inside("C:\\lib\\x.jpg", "\\\\localhost\\C$\\lib"))
            self.assertTrue(ml.path_inside("\\\\localhost\\C$\\lib\\x.jpg",
                                           "\\\\127.0.0.1\\C$\\lib"))
            self.assertFalse(ml.path_inside("\\\\localhost\\C$\\other\\x.jpg", "C:\\lib"))

    def test_hostname_vs_ip_alias_resolves_by_directory_identity(self):
        with tempfile.TemporaryDirectory(prefix="p11-alias-") as tmp:
            real_lib = os.path.join(tmp, "real", "lib")
            os.makedirs(real_lib)
            keep = touch(os.path.join(real_lib, "x.jpg"))
            host_lib = os.path.join(tmp, "hostA", "lib")
            ip_lib = os.path.join(tmp, "192.0.2.10", "lib")
            other = os.path.join(tmp, "other")
            os.makedirs(other)
            mapping = {host_lib: real_lib, ip_lib: real_lib,
                       os.path.join(host_lib, "x.jpg"): keep,
                       os.path.join(ip_lib, "x.jpg"): keep}
            with _fake_stat_patch(mapping):
                self.assertTrue(ml.path_inside(os.path.join(host_lib, "x.jpg"), ip_lib))
                self.assertTrue(ml.path_inside(os.path.join(ip_lib, "x.jpg"), real_lib))
                self.assertTrue(ml.path_inside(os.path.join(real_lib, "x.jpg"), host_lib))
                self.assertTrue(ml.path_inside(os.path.join(host_lib, "x.jpg"), real_lib))
                self.assertFalse(ml.path_inside(os.path.join(host_lib, "x.jpg"), other))
                # --reference protection flows through the shared helper.
                self.assertTrue(dscan.is_reference(_unit(os.path.join(host_lib, "x.jpg")),
                                                   [real_lib]))
                self.assertTrue(dapply.is_under(os.path.join(host_lib, "x.jpg"), real_lib))

    def test_fail_closed_when_identity_lookup_is_unreadable(self):
        with tempfile.TemporaryDirectory(prefix="p11-failclosed-") as tmp:
            folder = os.path.join(tmp, "ref")
            other = os.path.join(tmp, "other")
            os.makedirs(folder)
            os.makedirs(other)
            touch(os.path.join(other, "x.jpg"))
            real_stat = os.stat
            other_key = os.path.normcase(os.path.abspath(other))

            def deny_stat(path, *a, **kw):
                try:
                    key = os.path.normcase(os.path.abspath(os.fspath(path)))
                except TypeError:
                    key = None
                if key == other_key:
                    raise PermissionError(13, "Permission denied")
                return real_stat(path, *a, **kw)

            with mock.patch.object(ml.os, "stat", side_effect=deny_stat):
                self.assertTrue(ml.path_inside(os.path.join(other, "x.jpg"), folder))

    def test_real_unrelated_folder_is_not_inside(self):
        with tempfile.TemporaryDirectory(prefix="p11-unrelated-") as tmp:
            ref = os.path.join(tmp, "ref")
            other = os.path.join(tmp, "other")
            os.makedirs(ref)
            os.makedirs(other)
            touch(os.path.join(other, "x.jpg"))
            self.assertFalse(ml.path_inside(os.path.join(other, "x.jpg"), ref))
            self.assertFalse(ml.path_inside(os.path.join(other, "missing.jpg"), ref))


class DedupWalkPhotosLibrary(unittest.TestCase):
    def test_uppercase_root_is_refused(self):
        with tempfile.TemporaryDirectory(prefix="p11-walk-") as tmp:
            lib = os.path.join(tmp, "Fotos.PHOTOSLIBRARY", "originals")
            touch(os.path.join(lib, "a.jpg"))
            with self.assertRaises(SystemExit):
                dscan.walk([lib])

    def test_mixedcase_root_is_refused(self):
        with tempfile.TemporaryDirectory(prefix="p11-walk-") as tmp:
            lib = os.path.join(tmp, "Y.PhotosLibrary")
            touch(os.path.join(lib, "a.jpg"))
            with self.assertRaises(SystemExit):
                dscan.walk([lib])

    def test_nested_mixedcase_package_is_pruned(self):
        with tempfile.TemporaryDirectory(prefix="p11-walk-") as tmp:
            nested = os.path.join(tmp, "lib", "X.PhotosLibrary", "originals")
            touch(os.path.join(nested, "a.jpg"))
            touch(os.path.join(tmp, "lib", "ok.jpg"))
            files, _skipped = dscan.walk([os.path.join(tmp, "lib")])
            listed = [p for _, p, _, _ in files]
            self.assertIn(os.path.join(tmp, "lib", "ok.jpg"), listed)
            self.assertFalse(any("PhotosLibrary" in p or "PHOTOSLIBRARY" in p
                                 for p in listed),
                             "nested *.photoslibrary (any case) must be pruned, got %r" % listed)

    def test_symlink_into_library_is_refused(self):
        with tempfile.TemporaryDirectory(prefix="p11-walk-") as tmp:
            lib = os.path.join(tmp, "lib", "X.photoslibrary", "originals")
            touch(os.path.join(lib, "a.jpg"))
            link = os.path.join(tmp, "harmless")
            try:
                os.symlink(os.path.dirname(lib), link)
            except OSError:
                self.skipTest("cannot create symlinks here")
            with self.assertRaises(SystemExit):
                dscan.walk([link])


def _unit(path):
    return {"path": path, "kind": "image", "w": 10, "h": 10, "pixels": 100,
            "bitdepth": 8, "transcoded": False, "codec": "", "filetype": "",
            "size": 100, "duration": 0.0, "live": [], "meta_score": 0,
            "sidecars": [], "dto": "", "sidecar_date": False,
            "sidecar_geo": False, "sidecar_people": False, "sidecar_score": 0}


class IsReference(unittest.TestCase):
    def test_case_variant_reference_is_protected(self):
        self.assertTrue(dscan.is_reference(_unit("/M/REF/x.jpg"), ["/m/ref"]))
        self.assertTrue(dscan.is_reference(_unit("/m/ref/x.jpg"), ["/M/REF"]))

    def test_nfd_variant_reference_is_protected(self):
        self.assertTrue(dscan.is_reference(_unit("/m/%s/x.jpg" % NFD_CAFE),
                                           ["/m/%s" % NFC_CAFE]))

    def test_symlink_variant_reference_is_protected(self):
        with tempfile.TemporaryDirectory(prefix="p11-ref-") as tmp:
            real = os.path.join(tmp, "real")
            os.makedirs(real)
            link = os.path.join(tmp, "link")
            try:
                os.symlink(real, link)
            except OSError:
                self.skipTest("cannot create symlinks here")
            self.assertTrue(dscan.is_reference(_unit(os.path.join(link, "x.jpg")), [real]))

    def test_prefix_sibling_is_not_reference(self):
        self.assertFalse(dscan.is_reference(_unit("/m/ref2/x.jpg"), ["/m/ref"]))

    def test_exact_reference_path_is_protected(self):
        self.assertTrue(dscan.is_reference(_unit("/m/ref"), ["/m/ref"]))


class ApplyIsUnder(unittest.TestCase):
    def test_case_variants(self):
        self.assertTrue(dapply.is_under("/M/REF/x.jpg", "/m/ref"))
        self.assertTrue(dapply.is_under("/m/ref/x.jpg", "/M/REF"))
        self.assertTrue(dapply.is_under("/M/REF", "/m/ref"))

    def test_nfd_variant(self):
        self.assertTrue(dapply.is_under("/m/%s/x.jpg" % NFD_CAFE, "/m/%s" % NFC_CAFE))

    def test_symlink_variant(self):
        with tempfile.TemporaryDirectory(prefix="p11-under-") as tmp:
            real = os.path.join(tmp, "real")
            os.makedirs(real)
            link = os.path.join(tmp, "link")
            try:
                os.symlink(real, link)
            except OSError:
                self.skipTest("cannot create symlinks here")
            self.assertTrue(dapply.is_under(os.path.join(link, "x.jpg"), real))

    def test_prefix_sibling_is_not_under(self):
        self.assertFalse(dapply.is_under("/m/ref2/x.jpg", "/m/ref"))
        self.assertFalse(dapply.is_under("/other/x.jpg", "/m/ref"))


class ScanOutGuard(unittest.TestCase):
    # DEDUP-SAFETY2 (P11): --out inside a scanned root is refused through the
    # shared ml.path_inside (realpath + NFC + casefold), not a case-sensitive
    # string prefix. The guard fires before any tool, so no fixtures needed.
    def test_case_variant_out_inside_root_is_refused(self):
        with tempfile.TemporaryDirectory(prefix="p11-out-") as tmp:
            lib = os.path.join(tmp, "lib")
            os.makedirs(lib)
            out = os.path.join(tmp, "LIB", "plan")
            r = subprocess.run(
                [sys.executable, "-I",
                 os.path.join(SCRIPTS, "scan.py"), lib,
                 "--out", out, "--min-age", "0", "--no-thumbs",
                 "--cache", os.path.join(tmp, "c.sqlite3")],
                capture_output=True, text=True)
            self.assertNotEqual(r.returncode, 0,
                                "scan with --out inside its root (case "
                                "variant) must be refused")
            self.assertIn("outside", r.stdout + r.stderr,
                          "the refusal must name the --out rule, got %r"
                          % (r.stdout + r.stderr,))
            self.assertFalse(os.path.exists(out),
                             "a refused --out must not be created")


class CrossRootNorm(unittest.TestCase):
    # NOTE: real temp dirs (not fake /lib/... absolute paths): norm_path_key
    # resolves symlinks in the existing prefix (/lib -> /usr/lib on merged-usr
    # systems), so both sides must exist for the comparison to be meaningful -
    # exactly like production, where plan roots and member paths are on disk.
    def test_case_variant_root_matches(self):
        with tempfile.TemporaryDirectory(prefix="p11-xrep-") as tmp:
            root = os.path.join(tmp, "icloud")
            os.makedirs(root)
            self.assertTrue(xrep.inside(os.path.join(tmp, "ICLOUD", "pic.jpg"), root))
            self.assertTrue(xrep.inside(os.path.join(root, "pic.jpg"),
                                        os.path.join(tmp, "iCloud")))

    def test_label_lookup_is_case_insensitive(self):
        with tempfile.TemporaryDirectory(prefix="p11-xrep-") as tmp:
            root = os.path.join(tmp, "iCloud")
            os.makedirs(root)
            # explicit label spelled differently from the member's root spelling
            labels = {xrep.norm(os.path.join(tmp, "icloud")): "icloud"}
            self.assertEqual(xrep.source_of(os.path.join(root, "pic.jpg"),
                                            os.path.join(tmp, "ICLOUD"),
                                            [root], labels), "icloud")

    def test_prefix_sibling_is_not_inside(self):
        with tempfile.TemporaryDirectory(prefix="p11-xrep-") as tmp:
            root = os.path.join(tmp, "icloud")
            os.makedirs(root)
            other = os.path.join(tmp, "icloud2")
            os.makedirs(other)
            self.assertFalse(xrep.inside(os.path.join(other, "pic.jpg"), root))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="p11-home-") as home:
        os.environ["HOME"] = home
        os.environ["XDG_CACHE_HOME"] = os.path.join(home, "cache")
        unittest.main(verbosity=1)
