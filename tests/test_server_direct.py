"""Custom HTTPS ports, without root privileges or public network requests."""
import asyncio
import http.client
import io
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from fastapi.testclient import TestClient
from backend import direct_https
from backend.invite_app import create_app
from deploy.linux import direct, setup_server as setup


HOST = 'video.example.org'
ADDRESS = HOST + ':9443'
ORIGIN = 'https://' + ADDRESS


class EndpointTests(unittest.TestCase):
    def test_address_validation_and_normalization(self):
        for name in ('192.0.2.5', '10.0.0.7', HOST, 'example.org'):
            self.assertEqual(direct.endpoint(name.upper() + ':65535'), name + ':65535')
        self.assertEqual(setup.site_name(ORIGIN), ADDRESS)
        self.assertEqual(direct.port_number('1024'), 1024)
        for bad in ('', '::1', '127.0.0.1', 'localhost', 'x.localhost', '0.0.0.0', '255.255.255.255',
                    '169.254.0.1', '224.0.0.1', '999.1.2.3', '10.0.0.03', 'bad', '.example.org',
                    'x..org', 'https://x.org', 'name@x.org', '../x.org', '*.org', 'a.org/path', ADDRESS):
            with self.subTest(host=bad), self.assertRaises(direct.DirectError):
                direct.endpoint(bad + ':9443')
        for port in ('', '80', '443', '1023', '18113', '6000', '10080', '65536', '08080', '9443/', '1e4'):
            with self.subTest(port=port), self.assertRaises(direct.DirectError):
                direct.endpoint(HOST + ':' + port)

    def test_stale_configuration_does_not_allow_an_occupied_port(self):
        with socket.socket() as listener:
            listener.bind(('0.0.0.0', 0))
            port = listener.getsockname()[1]
            listener.listen(1)
            origin = 'https://' + HOST + ':' + str(port)
            with patch.object(direct, 'check_https') as check:
                with self.assertRaisesRegex(direct.DirectError, '已被占用'):
                    direct.check_port(port, setup.LOCAL)
                check.assert_not_called()
                direct.check_port(port, origin)
                check.assert_called_once_with(origin.removeprefix('https://'))
                check.side_effect = ssl.SSLError('unavailable')
                with self.assertRaisesRegex(direct.DirectError, '已被占用'):
                    direct.check_port(port, origin)
        direct.check_port(port)

    def test_unambiguous_shell_options(self):
        command = ['bash', str(setup.ROOT / 'install-server.sh')]
        for args in (['--direct'], ['--direct', HOST], ['--direct', ORIGIN], ['--direct', ADDRESS, '--local'],
                     ['--direct', ADDRESS, '--agree-tos'], ['--domain', HOST, '--direct', ADDRESS]):
            with self.subTest(args=args):
                self.assertNotEqual(subprocess.run([*command, *args], capture_output=True).returncode, 0)
        self.assertIn('--direct', subprocess.check_output([*command, '--help'], text=True))
        for filename in ('direct.py', 'backend/direct_https.py'):
            self.assertIn(filename, setup.payload_files(setup.sources()))


