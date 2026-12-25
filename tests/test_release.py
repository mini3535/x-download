"""Check release assembly without downloading any binaries or using release credentials."""
import hashlib
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from scripts import build_release as release


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.work = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = self.work / 'release'
        self.commit = 'a' * 40
        self.head = self.enterContext(patch.object(subprocess, 'check_output', return_value=self.commit))
        self.run = self.enterContext(patch.object(subprocess, 'run', side_effect=self.fake_build))
        (self.work / 'windows-commit.txt').write_bytes((self.commit + '\r\n').encode())
        self.package(self.work / release.WINDOWS)

    @staticmethod
    def package(path):
        data = path.name.encode()
        path.write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        (path.parent / (path.name + '.sha256')).write_text(f'{digest}  {path.name}\n')

    def fake_build(self, args, cwd, check):
        self.assertTrue(check)
        if args[0] == 'git':
            self.assertEqual(args[-1], self.commit)
            with tarfile.open(args[-2], 'w') as archive:
                archive.add(release.ROOT / 'backend/__init__.py', arcname='backend/__init__.py')
            return
        self.assertTrue((cwd / 'backend/__init__.py').is_file())
        self.assertIn('--offline', args)
        if '--output-dir' in args:
            self.package(args[args.index('--output-dir') + 1] / release.LINUX)
        else:
            self.package(args[args.index('--output') + 1])

    def build(self):
        release.build(self.work, self.output, self.work, self.work, True)

    def test_only_packages_and_checksums_are_staged(self):
        self.build()
        names = (release.WINDOWS, release.LINUX, release.MACOS)
        self.assertEqual({p.name for p in self.output.iterdir()},
                         {n + suffix for n in names for suffix in ('', '.sha256')})
        with self.assertRaises(FileExistsError):
            self.build()

    def test_other_windows_revision_rejected_before_build(self):
        self.head.return_value = 'b' * 40
        with self.assertRaises(ValueError):
            self.build()
        self.run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_corrupt_installer_never_staged(self):
        (self.work / release.WINDOWS).write_bytes(b'truncated')
        with self.assertRaises(ValueError):
            self.build()
        self.run.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_head_changed_during_build(self):
        self.head.side_effect = [self.commit, 'b' * 40]
        with self.assertRaises(RuntimeError):
            self.build()
        self.assertFalse(self.output.exists())
