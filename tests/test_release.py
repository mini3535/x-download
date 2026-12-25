"""Check release assembly without downloading any binaries or using release credentials."""
import hashlib
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

from deploy.linux import build_package
from scripts import build_release as release


class LinuxPackageTests(unittest.TestCase):
    def test_offline_resolution_never_targets_the_host_python(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        wheel = root / 'sample.whl'
        wheel.write_bytes(b'sample')
        (root / 'requirements.txt').write_text(f'sample==1 --hash=sha256:{build_package.sha(wheel)}\n')
        destination = root / 'package/wheels'
        destination.parent.mkdir()
        with patch.object(build_package, 'HERE', root), patch.object(subprocess, 'run') as pip:
            build_package.resolve_wheels(root, destination, offline=True)
        self.assertEqual(pip.call_count, 6)
        for call in pip.call_args_list:
            args = call.args[0]
            self.assertIn('--dry-run', args)
            self.assertIn('--no-index', args)
            target = Path(args[args.index('--target') + 1])
            self.assertFalse(target.is_relative_to(destination.parent))
            self.assertFalse(target.exists())
        self.assertEqual((destination / wheel.name).read_bytes(), wheel.read_bytes())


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