class DirectWizardTests(unittest.TestCase):
    def setUp(self):
        def override(module, name, **kwargs):
            return self.enterContext(patch.object(module, name, **kwargs))
        self.prompt = override(setup, 'prompt')
        self.print = override(setup, 'message')
        self.run = override(setup, 'run', return_value=Mock(returncode=0, stdout=''))
        self.origin = override(setup, 'installed_origin', return_value=None)
        self.probe = override(direct, 'check_port')
        self.prepare = override(direct, 'prepare_certificate')
        self.install = override(setup, 'install_application')
        self.deps = override(setup, 'dependencies')
        self.stop = override(setup.funnel, 'stop')
        self.show = override(setup, 'show_access')
        override(setup.os, 'geteuid', return_value=0)
        override(setup, 'shortcut', return_value='x')
        override(setup, 'check_local_port')
        override(setup, 'occupied_ports', return_value=[80, 443])
        override(setup, 'up_to_date', return_value=True)

    def execute(self, *args):
        with patch.object(sys, 'argv', ['install-server.sh', *args]):
            setup.main()

    def test_reserved_ports_and_busy_default_prompt_again(self):
        self.prompt.side_effect = ['3', '5', 'localhost', 'https://Video.Example.org/', '443', '18113', '', '9443', 'y']
        self.probe.side_effect = [direct.DirectError('8443 已被占用'), None]
        self.execute()
        self.assertIn('80、443 已占用', str(self.print.call_args_list))
        self.assertIn('8443 已被占用', str(self.print.call_args_list))
        self.assertEqual(self.probe.call_args_list, [call(8443, None), call(9443, None)])
        self.assertEqual(self.deps.call_args_list, [call(setup.BASE_PACKAGES), call(('openssl',))])
        self.install.assert_called_once()
        self.prepare.assert_called_once_with(ADDRESS)
        self.run.assert_called_once_with(setup.MANAGE, 'origin', ADDRESS)
        self.show.assert_called_once_with(ORIGIN, 'x', initialize=True, replace_pending=False)

    def test_back_at_host_or_port_and_decline_confirmation(self):
        self.prompt.side_effect = ['5', '0', '5', HOST, '0', '5', '192.0.2.5', '', '']
        self.execute()
        self.probe.assert_called_once_with(8443, None)
        self.prepare.assert_not_called()
        self.deps.assert_not_called()
        self.install.assert_not_called()
        self.run.assert_not_called()

    def test_noninteractive_and_preflight(self):
        with patch.object(setup, 'missing', return_value=[]), patch.object(os, 'access', return_value=False):
            self.execute('--check', '--direct', ADDRESS)
        self.run.assert_not_called()
        self.prepare.assert_not_called()
        self.install.assert_not_called()
        self.execute('--direct', ADDRESS)
        self.probe.assert_has_calls([call(9443, None), call(9443, None)])
        self.run.assert_called_once_with(setup.MANAGE, 'origin', ADDRESS)
        self.prompt.assert_not_called()
        self.prepare.assert_called_once_with(ADDRESS)

    def test_check_a_healthy_existing_port(self):
        self.origin.return_value = ORIGIN
        with patch.object(setup, 'missing', return_value=[]), patch.object(os, 'access', return_value=True):
            self.execute('--check', '--direct', ADDRESS)
        self.probe.assert_called_once_with(9443, ORIGIN)
        self.install.assert_not_called()
        self.prepare.assert_not_called()

    def test_current_address_is_preserved_on_update(self):
        self.origin.return_value = ORIGIN
        self.execute()
        self.show.assert_called_once_with(ORIGIN, 'x', initialize=True, replace_pending=False)
        self.prompt.assert_not_called()
        with self.assertRaisesRegex(setup.SetupError, '已配置站点'):
            self.execute('--direct', HOST + ':8443')
        self.prepare.assert_not_called()
        self.assertTrue(all(c.args == (setup.MANAGE, 'check') for c in self.run.call_args_list))

    def test_repeat_selection_does_not_restart_a_working_service(self):
        self.origin.return_value = ORIGIN
        self.prompt.side_effect = ['5', HOST, '9443']
        self.execute('--access')
        self.assertEqual([c.args[1] for c in self.run.call_args_list], ['check-local', 'check'])
        self.deps.assert_not_called()
        self.prepare.assert_not_called()

    def test_same_address_can_be_repaired_after_conflict_only_on_confirmation(self):
        self.origin.return_value = ORIGIN
        for confirmation in ('n', 'y'):
            self.run.reset_mock()
            self.run.side_effect = [Mock(returncode=0), Mock(returncode=1), Mock(returncode=0)]
            self.prompt.side_effect = ['5', HOST, '9443', confirmation]
            self.execute('--access')
            self.assertEqual([c.args[1] for c in self.run.call_args_list],
                             ['check-local', 'check'] + (['restart'] if confirmation == 'y' else []))
        self.prepare.assert_called_once_with(ADDRESS)
        self.stop.assert_not_called()

    def test_failed_reverse_proxy_check_restores_previous_custom_port(self):
        with patch.object(setup, 'verify_route', side_effect=[None, setup.SetupError('proxy')]), \
                self.assertRaisesRegex(setup.SetupError, 'proxy'):
            setup.configure_route('proxy', HOST, ORIGIN)
        self.assertEqual(self.run.call_args_list, [call(setup.MANAGE, 'origin', HOST),
                                                  call(setup.MANAGE, 'origin', ADDRESS, check=False)])

    def test_failed_switch_does_not_repeat_the_managers_rollback(self):
        self.run.side_effect = subprocess.CalledProcessError(1, ['manage.sh'])
        with self.assertRaises(subprocess.CalledProcessError):
            setup.configure_route('direct', ADDRESS, setup.LOCAL)
        self.run.assert_called_once_with(setup.MANAGE, 'origin', ADDRESS)
        self.stop.assert_not_called()

    def test_invalid_certificate_does_not_switch_a_site(self):
        self.prepare.side_effect = direct.DirectError('证书')
        with self.assertRaisesRegex(direct.DirectError, '证书'):
            setup.configure_route('direct', ADDRESS, 'https://' + HOST)
        self.run.assert_not_called()
        self.stop.assert_not_called()


