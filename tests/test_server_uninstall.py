"""Uninstall safety checks. Every simulated installation is a private temp tree."""
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import call, Mock, mock_open, patch

from deploy.linux import funnel, setup_server as setup, uninstall as remove


class LauncherTests(unittest.TestCase):
    script = setup.ROOT / 'uninstall.sh'

    def test_download_pins_the_tested_source_and_never_bootstraps_the_app(self):
        text = self.script.read_text()
        self.assertRegex(text, r'(?m)^    revision=[0-9a-f]{40}$')
        source = Path(remove.__file__).read_bytes()
        self.assertEqual(source, source.rstrip(b'\n') + b'\n')
        self.assertIn('digest=' + remove.digest(source), text)
        self.assertIn('mini3535/x-download/$revision/deploy/linux/uninstall.py', text)
        self.assertLess(text.index('sha256sum'), text.index('/usr/bin/python3 -I -B -'))
        self.assertNotIn('get.sh', text)
        self.assertNotIn('tar.gz', text)
        self.assertNotIn('rm -rf', text)

    def test_help_and_bad_flags_do_not_download_or_require_root(self):
        subprocess.run(['bash', '-n', self.script], check=True)
        for args in (['--help'], ['--yes'], ['--check', '--yes'], ['/opt'], ['--force']):
            result = subprocess.run(['bash', self.script, *args], capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode == 0, args == ['--help'])
            self.assertIn('--check', result.stdout + result.stderr)
        result = subprocess.run(['bash', self.script], input='DELETE\n', capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SSH', result.stderr)

    def test_github_guides_use_the_standalone_entrypoint(self):
        command = 'curl -fsSL --retry 3 https://raw.githubusercontent.com/mini3535/x-download/main/uninstall.sh | bash'
        for folder in (setup.ROOT, setup.HERE):
            guide = (folder / 'README.md').read_text()
            self.assertIn('[卸载与清理](#uninstall)', guide)
            section = guide.split('<a id="uninstall"></a>', 1)[1]
            self.assertIn('## 卸载与清理', section)
            self.assertIn('DELETE', section)
            self.assertIn(command, section.splitlines())
            if folder == setup.HERE:
                self.assertIn(command + ' -s -- --check', section.splitlines())


class UninstallTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        paths = ('APP', 'UNIT', 'BIN', 'DATA', 'CACHE', 'TLS', 'CONF', 'FUNNEL', 'FUNNEL_BIN',
                 'FUNNEL_STATE', 'FUNNEL_RUN', 'PRIVATE_STATE', 'SITE', 'ACME', 'HOOK', 'LOCK')
        self.enterContext(patch.multiple(remove, **{key: self.root / getattr(remove, key).relative_to('/')
                                                     for key in paths}))
        self.enterContext(patch.object(remove, 'verify_account', return_value=(os.getuid(), os.getgid())))
        self.enterContext(patch.object(remove, 'reject_mounts'))
        self.run = self.enterContext(patch.object(remove, 'run'))
        self.run.side_effect = lambda *args: {
            'FragmentPath': str(remove.UNIT.parent / args[2]), 'DropInPaths': '', 'NeedDaemonReload': 'no',
            'LoadState': 'not-found', 'ActiveState': 'inactive',
        }[args[4]] if args[:2] == ('systemctl', 'show') else ''
        # Real temp files belong to the test process, never require root in CI.
        regular = remove.regular
        self.enterContext(patch.object(remove, 'regular', side_effect=lambda p, **kw:
                                       regular(p, directory=kw.get('directory', False), owner=os.getuid())))
        for folder in (remove.UNIT.parent, remove.CONF, remove.DATA, remove.CACHE, remove.BIN, remove.TLS,
                       remove.APP / 'backend'):
            folder.mkdir(parents=True, mode=0o700)
        shutil.copyfile(setup.HERE / 'xd-invite.service', remove.UNIT)
        shutil.copyfile(setup.ROOT / 'backend/invited.py', remove.APP / 'backend/invited.py')
        shutil.copyfile(setup.HERE / 'manage.sh', remove.APP / 'manage.sh')
        self.env = remove.CONF / 'site.env'
        self.env.write_text('XDOWNLOAD_ORIGIN=https://video.example.test:9443\nXDOWNLOAD_WECHAT_PUBLIC=0\n')
        self.start = remove.inspect_install()

    def test_manifest_matches_unit_and_dedicated_funnel(self):
        self.assertEqual(self.start.units, (remove.UNIT,))
        self.assertEqual(self.start.address, 'https://video.example.test:9443')
        self.assertEqual(remove.digest(funnel.SERVICE.encode()), remove.FUNNEL_HASH)
        self.assertEqual(remove.FUNNEL_BIN.name, funnel.VERSION)
        self.assertNotIn(remove.APP.parent, self.start.paths)
        self.assertNotIn(remove.BIN, self.start.paths)
        self.assertTrue(all(p.is_relative_to(self.root) for p in self.start.paths))

    def test_only_exact_management_links_and_verified_upgrades(self):
        old = remove.APP.with_name('xd-invite.backup-20260101-130000-abcdef')
        shutil.copytree(remove.APP, old)
        other = old.with_name('xd-invite.backup-20260101-130000-aaaaaa')
        other.mkdir()
        link = remove.BIN / 'xd'
        link.symlink_to(remove.APP / 'manage.sh')
        (remove.BIN / 'x').write_text('unrelated')
        (remove.BIN / 'xdl').symlink_to('something-else')
        keep = self.root / 'do-not-delete'
        keep.write_text('safe')
        (remove.CACHE / 'outside').symlink_to(keep)
        plan = remove.inspect_install()
        self.assertEqual(plan.links, (link,))
        self.assertIn(old, plan.folders)
        self.assertNotIn(other, plan.folders)
        with patch.object(remove.grp, 'getgrnam', side_effect=KeyError):
            remove.purge(plan)
        self.assertTrue(other.exists())
        self.assertEqual(keep.read_text(), 'safe')
        self.assertTrue((remove.BIN / 'xdl').is_symlink())
        self.assertEqual((remove.BIN / 'x').read_text(), 'unrelated')
        self.assertFalse(any(os.path.lexists(p) for p in plan.paths))
        self.assertIn(call('userdel', remove.NAME), self.run.mock_calls)
        self.assertNotIn('nginx', str(self.run.mock_calls))

    def test_changed_service_and_overrides_are_refused(self):
        for key in ('FragmentPath', 'DropInPaths', 'NeedDaemonReload'):
            def override(unit, field):
                return 'changed' if field == key else {'FragmentPath': str(unit), 'DropInPaths': '',
                                                       'NeedDaemonReload': 'no'}[field]
            with patch.object(remove, 'prop', override), self.assertRaises(remove.CleanupError):
                remove.inspect_install()
        remove.UNIT.write_text('[Service]\nExecStart=/bin/true\n')
        with self.assertRaises(remove.CleanupError):
            remove.inspect_install()

    def test_certificate_tasks_only_removed_when_both_match_the_distribution(self):
        timer, service = (remove.UNIT.with_name(name) for name in remove.MAINTENANCE)
        for path in (timer, service):
            shutil.copyfile(setup.HERE / path.name, path)
        plan = remove.inspect_install()
        self.assertEqual(plan.units, (timer, service, remove.UNIT))
        service.write_text('different service')
        with self.assertRaises(remove.CleanupError):
            remove.purge(plan)
        self.assertTrue(timer.is_file())
        self.assertNotIn('disable', str(self.run.mock_calls))
        shutil.copyfile(setup.HERE / service.name, service)
        with patch.object(remove.grp, 'getgrnam', side_effect=KeyError):
            remove.purge(plan)
        self.assertFalse(timer.exists() or service.exists())
        self.assertIn(call('systemctl', 'clean', '--what=state', timer.name), self.run.mock_calls)

    def test_custom_loopback_port_must_match_service_and_generated_site(self):
        domain = 'download.example.test'
        self.env.write_text('XDOWNLOAD_ORIGIN=https://' + domain + '\nXDOWNLOAD_LOCAL_PORT=18116\n')
        with self.assertRaises(remove.CleanupError):
            remove.inspect_install()
        remove.UNIT.write_text(remove.UNIT.read_text().replace('--port 18113 ', '--port 18116 '))
        template = (setup.HERE / 'site.conf.in').read_text().replace('__DOMAIN__', domain)
        remove.SITE.parent.mkdir(parents=True)
        with patch.object(setup, 'run', return_value=Mock(stdout=template.replace(':18113;', ':18116;'))):
            remove.SITE.write_text(setup.tls_config(domain, False))
        self.assertEqual(dict(remove.inspect_install().web), {remove.SITE: domain})
        original = remove.SITE.read_text()
        for other in (18117, 18113):
            remove.SITE.write_text(original.replace(':18116;', f':{other};'))
            with self.assertRaises(remove.CleanupError):
                remove.inspect_install()

    def test_changed_directory_or_installation_after_preview_aborts_before_stop(self):
        remove.DATA.rename(self.root / 'other')
        remove.DATA.mkdir(mode=0o700)
        with self.assertRaises(remove.CleanupError):
            remove.purge(self.start)
        self.assertNotIn('disable', str(self.run.mock_calls))
        self.assertTrue(remove.UNIT.exists())

    def test_no_symlinked_directories_or_malformed_site(self):
        for path in (remove.DATA, remove.CONF, remove.TLS, remove.APP):
            other = self.root / 'redirect'
            path.rename(other)
            path.symlink_to(other)
            with self.assertRaises(remove.CleanupError):
                remove.inspect_install()
            path.unlink()
            other.rename(path)
        self.env.write_text('XDOWNLOAD_ORIGIN=https://user:password@example.test/login\n')
        with self.assertRaises(remove.CleanupError) as exc:
            remove.inspect_install()
        self.assertNotIn('password', str(exc.exception))

    def test_generated_sites_and_hooks_match_the_real_installer(self):
        domain = 'download.example.test'
        template = (setup.HERE / 'site.conf.in').read_text().replace('__DOMAIN__', domain)
        remove.SITE.parent.mkdir(parents=True)
        remove.HOOK.parent.mkdir(parents=True)
        remove.HOOK.write_text(setup.renew_script(domain))
        for ipv6 in (False, True):
            with patch.object(setup, 'run', return_value=Mock(stdout=template)):
                remove.SITE.write_text(setup.tls_config(domain, ipv6))
            plan = remove.inspect_install()
            self.assertEqual(dict(plan.web), {remove.SITE: domain, remove.HOOK: domain})
            for file in (remove.SITE, remove.HOOK):
                original = file.read_bytes()
                file.write_bytes(original + b'# unrelated\n')
                with self.assertRaises(remove.CleanupError):
                    remove.inspect_install()
                file.write_bytes(original)

    def test_previous_32k_upload_limit_sites_still_match(self):
        domain = 'download.example.test'
        old = (setup.HERE / 'site.conf.in').read_text().replace('__DOMAIN__', domain)
        old = old.replace('client_max_body_size 2m;', 'client_max_body_size 32k;')
        old = old.replace('        proxy_request_buffering off;\n', '')
        remove.SITE.parent.mkdir(parents=True)
        with patch.object(setup, 'run', return_value=Mock(stdout=old)):
            for ipv6 in (False, True):
                remove.SITE.write_text(setup.tls_config(domain, ipv6))
                self.assertEqual(remove.generated_web_file(remove.SITE), domain)
                remove.SITE.write_text(remove.SITE.read_text().replace('32k;', '3m;'))
                with self.assertRaises(remove.CleanupError):
                    remove.generated_web_file(remove.SITE)

    def test_nginx_test_failure_restores_site(self):
        remove.SITE.parent.mkdir(parents=True)
        remove.SITE.write_text('prior contents')
        self.run.side_effect = ['active', '', subprocess.CalledProcessError(1, 'nginx')]
        with self.assertRaises(subprocess.CalledProcessError):
            remove.remove_site()
        self.assertEqual(remove.SITE.read_text(), 'prior contents')
        self.assertNotIn('reload', str(self.run.mock_calls))

    def test_refuse_unknown_funnel_unit(self):
        remove.FUNNEL.write_text('[Unit]\nDescription=other service')
        with self.assertRaises(remove.CleanupError):
            remove.inspect_install()

    def test_report_leftovers_even_if_service_stopped(self):
        with patch.object(remove, 'remaining', return_value=[remove.CACHE]), self.assertRaisesRegex(
                remove.CleanupError, '人工核对'):
            remove.verify_removed(self.start)


class ConfirmTests(unittest.TestCase):
    def test_exact_confirmation_must_come_from_terminal(self):
        for answer in ('', '\n', 'YES\n', 'delete\n', ' DELETE\n', 'DELETE \n', 'DELETE', 'DELETE\n'):
            with (self.subTest(answer=answer), patch('sys.stdin', io.StringIO('DELETE\n')),
                  patch('sys.stdout', Mock(isatty=lambda: True)), patch('builtins.open', mock_open(read_data=answer)) as op):
                self.assertEqual(remove.confirm(), answer == 'DELETE\n')
                op.assert_called_once_with('/dev/tty', 'r', encoding='utf-8')
        with patch('sys.stdout', io.StringIO()), self.assertRaises(remove.CleanupError):
            remove.confirm()

    def test_nested_mount_and_bind_mount_at_root_are_refused(self):
        for mount in ('/opt/xd-invite', '/opt/xd-invite/child'):
            table = f'1 2 3:4 / {mount} rw - ext4 /dev/loop0 rw\n'
            with patch.object(Path, 'read_text', return_value=table):
                with self.assertRaises(remove.CleanupError):
                    remove.reject_mounts([remove.APP])
                remove.reject_mounts([Path('/opt/xd')])

    def test_never_remove_shared_or_interactive_account(self):
        user = SimpleNamespace(pw_name=remove.NAME, pw_uid=987, pw_gid=987,
                               pw_dir=str(remove.DATA), pw_shell='/usr/sbin/nologin')
        group = SimpleNamespace(gr_name=remove.NAME, gr_gid=987, gr_mem=[])
        other = SimpleNamespace(pw_name='other', pw_uid=1234, pw_gid=987)
        with (patch.object(remove.pwd, 'getpwnam', return_value=user),
              patch.object(remove.grp, 'getgrnam', return_value=group),
              patch.object(remove.pwd, 'getpwall', return_value=[user, other])):
            with self.assertRaises(remove.CleanupError):
                remove.verify_account()
            user.pw_shell = '/bin/bash'
            with self.assertRaises(remove.CleanupError):
                remove.verify_account()
