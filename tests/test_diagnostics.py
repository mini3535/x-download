import io
import ssl
import unittest
from contextlib import redirect_stdout
from unittest.mock import MagicMock, patch

from backend import diagnostics


def addresses(*values):
    return [(None, None, None, '', (value, 443)) for value in values]


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.resolve = self.enterContext(patch.object(diagnostics.socket, 'getaddrinfo'))
        self.connect = self.enterContext(patch.object(diagnostics.socket, 'create_connection'))
        self.context = MagicMock()
        self.host = 'example.org'

    def test_private_or_mixed_dns_is_never_contacted(self):
        for ip in ('198.18.10.1', '198.19.1.2', '127.0.0.1', '::1', '::ffff:192.168.0.1', '224.0.0.1'):
            self.resolve.return_value = addresses('1.1.1.1', ip)
            text = diagnostics.check_host(self.host, self.context)
            self.assertIn('Fake-IP' if ip.startswith('198.') else '非公网', text)
        self.resolve.side_effect = OSError('details')
        self.assertIn('DNS 查询失败', diagnostics.check_host(self.host, self.context))
        self.connect.assert_not_called()

    def test_checks_the_resolved_ip_with_the_original_tls_name(self):
        self.resolve.return_value = addresses('2606:4700:4700::1111', '1.1.1.1')
        sock = MagicMock()
        self.connect.side_effect = [OSError(), sock]
        self.assertEqual(diagnostics.check_host(self.host, self.context), '')
        self.connect.assert_called_with(('1.1.1.1', 443), timeout=5)
        self.context.wrap_socket.assert_called_once_with(sock.__enter__.return_value, server_hostname=self.host)

    def test_tls_and_timeout_failures(self):
        self.resolve.return_value = addresses('1.1.1.1')
        self.context.wrap_socket.side_effect = ssl.SSLCertVerificationError('hidden')
        self.assertIn('证书校验失败', diagnostics.check_host(self.host, self.context))
        self.connect.side_effect = TimeoutError('hidden')
        self.assertIn('HTTPS 连接失败', diagnostics.check_host(self.host, self.context))

    def test_only_configured_hosts_are_checked(self):
        for mode in ('ask', 'on', 'off'):
            with patch.object(diagnostics, 'check_host', return_value='') as probe, redirect_stdout(io.StringIO()):
                self.assertEqual(diagnostics.diagnose(mode), 0)
                hosts = {call.args[0] for call in probe.call_args_list}
                self.assertEqual('v.mtotech.com' in hosts, mode != 'off')
                self.assertNotIn('ynvan.com', hosts)
                self.assertIn('channels.weixin.qq.com', hosts)