@unittest.skipUnless(os.name == 'posix' and shutil.which('openssl'), 'Requires OpenSSL on a Unix host')
class DirectListenerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.tls = self.root / 'tls'
        self.enterContext(patch.object(direct, 'TLS_ROOT', self.tls))
        self.enterContext(patch.object(direct_https, 'TLS_ROOT', self.tls))

    def test_key_permissions_partial_files_and_reuse(self):
        # Model root:xd-invite ownership only inside this private fixture.
        original = Path.lstat
        def owned(path):
            attrs = list(original(path))
            if path.is_relative_to(self.tls):
                attrs[4:6] = [0, 987]
            return os.stat_result(attrs)
        self.enterContext(patch.object(Path, 'lstat', owned))
        self.enterContext(patch('grp.getgrnam', return_value=Mock(gr_gid=987)))
        self.enterContext(patch.object(os, 'chown'))
        run = subprocess.run
        def openssl(args, **kwargs):
            # macOS LibreSSL lacks Linux's openssl verify hostname options.
            if sys.platform == 'darwin' and args[1] == 'verify':
                return Mock(returncode=0)
            return run(args, **kwargs)
        self.enterContext(patch.object(subprocess, 'run', side_effect=openssl))
        direct.prepare_certificate(ADDRESS)
        cert = direct.certificate(ADDRESS)
        key = cert.with_name('privkey.pem')
        self.assertEqual([p.stat().st_mode & 0o777 for p in (self.tls, cert.parent, cert, key)],
                         [0o750, 0o750, 0o640, 0o640])
        before = key.read_bytes(), cert.read_bytes()
        direct.prepare_certificate(HOST + ':8443')
        self.assertEqual(before, (key.read_bytes(), cert.read_bytes()))
        with patch.object(sys, 'stdout', io.StringIO()) as out:
            direct.describe(ADDRESS)
        self.assertIn('SHA-256', out.getvalue())
        self.assertNotIn('PRIVATE KEY', out.getvalue())
        for path, bad_mode in ((key, 0o644), (cert.parent, 0o740), (self.tls, 0o770)):
            mode = path.stat().st_mode & 0o777
            path.chmod(bad_mode)
            with self.assertRaises(direct.DirectError):
                direct.prepare_certificate(ADDRESS)
            path.chmod(mode)
        key.rename(self.root / 'old-key')
        with self.assertRaises(direct.DirectError):
            direct.prepare_certificate(ADDRESS)
        self.assertFalse(key.exists())
        key.symlink_to(self.root / 'old-key')
        with self.assertRaises(direct.DirectError):
            direct.prepare_certificate(ADDRESS)
        self.assertEqual(before, (key.read_bytes(), cert.read_bytes()))

    def test_local_management_and_tls_share_one_instance(self):
        # Real TLS, bound only to loopback for tests. No DNS or existing services.
        create = asyncio.BaseEventLoop.create_server
        async def loopback(loop, protocol, host, port, **kwargs):
            self.assertEqual(host, '0.0.0.0')
            return await create(loop, protocol, '127.0.0.1', port, **kwargs)
        self.enterContext(patch.object(asyncio.BaseEventLoop, 'create_server', loopback))
        for host in (HOST, '192.0.2.3'):
            directory = self.tls / host
            directory.mkdir(parents=True)
            direct.generate_pair(directory, host)
            with socket.socket() as probe:
                probe.bind(('127.0.0.1', 0))
                port = probe.getsockname()[1]
            address = f'{host}:{port}'
            with self.subTest(host=host), patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='1',
                    XDOWNLOAD_DATA=str(self.root / 'data'), XDOWNLOAD_SPOOL=str(self.root / 'cache'),
                    XDOWNLOAD_DIRECT_HTTPS='1', XDOWNLOAD_ORIGIN='https://' + address), \
                    TestClient(create_app(), base_url=setup.LOCAL) as local:
                self.assertEqual(local.get('/readyz').status_code, 200)
                marker = local.get('/login', headers={'host': address}).headers['x-xd-instance']
                with patch.object(http.client, 'HTTPConnection') as management:
                    response = management.return_value.getresponse.return_value.__enter__.return_value
                    response.status = 200
                    response.getheader.return_value = marker
                    direct.check_https(address)
                    response.getheader.return_value = 'other'
                    with self.assertRaisesRegex(direct.DirectError, '未连接到本机'):
                        direct.check_https(address)
                context = ssl.create_default_context(cafile=str(direct.certificate(address)))
                with socket.create_connection(('127.0.0.1', port), timeout=3) as raw, \
                        context.wrap_socket(raw, server_hostname=host) as tls:
                    client = http.client.HTTPSConnection(host, port, context=context)
                    client.sock = tls
                    client.request('GET', '/readyz', headers={'Host': '127.0.0.1:18113'})
                    with client.getresponse() as response:
                        self.assertEqual(response.status, 404)
                        response.read()
                    client.request('POST', '/api/auth/login', b'{}', headers={'Origin': 'https://' + host})
                    with client.getresponse() as response:
                        self.assertEqual(response.status, 403)
                        response.read()
            direct.check_port(port)
