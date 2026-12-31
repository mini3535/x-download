"""No external DNS, CA requests, credentials, root permissions or live services."""
from contextlib import nullcontext, redirect_stdout
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from backend.accounts import public_origin
from deploy.linux import access, certificates as certs, direct, setup_server as setup, uninstall


ADDRESS = 'video.example.test:18443'
DOMAIN = ADDRESS.split(':')[0]
ORIGIN = 'https://' + ADDRESS


class AccessConfigurationTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.folder / 'site.env'
        self.enterContext(patch.object(setup, 'CONFIG', self.config))
        self.enterContext(redirect_stdout(io.StringIO()))

    def test_runtime_is_complete_and_system_unit_is_not_an_app_file(self):
        payload = setup.payload_files(setup.sources())
        installer = (setup.HERE / 'install.sh').read_text()
        for name in ('access.py', 'certificates.py', certs.SERVICE, certs.TIMER):
            self.assertIn(name, payload)
            self.assertIn(name, installer)
        self.assertNotIn('xd-invite.service', payload)
        self.assertNotIn('install.sh', payload)
        for name in (certs.SERVICE, certs.TIMER):
            self.assertEqual(certs.digest(setup.HERE / name), uninstall.MAINTENANCE[name])

    def test_local_port_conflict_suggestion_and_generated_unit(self):
        self.addCleanup(setup.set_backend_port, 18113)
        self.config.write_text('XDOWNLOAD_LOCAL_PORT=18117\n')
        setup.set_backend_port(setup.configured_port())
        self.assertEqual(setup.LOCAL, 'http://127.0.0.1:18117')
        self.assertEqual(setup.funnel.TARGET, setup.LOCAL)
        self.assertIn(b'--port 18117 ', setup.service_bytes(setup.HERE / 'xd-invite.service'))
        with self.assertRaises(direct.DirectError):
            direct.port_number('18117')
        with patch.object(access, 'available', side_effect=[False, True]):
            self.assertEqual(access.suggest(18116), 18118)
        self.config.write_text('XDOWNLOAD_LOCAL_PORT=18117\nXDOWNLOAD_LOCAL_PORT=18118\n')
        with self.assertRaises(setup.SetupError):
            setup.configured_port()

    def test_process_metadata_is_optional_for_port_advice(self):
        with (patch.object(access.shutil, 'which', return_value='/usr/bin/ss'),
              patch.object(access.subprocess, 'run', side_effect=subprocess.TimeoutExpired('ss', 5)),
              patch.object(access, 'available', return_value=True)):
            self.assertIn('DNS 验证', access.environment([80, 443], False))

    def test_custom_proxy_is_distinct_from_direct(self):
        self.config.write_text(f'XDOWNLOAD_ORIGIN={ORIGIN}\n')
        self.assertEqual(setup.route_kind(ORIGIN), 'proxy')
        with patch.object(setup, 'run') as run:
            setup.switch_origin('proxy', ADDRESS)
            run.assert_called_once_with(setup.MANAGE, 'proxy-origin', ADDRESS)
        self.config.write_text(f'XDOWNLOAD_ORIGIN={ORIGIN}\nXDOWNLOAD_DIRECT_HTTPS=1\n')
        self.assertEqual(setup.route_kind(ORIGIN), 'direct')
        self.assertEqual(access.proxy_address('https://VIDEO.example.test:443/'), DOMAIN)
        for invalid in ('x.test:0', 'x.test:80', 'x.test:65536', 'x.test:-1', 'x.test:9999/path',
                        '127.0.0.1:18113', 'x.test:19443\nfoo', 'u:p@x.test', 'http://x.test'):
            with self.subTest(invalid=invalid), self.assertRaises(direct.DirectError):
                access.proxy_address(invalid)
        example = access.proxy_guide(ADDRESS, 'http://127.0.0.1:18116')
        for part in ('listen 18443 ssl;', 'Host $http_host;', 'reverse_proxy http://127.0.0.1:18116',
                     'proxy_pass http://127.0.0.1:18116;', 'respond /readyz 404', '宝塔'):
            self.assertIn(part, example)
        self.assertNotIn('18113', example)

    def test_http_requires_explicit_bind_and_exact_confirmation(self):
        origin = 'http://192.168.10.20:18115'
        with patch.dict(os.environ, XDOWNLOAD_ORIGIN=origin, XDOWNLOAD_HTTP_BIND=''), self.assertRaises(ValueError):
            public_origin()
        with patch.dict(os.environ, XDOWNLOAD_ORIGIN=origin, XDOWNLOAD_HTTP_BIND='192.168.10.20'):
            self.assertEqual(public_origin(), origin)
        for bind in ('127.0.0.1', 'not-an-ip', '::1', '0.0.0.0\nBAD=1', '224.0.0.1', '169.254.0.1'):
            with self.subTest(bind=bind), self.assertRaises(direct.DirectError):
                direct.http_target('192.168.10.20:18115@' + bind)
        with patch.object(setup, 'prompt', return_value=''):
            self.assertEqual(setup.choose_http(), ('local', None))
        with patch.object(access, 'available', return_value=True):
            for response in ('', 'YES', 'y', 'http', 'HTTP'):
                with patch.object(setup, 'prompt', side_effect=['0.0.0.0', 'video.example.test', '18115', response]):
                    selected = setup.choose_http()
                    self.assertEqual(selected, ('http', 'video.example.test:18115@0.0.0.0') if response == 'HTTP' else None)

    def test_backup_does_not_include_unrelated_settings(self):
        self.config.write_text('XDOWNLOAD_WECHAT_PUBLIC=1\nLOCAL_SETTING=private\n')
        setup.remember_route(('direct', ADDRESS), setup.LOCAL)
        path = self.config.with_name('access.previous')
        self.assertEqual(path.read_text(), 'direct ' + ADDRESS + '\n')
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        setup.remember_route(('local', 'local'), setup.LOCAL)
        self.assertEqual(path.read_text(), 'direct ' + ADDRESS + '\n')
        self.assertNotIn('private', path.read_text())

    def test_failed_switch_to_custom_proxy_restores_http_binding(self):
        current = 'http://192.168.10.20:18115'
        self.config.write_text(f'XDOWNLOAD_ORIGIN={current}\nXDOWNLOAD_HTTP_BIND=192.168.10.20\n')
        with (patch.object(setup, 'run', return_value=Mock(returncode=0)) as run,
              patch.object(setup, 'verify_route', side_effect=[None, setup.SetupError('failed')]),
              self.assertRaises(setup.SetupError)):
            setup.configure_route('proxy', ADDRESS, current)
        run.assert_called_with(setup.MANAGE, 'http-origin', '192.168.10.20:18115@192.168.10.20', check=False)


class CertificateTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(certs, 'STATE', self.root / 'certificates'))
        self.enterContext(patch.object(certs, 'UNITS', self.root))
        self.enterContext(patch.object(direct, 'TLS_ROOT', self.root / 'tls'))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        self.profile = {'method': 'http', 'email': 'sample@example.test', 'enabled': True, 'credentials': {}}

    def test_busy_ports_never_attempt_acme_and_dns_credentials_stay_private(self):
        consent = Mock(return_value='verify@example.test')
        with patch.object(sys.stdin, 'isatty', return_value=True), patch.object(certs.getpass, 'getpass', return_value='fixture-value'):
            for i, (provider, (_, names)) in enumerate(certs.PROVIDERS.items(), 1):
                values = certs.prompt_profile(ADDRESS, Mock(side_effect=['1', '2', '', str(i)]), consent, [80, 443])
                self.assertEqual(values['method'], provider)
                self.assertEqual(set(values['credentials']), set(names))
        self.assertNotIn('fixture-value', self.output.getvalue())
        self.assertEqual(consent.call_count, 4)
        self.assertIsNone(certs.prompt_profile(ADDRESS, Mock(return_value='0'), consent, []))
        with self.assertRaises(certs.CertificateError):
            certs.prompt_profile('192.0.2.1:8443', Mock(), consent, [])
        self.assertEqual(consent.call_count, 4)

    def test_only_allowlisted_credential_names_pass_to_selected_provider(self):
        secure = self.enterContext(patch.object(certs, 'secure_dir', side_effect=lambda p: p))
        self.enterContext(patch.object(certs, 'client', return_value=self.root / 'lego'))
        folder = certs.STATE / DOMAIN / 'certificates'
        folder.mkdir(parents=True)
        run = self.enterContext(patch.object(certs.subprocess, 'run', return_value=Mock(returncode=0)))
        for provider, (_, names) in certs.PROVIDERS.items():
            credentials = {name: 'fixture-value' for name in names}
            credentials['EXTRA'] = 'ignored'
            profile = {**self.profile, 'method': provider, 'credentials': credentials}
            for suffix in ('.crt', '.key'):
                (folder / (DOMAIN + suffix)).unlink(missing_ok=True)
            def issue(*args, **kwargs):
                for suffix in ('.crt', '.key'):
                    (folder / (DOMAIN + suffix)).touch()
                return Mock(returncode=0)
            run.side_effect = issue
            certs.obtain(ADDRESS, profile)
            args = run.call_args.args[0]
            self.assertEqual(args[-3:], ['--dns', provider, 'run'])
            self.assertNotIn('fixture-value', str(args))
            self.assertNotIn(profile['email'], str(args))
            self.assertNotIn('EXTRA', run.call_args.kwargs['env'])
            for name in names:
                self.assertEqual(run.call_args.kwargs['env'][name], 'fixture-value')
            certs.obtain(ADDRESS, profile)
            self.assertIn('--dynamic', run.call_args.args[0])
            self.assertNotIn('--ari-disable', run.call_args.args[0])
            self.assertTrue(run.call_args.kwargs['capture_output'])
        secure.assert_called()

    def test_client_rejects_unverified_archive_before_extraction(self):
        self.enterContext(patch.object(certs, 'secure_dir', return_value=self.root))
        self.enterContext(patch.object(certs.platform, 'machine', return_value='aarch64'))
        self.enterContext(patch.object(certs, 'STATE', self.root))
        def fake_download(args, **kwargs):
            Path(args[-1]).write_bytes(b'not a release')
        with (patch.object(subprocess, 'run', side_effect=fake_download), patch.object(certs.tarfile, 'open') as extract,
              self.assertRaisesRegex(certs.CertificateError, '校验失败')):
            certs.client()
        extract.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_different_timer_is_never_overwritten(self):
        timer = self.root / certs.TIMER
        timer.write_text('unrelated')
        with patch.object(certs, 'system', return_value=False), self.assertRaises(certs.CertificateError):
            certs.install_timer()
        self.assertEqual(timer.read_text(), 'unrelated')
        self.assertFalse((self.root / certs.SERVICE).exists())

    def test_failed_deployment_rolls_back_saved_profile(self):
        old = {**self.profile, 'method': 'tls'}
        with (patch.object(certs, 'read_profile', return_value=old), patch.object(certs, 'save_profile') as save,
              patch.object(certs, 'obtain', return_value=('cert', 'key')) as obtain, patch.object(certs, 'install_timer'),
              patch.object(direct, 'replace_pair', return_value=nullcontext(True)), self.assertRaises(RuntimeError)):
            with certs.provision(ADDRESS, self.profile):
                raise RuntimeError('bad route')
        obtain.assert_called_once_with(ADDRESS, self.profile, force=True)
        save.assert_called_with(ADDRESS, old)

    def test_import_rejects_managed_sources_and_cannot_force_an_acme_request(self):
        key = self.root / 'managed.pem'
        key.touch()
        with self.assertRaisesRegex(certs.CertificateError, '目录以外'):
            certs.protected_source(key)
        with patch.object(certs, 'client') as client, self.assertRaisesRegex(certs.CertificateError, '原签发工具'):
            certs.obtain(ADDRESS, {'method': 'files'}, force=True)
        client.assert_not_called()

    def test_certificate_expiry_overrides_backoff_once_and_retries_remain_bounded(self):
        self.profile.update(next=500, notify=True)
        with (patch.object(certs, 'read_profile', return_value=self.profile), patch.object(certs, 'save_profile'),
              patch.object(certs, 'system', return_value=False), patch.object(certs.time, 'time', return_value=100),
              patch.object(certs, 'alert') as alert, patch.object(direct, 'details', return_value=('issuer', 0)),
              patch.object(certs, 'obtain', side_effect=certs.CertificateError('network unavailable')) as obtain):
            with self.assertRaises(certs.CertificateError):
                certs.maintain(ADDRESS, scheduled=True)
            certs.maintain(ADDRESS, scheduled=True)
            self.assertEqual(self.profile['next'], 3700)
            self.assertEqual(self.profile['expired_since'], 100)
            self.assertIn('已过期', alert.call_args.args[1])
            obtain.assert_called_once()

    def test_failed_notice_does_not_interrupt_maintenance(self):
        with (patch.object(certs.shutil, 'which', return_value='/usr/bin/wall'),
              patch.object(certs.subprocess, 'run', side_effect=subprocess.TimeoutExpired('wall', 10))):
            certs.alert({'notify': True}, '测试提醒')
        self.assertIn('终端提醒发送失败', self.output.getvalue())

    def test_retry_backoff_capped_no_plaintext_fallback_and_no_secret_logging(self):
        self.profile['credentials'] = {'DEMO': 'private-fixture'}
        with (patch.object(certs, 'read_profile', return_value=self.profile), patch.object(certs, 'save_profile'),
              patch.object(certs, 'system', return_value=False), patch.object(certs.time, 'time', return_value=100),
              patch.object(certs, 'obtain', side_effect=certs.CertificateError('retry')) as obtain,
              patch.object(direct, 'replace_pair') as replace):
            for delay in (1, 2, 4, 8, 12, 12):
                with self.assertRaises(certs.CertificateError):
                    certs.maintain(ADDRESS)
                self.assertEqual(self.profile['next'], 100 + delay * 3600)
            self.profile['enabled'] = False
            certs.maintain(ADDRESS, scheduled=True)
            self.assertEqual(obtain.call_count, 6)
            replace.assert_not_called()
        self.assertNotIn('private-fixture', self.output.getvalue())
        self.assertIn('连续 6 次', self.output.getvalue())

    def test_hot_reload_failure_restores_previous_pair(self):
        events = []
        from contextlib import contextmanager
        @contextmanager
        def replace(*args, **kwargs):
            try:
                events.append('apply')
                yield True
            except certs.CertificateError:
                events.append('restore')
                raise
        with (patch.object(certs, 'read_profile', return_value=self.profile), patch.object(certs, 'save_profile'),
              patch.object(certs, 'system', return_value=True), patch.object(certs, 'obtain', return_value=('cert', 'key')),
              patch.object(direct, 'replace_pair', side_effect=replace),
              patch.object(certs, 'wait_for_tls', side_effect=[certs.CertificateError('check failed'), None]) as check,
              self.assertRaises(certs.CertificateError)):
            certs.maintain(ADDRESS)
        self.assertEqual(events, ['apply', 'restore'])
        self.assertEqual(check.call_count, 2)

    def test_not_due_is_quiet_and_no_egress(self):
        with (patch.object(certs, 'read_profile', return_value={**self.profile, 'next': 500}),
              patch.object(certs.time, 'time', return_value=100), patch.object(certs, 'obtain') as obtain):
            certs.maintain(ADDRESS, scheduled=True)
        obtain.assert_not_called()
        self.assertEqual(self.output.getvalue(), '')
