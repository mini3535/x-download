"""Access wizard, setup links and isolated optional services. No live user accounts."""
import io
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import call, Mock, patch

from backend import __version__
from deploy.linux import setup_server as setup, funnel

DOMAIN = 'video.example.org'
ORIGIN = 'https://' + DOMAIN
NODE = 'x-download.example.ts.net'


class ServerAccessTests(unittest.TestCase):
    def setUp(self):
        self.print = self.enterContext(patch.object(setup, 'message'))
        self.run = self.enterContext(patch.object(setup, 'run', return_value=Mock(returncode=0, stdout='')))
        self.start = self.enterContext(patch.object(funnel, 'start', return_value=NODE))
        self.stop = self.enterContext(patch.object(funnel, 'stop'))
        self.persist = self.enterContext(patch.object(funnel, 'persist'))
        self.running = self.enterContext(patch.object(funnel, 'running', return_value=False))

    def test_bootstrap_is_standalone_and_pins_the_linux_release(self):
        script = setup.ROOT / 'get.sh'
        for path in (script, setup.ROOT / 'install-server.sh', setup.HERE / 'install.sh', setup.HERE / 'manage.sh'):
            subprocess.run(['bash', '-n', str(path)], check=True)
        text = script.read_text()
        self.assertIn('version=v' + __version__, text)
        self.assertRegex(text, r'(?m)^    digest=[a-f0-9]{64}$')
        self.assertIn('xd_bootstrap </dev/tty', text)
        self.assertLess(text.index('sha256sum --quiet -c'), text.index('tar --no-same-owner'))
        self.assertNotIn('releases/latest', text)
        self.assertNotIn('git clone', text)
        self.assertIn('main/get.sh | bash', (setup.ROOT / 'README.md').read_text())
        self.assertNotIn('get.sh', setup.sources())
        self.assertIn('setup_server.py', setup.payload_files(setup.sources()))
        self.assertIn('funnel.py', setup.payload_files(setup.sources()))
        self.assertIn('backend/diagnostics.py', setup.payload_files(setup.sources()))
        self.assertIn('backend/wechat.py', setup.payload_files(setup.sources()))
        self.assertNotIn('backend/site_wechat.py', setup.payload_files(setup.sources()))

    @unittest.skipIf(os.name != 'posix', 'Linux installer socket semantics')
    def test_loopback_probe_rejects_a_listener_but_allows_an_immediate_reinstall(self):
        script = (setup.HERE / 'install.sh').read_text()
        probe = 'import socket, sys\n' + script[script.index('with socket.socket() as sock:'):script.index('for root in (')]
        with socket.socket() as server:
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.bind(('127.0.0.1', 0))
            server.listen(1)
            address = server.getsockname()
            command = [sys.executable, '-I', '-B', '-c', probe, str(address[1])]
            check = subprocess.run(command, capture_output=True, text=True)
            self.assertIn('已占用', check.stderr)
            self.assertNotEqual(check.returncode, 0)
            with socket.create_connection(address, timeout=3) as client:
                peer, _ = server.accept()
                peer.close()
                self.assertEqual(client.recv(1), b'')
        subprocess.run(command, check=True)

    def test_only_manual_start_bursts_are_retried_once(self):
        script = (setup.HERE / 'manage.sh').read_text()
        helper = script[script.index('manual_start() {'):script.index('restore_config() {')]
        # Supply a shell function instead of reaching the host system manager.
        stub = '''
service=xd-invite.service
systemctl() {
    case "$1" in
        restart) return 1 ;;
        show) if [ "$4" = Result ]; then echo "$reason"; else echo "$count"; fi ;;
        reset-failed) echo reset ;;
        start) echo retried; return "$status" ;;
        *) return 2 ;;
    esac
}
reason=$1; count=$2; status=$3
manual_start restart
'''
        for reason, count, status, retried in [('start-limit-hit', '0', '0', True),
                                                ('start-limit-hit', '0', '1', True),
                                                ('start-limit-hit', '5', '0', False),
                                                ('exit-code', '0', '0', False)]:
            run = subprocess.run(['bash', '-eu', '-c', helper + stub, 'test', reason, count, status],
                                 text=True, capture_output=True)
            self.assertEqual(run.returncode == 0, retried and status == '0')
            self.assertEqual(run.stdout.count('retried'), int(retried))
            self.assertEqual(run.stdout.count('reset'), int(retried))

    def test_shortcut_reuses_ours_and_never_overwrites_anything(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        with (patch.object(setup, 'SHORTCUT_DIR', folder), patch.object(setup, 'MANAGE', folder / 'manage.sh'),
              patch.object(setup.shutil, 'which', return_value=None), patch.object(os, 'getuid', return_value=0)):
            # Exercise non-root dry runs with a trusted fixture owned by the test process.
            real_stat = Path.stat
            def stat(p, **kwargs):
                result = real_stat(p, **kwargs)
                if p == folder:
                    data = list(result)
                    data[4] = 0
                    return os.stat_result(data)
                return result
            with patch.object(Path, 'stat', stat):
                (folder / 'x').write_text('unrelated')
                (folder / 'xd').symlink_to(folder / 'dangling')
                self.assertEqual(setup.shortcut(), 'xdl')
                self.assertEqual((folder / 'xdl').readlink(), folder / 'manage.sh')
                self.assertEqual(setup.shortcut(), 'xdl')
                self.assertEqual((folder / 'x').read_text(), 'unrelated')
                self.assertEqual((folder / 'xd').readlink(), folder / 'dangling')
                (folder / 'xdl').unlink()
                (folder / 'xdl').touch()
                self.assertEqual(setup.shortcut(), 'sudo ' + str(folder / 'manage.sh'))

    def test_wizard_does_not_treat_return_as_permission_to_expose_a_site(self):
        with patch.object(setup, 'occupied_ports', return_value=[80, 443]), \
                patch.object(setup, 'prompt', side_effect=['', '3', '1', 'https://Video.Example.org/']):
            self.assertEqual(setup.choose_access(setup.LOCAL), ('proxy', DOMAIN))
        self.assertIn('80、443 已占用', str(self.print.call_args_list))
        self.run.assert_not_called()
        self.start.assert_not_called()

    def test_domain_validation_precedes_network_access(self):
        with patch.object(setup, 'occupied_ports', return_value=[]), \
                patch.object(setup, 'prompt', side_effect=['1', 'a/b', '1', '127.0.0.1', '3', DOMAIN]):
            self.assertEqual(setup.choose_access(None), ('domain', DOMAIN))
        self.run.assert_not_called()

    def test_abort_funnel_does_not_install_or_authorize_anything(self):
        with (patch.object(setup.os, 'geteuid', return_value=0), patch.object(setup, 'installed_origin', return_value=None),
              patch.object(setup, 'check_local_port'), patch.object(sys, 'argv', ['test', '--funnel']),
              patch.object(setup, 'confirm', return_value=False)):
            setup.main()
        self.start.assert_not_called()
        self.run.assert_not_called()

    def test_existing_proxy_never_installs_nginx_or_manages_host_web_service(self):
        with (patch.object(setup.os, 'geteuid', return_value=0), patch.object(setup, 'installed_origin', return_value=None),
              patch.object(setup, 'check_local_port'), patch.object(sys, 'argv', ['test', '--proxy', DOMAIN]),
              patch.object(setup, 'verify_route') as verify, patch.object(setup, 'shortcut', return_value='x'),
              patch.object(setup, 'install_application') as install, patch.object(setup, 'dependencies') as deps,
              patch.object(setup, 'show_access') as show):
            setup.main()
        self.run.assert_called_once_with(setup.MANAGE, 'origin', DOMAIN)
        deps.assert_called_once_with(setup.BASE_PACKAGES)
        install.assert_called_once()
        self.assertEqual(verify.call_args_list, [call(DOMAIN, setup.LOCAL, wait=False),
                                                  call(DOMAIN, ORIGIN, final=True, wait=False)])
        self.assertEqual(show.call_args.args, (ORIGIN, 'x'))
        self.start.assert_not_called()

    def test_precheck_refuses_another_instance_before_switching(self):
        with patch.object(setup, 'probe_url', side_effect=[('400', 'e'*32), ('400', 'a'*32)]), \
                self.assertRaisesRegex(setup.SetupError, '一致性检查'):
            setup.configure_route('proxy', DOMAIN, setup.LOCAL)
        self.run.assert_not_called()
        self.stop.assert_not_called()

    def test_marker_is_required_and_auth_must_be_enforced(self):
        for code, marker, authorized, ready, expected in [('200', 'f'*32, '401', '404', True),
                                                         ('200', '', '401', '404', False),
                                                         ('200', 'f'*32, '200', '404', False),
                                                         ('200', 'f'*32, '401', '200', False),
                                                         ('301', 'f'*32, '401', '404', False)]:
            with self.subTest(code=code, authorized=authorized, ready=ready), \
                    patch.object(setup, 'probe_url', side_effect=[(code, marker)]*2 + [(authorized, ''), (ready, '')]):
                self.assertIs(setup.same_worker(DOMAIN, ORIGIN, final=True), expected)

    def test_proxy_failure_restores_previous_address(self):
        with patch.object(setup, 'verify_route', side_effect=[None, setup.SetupError('bad proxy')]), \
                self.assertRaisesRegex(setup.SetupError, 'bad proxy'):
            setup.configure_route('proxy', 'second.example.org', ORIGIN)
        self.assertEqual(self.run.call_args_list, [call(setup.MANAGE, 'origin', 'second.example.org'),
                                                   call(setup.MANAGE, 'origin', DOMAIN, check=False)])
        self.stop.assert_not_called()

    def test_funnel_only_enabled_after_success_and_cleaned_up_on_failure(self):
        with patch.object(setup, 'verify_route', side_effect=setup.SetupError('timeout')), \
                self.assertRaisesRegex(setup.SetupError, 'timeout'):
            setup.configure_route('funnel', None, setup.LOCAL)
        self.persist.assert_not_called()
        self.stop.assert_called_once_with()
        self.run.assert_not_called()
        with patch.object(setup, 'verify_route') as verify:
            self.assertEqual(setup.configure_route('funnel', None, setup.LOCAL), 'https://' + NODE)
        verify.assert_called_with(NODE, 'https://' + NODE, final=True, wait=True)
        self.persist.assert_called_once_with()
        self.run.assert_called_once_with(setup.MANAGE, 'origin', NODE)

    def test_funnel_recheck_failure_preserves_existing_service(self):
        self.running.return_value = True
        with patch.object(setup, 'verify_route', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            setup.configure_route('funnel', None, 'https://' + NODE)
        self.stop.assert_not_called()
        self.run.assert_not_called()

    def test_only_initialize_on_terminal_without_capturing_the_password(self):
        with patch.object(sys.stdout, 'isatty', return_value=False):
            setup.show_access(ORIGIN, 'x', initialize=True)
        self.run.assert_not_called()
        self.assertIn('x init-admin', str(self.print.call_args_list))
        with patch.object(sys.stdout, 'isatty', return_value=True):
            setup.show_access(setup.LOCAL, 'x', initialize=True)
            setup.show_access(ORIGIN, 'x', initialize=True)
            setup.show_access(ORIGIN, 'x', initialize=True, replace_pending=True)
            setup.show_access(ORIGIN, 'x', initialize=False)
        self.assertEqual(self.run.call_args_list, [call(setup.MANAGE, 'init-admin'),
                         call(setup.MANAGE, 'init-admin'), call(setup.MANAGE, 'init-admin', '--replace-pending')])
        self.assertNotIn('/login#', str(self.print.call_args_list))

    def test_update_explains_direct_parsing_with_the_installed_command(self):
        for command in ('x', 'xd', 'xdl', 'sudo /opt/xd-invite/manage.sh'):
            with self.subTest(command=command):
                self.print.reset_mock()
                setup.show_upgrade_help(command)
                output = str(self.print.call_args_list)
                self.assertNotIn(command + ' wechat ask', output)
                self.assertIn(command + ' wechat status', output)
                self.assertIn(command + ' diagnose', output)
                self.assertNotIn('wechat on', output)
                self.assertIn('本站直连来源平台', output)
                self.assertNotIn('MTO', output)
                self.run.assert_not_called()

    def test_update_from_legacy_uses_the_same_password_flow_as_new_installs(self):
        with (patch.object(setup.os, 'geteuid', return_value=0), patch.object(setup, 'installed_origin', return_value=ORIGIN),
              patch.object(setup, 'shortcut', return_value='x'), patch.object(sys.stdout, 'isatty', return_value=True),
              patch.object(setup, 'upgrade_application', side_effect=[True, False]),
              patch.object(sys, 'argv', ['test', '--upgrade'])):
            setup.main()
            self.run.assert_called_with(setup.MANAGE, 'init-admin', '--replace-pending')
            self.assertIn('x wechat status', str(self.print.call_args_list))
            setup.main()
            self.run.assert_called_with(setup.MANAGE, 'init-admin')

    def test_old_local_service_can_be_updated_and_connected_in_one_run(self):
        with (patch.object(setup.os, 'geteuid', return_value=0), patch.object(setup, 'installed_origin', return_value=setup.LOCAL),
              patch.object(setup, 'up_to_date', return_value=False), patch.object(setup, 'shortcut', return_value='x'),
              patch.object(setup, 'upgrade_application', return_value=True) as upgrade, patch.object(setup, 'configure_route', return_value=ORIGIN) as route,
              patch.object(setup, 'application_version', return_value=(0,6,1)), patch.object(setup, 'occupied_ports', return_value=[80,443]),
              patch.object(setup, 'show_access') as show, patch.object(sys, 'argv', ['test']),
              patch.object(setup, 'prompt', side_effect=['y', '1', DOMAIN, 'y'])):
            setup.main()
        upgrade.assert_called_once()
        self.assertIn('x wechat status', str(self.print.call_args_list))
        route.assert_called_once_with('proxy', DOMAIN, setup.LOCAL)
        show.assert_called_once_with(ORIGIN, 'x', initialize=True, replace_pending=True)

    def test_proxy_guide_precedes_a_single_confirmation_and_cancel_keeps_current_site(self):
        for answer in ('', 'n', 'y'):
            with (self.subTest(answer=answer), patch.object(setup.os, 'geteuid', return_value=0),
                  patch.object(setup, 'installed_origin', return_value=setup.LOCAL),
                  patch.object(sys, 'argv', ['test', '--access']), patch.object(setup, 'occupied_ports', return_value=[80, 443]),
                  patch.object(setup, 'prompt', side_effect=['1', DOMAIN, answer]) as prompt,
                  patch.object(setup, 'configure_route', return_value=ORIGIN) as route,
                  patch.object(setup, 'remember_route') as backup, patch.object(setup, 'shortcut'),
                  patch.object(setup, 'show_access')):
                setup.main()
                self.assertIn('proxy_pass', str(self.print.call_args_list))
                self.assertIn('反代已配置完成', prompt.call_args.args[0])
                self.assertEqual(prompt.call_count, 3)
                if answer == 'y':
                    route.assert_called_once_with('proxy', DOMAIN, setup.LOCAL)
                    backup.assert_called_once_with(('local', 'local'), ORIGIN)
                else:
                    route.assert_not_called()
                    backup.assert_not_called()


class FunnelTests(unittest.TestCase):
    def test_invalid_package_never_extracts_binaries(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        invalid = folder / 'invalid'
        invalid.write_bytes(b'untrusted')
        with self.assertRaisesRegex(funnel.FunnelError, '校验失败'):
            funnel.extract(invalid, folder, 'arm64')
        self.assertEqual(list(folder.iterdir()), [invalid])

    def test_cli_never_touches_the_system_tailscaled_socket(self):
        with patch.object(funnel, 'command', return_value=Mock(stdout='{}')) as command:
            funnel.status('funnel')
        self.assertEqual(command.call_args.args, (funnel.BIN / 'tailscale', '--socket=' + funnel.SOCKET, 'funnel', 'status', '--json'))
        self.assertIn('--tun=userspace-networking', funnel.SERVICE)
        self.assertIn('DynamicUser=yes', funnel.SERVICE)

    def test_matching_funnel_and_device_required(self):
        active = {'BackendState':'Running', 'Self':{'DNSName': NODE + '.'}}
        for accepted in (True,False):
            result = {'AllowFunnel': {NODE + ':443': accepted}}
            with (patch.object(funnel, 'status', side_effect=[active, active, result]), patch.object(funnel, 'install'),
                  patch.object(funnel, 'cli') as cli, patch.object(funnel, 'command'), patch.object(sys, 'stdout', io.StringIO())):
                if accepted:
                    self.assertEqual(funnel.start(), NODE)
                else:
                    with self.assertRaisesRegex(funnel.FunnelError, '公网授权'):
                        funnel.start()
                self.assertIn('--accept-dns=false', cli.call_args_list[0].args)
                self.assertEqual(cli.call_args_list[-1].args, ('funnel', '--bg', '--yes', '--https=443', setup.LOCAL))
