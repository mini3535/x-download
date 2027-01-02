"""Exercise the repository installer without root, package downloads or system changes."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from deploy.linux import setup_server as setup

DOMAIN = 'video.example.org'


ORIGINAL_PORTS = setup.occupied_ports


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.temp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.site = self.temp / 'xd-invite.conf'
        self.le = self.temp / 'letsencrypt'
        self.hook = self.le / 'renewal-hooks/deploy/xd-invite'
        self.enterContext(patch.multiple(setup, SITE=self.site, ACME=self.temp / 'acme',
                                         LE=self.le, HOOK=self.hook))
        self.run_cmd = self.enterContext(patch.object(setup, 'run', return_value=Mock(returncode=0, stdout='')))
        self.messages = self.enterContext(patch.object(setup, 'message'))
        self.enterContext(patch.object(setup, 'shortcut', return_value='x'))
        self.enterContext(patch.object(setup.funnel, 'stop'))
        self.enterContext(patch.object(setup, 'occupied_ports', return_value=[]))

    def command(self, *args):
        with patch.object(sys, 'argv', ['install-server.sh', *args]):
            setup.main()

    def test_help_and_invalid_options_do_not_need_root(self):
        command = ['bash', str(setup.ROOT / 'install-server.sh')]
        result = subprocess.run([*command, '--help'], check=True, capture_output=True, text=True)
        self.assertIn('--local', result.stdout)
        self.assertIn('--upgrade', result.stdout)
        for args in (['--domain'], ['--domain', 'https://example.org'], ['--local', '--domain', DOMAIN],
                     ['--upgrade', '--local'], ['--domain', DOMAIN, '--upgrade'], ['--check', '--upgrade'],
                     ['--agree-tos'], ['--unsupported'], ['--email']):
            result = subprocess.run([*command, *args], capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)

    def test_only_dedicated_runtime_files_staged(self):
        files = setup.sources()
        self.assertIn('backend/invited.py', files)
        self.assertIn('backend/engines.py', files)
        self.assertIn('backend/templates/login.html', files)
        self.assertIn('backend/member_downloads.py', files)
        for asset in ('web/admin.html', 'web/assets/membership.css', 'web/assets/membership.js'):
            self.assertIn(asset, files)
        self.assertNotIn('backend/server.py', files)
        self.assertEqual(files['web/index.html'], setup.ROOT / 'web/index.html')
        self.assertNotIn('web/login.html', files)
        self.assertFalse(any(k.startswith(('config/', '.git', '.venv', 'download/', 'vendor/')) for k in files))
        stage = self.temp / 'staging'
        setup.prepare_files(stage, files)
        self.assertTrue(os.access(stage / 'install.sh', os.X_OK))
        self.assertEqual((stage / 'requirements.txt').read_bytes(), (setup.HERE / 'requirements.txt').read_bytes())
        self.assertTrue(all(' --hash=sha256:' in row for row in (stage / 'requirements.txt').read_text().splitlines()))
        service = (stage / 'xd-invite.service').read_text()
        self.assertIn('--workers 1', service)
        self.assertNotIn('MemoryHigh=', service)
        self.assertNotIn('MemoryMax=', service)
        self.assertIn('LimitFSIZE=infinity', service)
        self.assertNotIn('--limit-concurrency 32', service)
        for live_asset in ('backend/live_workspace.py', 'backend/live_ingest.py', 'backend/live_media.py',
                           'backend/live_store.py', 'backend/live_obs.py', 'web/assets/live-workspace.js',
                           'web/assets/live-workspace.css', 'scripts/install-mediamtx.py'):
            self.assertIn(live_asset, files)
        self.assertIn('--host 127.0.0.1', (stage / 'xd-invite.service').read_text())

    def test_read_only_check(self):
        with patch.object(setup, 'check_local_port') as port, patch.object(setup, 'missing', return_value=[]), \
                patch.object(setup, 'resolve_domain') as resolve, patch.object(setup, 'APP', self.temp / 'new'):
            self.command('--check', '--domain', DOMAIN)
            port.assert_called_once()
            resolve.assert_called_once_with(DOMAIN)
        self.run_cmd.assert_not_called()
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_hostname_normalization(self):
        self.assertEqual(setup.hostname(' Video.Example.ORG '), DOMAIN)
        for value in ('', 'localhost', '.org', '*.example.com', 'host:443', '-x.org', 'a..org',
                      'https://example.org', 'my.example.com/', '192.0.2.1', 'x' * 64 + '.com'):
            with self.subTest(value=value), self.assertRaises(setup.SetupError):
                setup.hostname(value)

    def test_user_must_consent_before_issuance(self):
        with patch('builtins.input', side_effect=['admin@example.org', '']), self.assertRaises(setup.SetupError):
            setup.certificate_consent(None, False)
        with self.assertRaises(setup.SetupError):
            setup.certificate_consent('missing-at-sign', True)
        self.assertEqual(setup.certificate_consent('admin@example.org', True), 'admin@example.org')
        self.run_cmd.assert_not_called()

    def test_certificate_reuse_and_incomplete_installation(self):
        live = self.le / 'live' / DOMAIN
        self.assertEqual(setup.certificate_mode(DOMAIN), 'issue')
        live.mkdir(parents=True)
        (live / 'fullchain.pem').touch()
        with self.assertRaises(setup.SetupError):
            setup.certificate_mode(DOMAIN)
        (live / 'privkey.pem').touch()
        self.assertEqual(setup.certificate_mode(DOMAIN), 'reuse')

    def test_existing_server_name_and_files_are_preserved(self):
        setup.check_site_available('# server_name video.example.org;\nserver_name other.example.org;', DOMAIN)
        for name in ('VIDEO.example.org', '"video.example.org"', '*.example.org', '.example.org', 'video.*'):
            with self.subTest(name=name), self.assertRaises(setup.SetupError):
                setup.check_site_available(f'server_name server.test\n {name};', DOMAIN)
        self.site.write_text('existing site')
        with self.assertRaises(setup.SetupError):
            setup.check_site_available('', DOMAIN)
        with self.assertRaises(FileExistsError):
            setup.write_exclusive(self.site, 'new content', 0o644)
        self.assertEqual(self.site.read_text(), 'existing site')
        self.site.unlink()
        self.site.symlink_to(self.temp / 'missing')
        with self.assertRaises(setup.SetupError):
            setup.check_site_available('', DOMAIN)

    def test_pip_uses_only_pinned_binary_packages_and_creates_manifest(self):
        actions = []
        def simulated(*args, **kwargs):
            actions.append(args)
            if 'download' in args:
                self.assertIn('--require-hashes', args)
                self.assertIn('--only-binary=:all:', args)
                self.assertIn('https://pypi.org/simple', args)
                wheels = kwargs['cwd'] / 'wheels'
                wheels.mkdir()
                (wheels / 'example.whl').write_bytes(b'test')
            if 'install.sh' in args:
                manifest = (kwargs['cwd'] / 'SHA256SUMS').read_text()
                self.assertIn('  wheels/example.whl\n', manifest)
                self.assertIn('  backend/invited.py\n', manifest)
                self.assertNotIn('  backend/server.py', manifest)
        tempdir = tempfile.TemporaryDirectory
        with patch.object(setup, 'run', side_effect=simulated), \
                patch.object(setup.tempfile, 'TemporaryDirectory', side_effect=lambda **kw: tempdir(dir=self.temp)):
            setup.install_application(setup.sources())
        self.assertEqual(actions[-1], ('bash', 'install.sh', '--install'))
        self.assertEqual(list(self.temp.iterdir()), [])

    def test_release_installer_uses_bundled_wheels_without_contacting_pypi(self):
        stage = self.temp / 'x-download-linux'
        setup.prepare_files(stage, setup.sources())
        (stage / 'SHA256SUMS').touch()
        with patch.object(setup, 'HERE', stage):
            files = setup.sources()
            self.assertEqual(files['web/index.html'], stage / 'web/index.html')
            with self.assertRaisesRegex(setup.SetupError, '依赖目录'):
                setup.install_application(files)
            self.run_cmd.assert_not_called()
            (stage / 'wheels').mkdir()
            setup.install_application(files)
            self.run_cmd.assert_called_once_with('bash', 'install.sh', '--install', cwd=stage)

    def test_http_configuration_and_renewal_scope(self):
        challenge = setup.http_config(DOMAIN, False, False)
        self.assertIn('/.well-known/acme-challenge/', challenge)
        self.assertNotIn('proxy_pass', challenge)
        self.assertNotIn('301', challenge)
        self.run_cmd.return_value.stdout = (setup.HERE / 'site.conf.in').read_text().replace('__DOMAIN__', DOMAIN)
        https = setup.tls_config(DOMAIN, True)
        self.assertIn('listen [::]:443 ssl;', https)
        self.assertIn('listen [::]:80;', https)
        self.assertIn('301 https://video.example.org$request_uri', https)
        self.assertIn('proxy_pass http://127.0.0.1:18113;', https)
        hook = setup.renew_script(DOMAIN)
        subprocess.run(['sh', '-n'], input=hook, text=True, check=True)
        self.assertIn('RENEWED_LINEAGE', hook)
        self.assertIn(str(self.le / 'live' / DOMAIN), hook)

    def test_inactive_web_server_port_collision(self):
        setup.occupied_ports.side_effect = ORIGINAL_PORTS
        with patch.object(setup.shutil, 'which', return_value=None), patch.object(setup.socket, 'socket') as sock:
            sock.return_value.__enter__.return_value.bind.side_effect = OSError('in use')
            with self.assertRaisesRegex(setup.SetupError, '80'):
                setup.preflight_web(DOMAIN)

    def test_local_first_install_skips_web_packages(self):
        with patch.object(setup.os, 'geteuid', return_value=0), patch.object(setup, 'installed_origin', return_value=None), \
                patch.object(setup, 'check_local_port'), patch.object(setup, 'install_application') as install, \
                patch.object(setup, 'dependencies') as deps, patch.object(setup, 'configure_site') as site, \
                patch('builtins.input', return_value='4'):
            self.command()
            install.assert_called_once()
            deps.assert_called_once_with(setup.BASE_PACKAGES)
            site.assert_not_called()

    def test_repeated_healthy_install_does_not_change_the_site(self):
        with patch.object(setup.os, 'geteuid', return_value=0), \
                patch.object(setup, 'installed_origin', return_value='https://' + DOMAIN), \
                patch.object(setup, 'up_to_date', return_value=True), patch.object(sys.stdout, 'isatty', return_value=False), \
                patch.object(setup, 'verify_route') as check, patch.object(setup, 'install_application') as install:
            self.command()
            check.assert_called_once_with(DOMAIN, 'https://' + DOMAIN, final=True)
            with self.assertRaises(setup.SetupError):
                self.command('--domain', 'other.example.org')
            with self.assertRaises(setup.SetupError):
                self.command('--local')
            install.assert_not_called()
        self.assertTrue(all(c.args in ((setup.MANAGE, 'check'), (setup.MANAGE, 'list')) for c in self.run_cmd.call_args_list))

    def test_upgrade_requires_healthy_existing_service_and_keeps_domain(self):
        with (patch.object(setup.os, 'geteuid', return_value=0), patch.object(sys.stdout, 'isatty', return_value=False),
              patch.object(setup, 'installed_origin', return_value=None) as origin,
              patch.object(setup, 'upgrade_application') as upgrade,
              patch.object(setup, 'configure_site') as configure):
            with self.assertRaisesRegex(setup.SetupError, '尚未安装'):
                self.command('--upgrade')
            upgrade.assert_not_called()
            origin.return_value = 'https://' + DOMAIN
            self.command('--upgrade')
            upgrade.assert_called_once_with(setup.sources())
            configure.assert_not_called()
        self.run_cmd.assert_called_once_with(setup.MANAGE, 'check', capture=True, check=False)

    def setup_upgrade(self):
        base = self.temp / 'app'
        paths = setup.sources()
        setup.prepare_files(base, paths)
        (base / '.venv/bin').mkdir(parents=True)
        (base / '.venv/bin/python').touch()
        self.enterContext(patch.multiple(setup, APP=base, MANAGE=base / 'manage.sh', UNIT=base / 'xd-invite.service'))
        return base, paths

    def stopped_service(self, **overrides):
        base, _ = self.setup_upgrade()
        self.enterContext(patch.object(setup.os, 'geteuid', return_value=0))
        self.enterContext(patch.object(setup, 'installed_origin', return_value=setup.LOCAL))
        self.terminal = self.enterContext(patch.object(sys.stdin, 'isatty', return_value=True))
        self.output = self.enterContext(patch.object(sys.stdout, 'isatty', return_value=True))
        self.probe = self.enterContext(patch.object(setup, 'check_listener'))
        self.upgrade = self.enterContext(patch.object(setup, 'upgrade_application'))
        self.sleep = self.enterContext(patch.object(setup.time, 'sleep'))
        self.prompt = self.enterContext(patch.object(setup, 'prompt', return_value=''))
        (base / 'backend/__init__.py').write_text('__version__ = "0.6.1"')
        self.state = dict(LoadState='loaded', ActiveState='inactive', SubState='dead', Result='success',
                          FragmentPath=str(setup.UNIT), NeedDaemonReload='no', DropInPaths='')
        self.state.update(overrides)
        self.ready_results = iter([1])
        self.start_result = 0

        def service(*args, **kwargs):
            if args == (setup.MANAGE, 'check'):
                return Mock(returncode=next(self.ready_results, 1))
            if args[:3] == ('systemctl', 'show', setup.UNIT.name):
                return Mock(returncode=0, stdout='\n'.join(f'{k}={v}' for k, v in self.state.items()))
            if args == ('systemctl', 'start', setup.UNIT.name):
                return Mock(returncode=self.start_result)
            self.fail(f'Unexpected command {args}')
        self.run_cmd.side_effect = service

    def test_stopped_wizard_waits_for_health_before_separate_upgrade_and_proxy_selection(self):
        self.stopped_service()
        self.ready_results = iter([1, 1, 0])
        self.prompt.side_effect = ['y', 'y', '1', DOMAIN, 'y']
        setup.occupied_ports.return_value = [80, 443]
        with patch.object(setup, 'configure_route', return_value='https://' + DOMAIN) as route, \
                patch.object(setup, 'show_access'):
            self.command()
        self.probe.assert_called_once_with()
        self.sleep.assert_called_once_with(1)
        self.assertEqual([c.args[:2] for c in self.run_cmd.call_args_list],
                         [(setup.MANAGE, 'check'), ('systemctl', 'show'), ('systemctl', 'start'),
                          (setup.MANAGE, 'check'), (setup.MANAGE, 'check')])
        self.upgrade.assert_called_once()
        route.assert_called_once_with('proxy', DOMAIN, setup.LOCAL)

    def test_stopped_wizard_defaults_to_no_and_leaves_files_and_service_alone(self):
        self.stopped_service()
        self.command()
        self.prompt.assert_called_once()
        self.assertIn('[y/N]', self.prompt.call_args.args[0])
        self.probe.assert_not_called()
        self.upgrade.assert_not_called()
        self.assertEqual(self.run_cmd.call_count, 2)

    def test_explicit_options_and_redirected_streams_never_start_stopped_service(self):
        self.stopped_service()
        for args in [('--upgrade',), ('--local',), ('--access',), ('--proxy', DOMAIN),
                     ('--domain', DOMAIN), ('--funnel',)]:
            with self.subTest(args=args), self.assertRaisesRegex(setup.SetupError, 'systemctl start'):
                self.command(*args)
        for stream in (self.terminal, self.output):
            stream.return_value = False
            with self.assertRaisesRegex(setup.SetupError, '已停止'):
                self.command()
            stream.return_value = True
        self.assertTrue(all(c.args[1] in ('check', 'show') for c in self.run_cmd.call_args_list))
        self.prompt.assert_not_called()
        self.upgrade.assert_not_called()

    def test_failed_or_modified_service_is_not_started(self):
        self.stopped_service()
        for name, value in [('LoadState', 'masked'), ('ActiveState', 'failed'), ('Result', 'exit-code'),
                            ('SubState', 'failed'), ('FragmentPath', '/other'), ('NeedDaemonReload', 'yes'),
                            ('DropInPaths', '/etc/systemd/system/xd-invite.service.d/local.conf')]:
            with self.subTest(name=name), patch.dict(self.state, {name: value}), self.assertRaises(setup.SetupError):
                self.command()
        setup.UNIT.write_text('changed')
        with self.assertRaisesRegex(setup.SetupError, '配置与安装包不一致'):
            self.command()
        self.prompt.assert_not_called()
        self.upgrade.assert_not_called()
        self.assertTrue(all(c.args[1] in ('check', 'show') for c in self.run_cmd.call_args_list))

    def test_port_in_use_or_start_failure_prevents_upgrade(self):
        self.stopped_service()
        self.prompt.return_value = 'y'
        self.probe.side_effect = setup.SetupError('18113')
        with self.assertRaisesRegex(setup.SetupError, '18113'):
            self.command()
        self.assertEqual(self.run_cmd.call_count, 2)
        self.probe.side_effect = None
        self.start_result = 1
        with self.assertRaisesRegex(setup.SetupError, 'journalctl'):
            self.command()
        self.assertEqual(self.run_cmd.call_args.args, ('systemctl', 'start', setup.UNIT.name))
        self.upgrade.assert_not_called()

    def test_unhealthy_worker_times_out_without_restarting_or_upgrading(self):
        self.stopped_service(ActiveState='active', SubState='running')
        with patch.object(setup.time, 'monotonic', side_effect=[0, 1, 26]), \
                self.assertRaisesRegex(setup.SetupError, 'journalctl'):
            self.command('--upgrade')
        self.sleep.assert_called_once()
        self.prompt.assert_not_called()
        self.upgrade.assert_not_called()
        self.assertTrue(all(c.args[1] in ('check', 'show') for c in self.run_cmd.call_args_list))

    def test_starting_worker_can_finish_startup_before_upgrade(self):
        self.stopped_service(ActiveState='activating', SubState='start')
        self.ready_results = iter([1, 1, 0])
        with patch.object(setup, 'show_access'):
            self.command('--upgrade')
        self.sleep.assert_called_once()
        self.prompt.assert_not_called()
        self.upgrade.assert_called_once()
        self.assertTrue(all(c.args[1] in ('check', 'show') for c in self.run_cmd.call_args_list))

    def test_upgrade_noop_incompatible_install_and_downgrade(self):
        base, paths = self.setup_upgrade()
        setup.upgrade_application(paths)
        for target in ('xd-invite.service', 'requirements.txt', 'backend/accounts.py'):
            with self.subTest(target=target):
                (base / target).write_text('changed')
                with self.assertRaisesRegex(setup.SetupError, '单独迁移'):
                    setup.upgrade_application(paths)
                (base / target).write_bytes(paths[target].read_bytes())
        (base / 'backend/__init__.py').write_text('__version__ = "999.0.0"')
        with self.assertRaisesRegex(setup.SetupError, '降级'):
            setup.upgrade_application(paths)
        self.run_cmd.assert_not_called()

    def test_upgrade_backup_survives_success(self):
        base, paths = self.setup_upgrade()
        (base / 'backend/__init__.py').write_text('# x-download backend')
        (base / 'web/index.html').write_text('old')
        setup.upgrade_application(paths)
        backup, = self.temp.glob('app.backup-*')
        self.assertEqual((backup / 'web/index.html').read_text(), 'old')
        self.assertEqual((base / 'web/index.html').read_bytes(), paths['web/index.html'].read_bytes())
        self.assertTrue((base / '.venv/bin/python').is_file())
        self.assertNotIn('install.sh', [p.name for p in base.iterdir()])
        first, stop, start, check = self.run_cmd.call_args_list
        self.assertEqual(first.args[:3], ('runuser', '-u', 'xd-invite'))
        self.assertEqual(stop.args, ('systemctl', 'stop', 'xd-invite.service'))
        self.assertEqual(start.args, ('systemctl', 'start', 'xd-invite.service'))
        self.assertEqual(check.args, (base / 'manage.sh', 'check'))

    def test_known_pre_membership_module_permits_in_place_upgrade(self):
        import hashlib

        base, paths = self.setup_upgrade()
        accounts = base / 'backend/accounts.py'
        previous = b'# previous version of the accounts module'
        accounts.write_bytes(previous)
        with patch.object(setup, 'PRE_MEMBERSHIP_ACCOUNTS_SHA256', hashlib.sha256(previous).hexdigest()):
            setup.upgrade_application(paths)
        self.assertEqual(accounts.read_bytes(), paths['backend/accounts.py'].read_bytes())
        backup, = self.temp.glob('app.backup-*')
        self.assertEqual((backup / 'backend/accounts.py').read_bytes(), previous)
        self.assertFalse(any(call.args[-1] == 'init-admin' for call in self.run_cmd.call_args_list))

    def test_upgrade_interrupt_restores_original_files_and_restarts(self):
        base, paths = self.setup_upgrade()
        (base / 'web/index.html').write_text('old')
        self.run_cmd.side_effect = [None, None, None, KeyboardInterrupt, None, None, Mock(returncode=0)]
        with self.assertRaises(KeyboardInterrupt):
            setup.upgrade_application(paths)
        self.assertEqual((base / 'web/index.html').read_text(), 'old')
        self.assertEqual(list(self.temp.iterdir()), [base])
        self.assertEqual(self.run_cmd.call_args_list[-1].args, (base / 'manage.sh', 'check'))

    def test_upgrade_failed_preflight_leaves_running_program_alone(self):
        base, paths = self.setup_upgrade()
        (base / 'web/index.html').write_text('old')
        self.run_cmd.side_effect = subprocess.CalledProcessError(1, ['runuser'])
        with self.assertRaises(subprocess.CalledProcessError):
            setup.upgrade_application(paths)
        self.assertEqual(self.run_cmd.call_count, 1)
        self.assertEqual((base / 'web/index.html').read_text(), 'old')
        self.assertEqual(list(self.temp.iterdir()), [base])

    def configure_mocks(self):
        self.enterContext(patch.object(setup, 'nginx_test', return_value=''))
        self.enterContext(patch.object(setup, 'reload_site'))
        self.enterContext(patch.object(setup, 'tls_config', return_value='https test'))
        self.issue = self.enterContext(patch.object(setup, 'issue_certificate'))
        self.ready = self.enterContext(patch.object(setup, 'check_https'))

    def test_challenge_failure_only_removes_our_site(self):
        self.configure_mocks()
        self.issue.side_effect = setup.SetupError('no certificate')
        with self.assertRaises(setup.SetupError):
            setup.configure_site(DOMAIN, False, 'admin@example.org')
        self.assertFalse(self.site.exists())
        self.assertFalse(self.hook.exists())
        self.ready.assert_not_called()
        self.assertFalse(any('origin' in c.args for c in self.run_cmd.call_args_list))

    def test_interrupted_https_returns_to_local_mode(self):
        self.configure_mocks()
        self.ready.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            setup.configure_site(DOMAIN, False, None)
        self.assertFalse(self.site.exists())
        self.run_cmd.assert_any_call(setup.MANAGE, 'origin', 'local', check=False)

    def test_concurrent_site_change_is_retained(self):
        self.configure_mocks()
        self.issue.side_effect = lambda *a: self.site.write_text('administrator edit')
        with self.assertRaises(setup.SetupError):
            setup.configure_site(DOMAIN, False, 'admin@example.org')
        self.assertEqual(self.site.read_text(), 'administrator edit')

    def test_managed_issuance_installs_reload_hook(self):
        self.configure_mocks()
        setup.configure_site(DOMAIN, False, 'admin@example.org')
        self.assertEqual(self.site.read_text(), 'https test')
        self.assertTrue(os.access(self.hook, os.X_OK))
        self.issue.assert_called_once_with(DOMAIN, 'admin@example.org')
        self.run_cmd.assert_any_call('systemctl', 'enable', '--now', 'certbot.timer')
        self.run_cmd.assert_any_call(setup.MANAGE, 'origin', DOMAIN)
