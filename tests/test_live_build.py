"""Offline command and capability checks; no FFmpeg compilation is performed."""
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / 'deploy/macos/build_ffmpeg.sh'
REQUIRED_CONFIG = (
    'CONFIG_NETWORK', 'CONFIG_SECURETRANSPORT', 'CONFIG_VIDEOTOOLBOX',
    'CONFIG_H264_VIDEOTOOLBOX_ENCODER', 'CONFIG_AAC_ENCODER',
    'CONFIG_HLS_DEMUXER', 'CONFIG_M4V_DEMUXER', 'CONFIG_HLS_MUXER', 'CONFIG_SEGMENT_MUXER',
    'CONFIG_MATROSKA_MUXER', 'CONFIG_MPEGTS_MUXER', 'CONFIG_FLV_MUXER',
    'CONFIG_FILE_PROTOCOL', 'CONFIG_PIPE_PROTOCOL',
    'CONFIG_HTTP_PROTOCOL', 'CONFIG_HTTPS_PROTOCOL', 'CONFIG_TCP_PROTOCOL',
    'CONFIG_TLS_PROTOCOL', 'CONFIG_RTMP_PROTOCOL', 'CONFIG_RTMPS_PROTOCOL',
)


@unittest.skipUnless(os.name == 'posix' and shutil.which('bash'), 'requires POSIX bash')
class LiveFFmpegBuildTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory(prefix='live build '))).resolve()
        self.build = self.root / 'ffbuild'
        self.capture = self.root / 'captured commands'
        source = self.root / 'ffmpeg-9.1'
        binaries = self.root / 'fake tools'
        for directory in (self.build, self.capture, source, binaries):
            directory.mkdir()
        configure = source / 'configure'
        configure.write_text('''#!/bin/sh
set -eu
printf '%s\\0' "$@" > "$XDOWNLOAD_LIVE_BUILD_CAPTURE/configure.args"
printf '%s' "$MACOSX_DEPLOYMENT_TARGET" > "$XDOWNLOAD_LIVE_BUILD_CAPTURE/target"
if [ "$XDOWNLOAD_TEST_CONFIGURE_EXIT" != 0 ]; then
    exit "$XDOWNLOAD_TEST_CONFIGURE_EXIT"
fi
cp "$XDOWNLOAD_LIVE_BUILD_CAPTURE/config.h" config.h
cp "$XDOWNLOAD_LIVE_BUILD_CAPTURE/config_components.h" config_components.h
''', encoding='utf-8')
        make = binaries / 'make'
        make.write_text('''#!/bin/sh
set -eu
printf '%s\\0' "$@" > "$XDOWNLOAD_LIVE_BUILD_CAPTURE/make.args"
exit "$XDOWNLOAD_TEST_MAKE_EXIT"
''', encoding='utf-8')
        configure.chmod(0o755)
        make.chmod(0o755)
        self.env = {
            **os.environ,
            'PATH': str(binaries) + os.pathsep + os.environ.get('PATH', os.defpath),
            'XDOWNLOAD_LIVE_BUILD_CAPTURE': str(self.capture),
            'XDOWNLOAD_TEST_CONFIGURE_EXIT': '0',
            'XDOWNLOAD_TEST_MAKE_EXIT': '0',
        }
        self.write_config()

    def write_config(self, disabled=None, missing=None):
        general, components = [], []
        for feature in REQUIRED_CONFIG:
            if feature == missing:
                continue
            destination = general if feature in REQUIRED_CONFIG[:3] else components
            destination.append(f'#define {feature} {0 if feature == disabled else 1}\n')
        (self.capture / 'config.h').write_text(''.join(general), encoding='utf-8')
        (self.capture / 'config_components.h').write_text(''.join(components), encoding='utf-8')

    def run_build(self, *args):
        for name in ('configure.args', 'make.args', 'target'):
            (self.capture / name).unlink(missing_ok=True)
        return subprocess.run(
            [shutil.which('bash'), str(SCRIPT), *args], cwd=self.build,
            env=self.env, capture_output=True, text=True, timeout=10,
        )

    def arguments(self, name):
        return (self.capture / f'{name}.args').read_bytes().decode().rstrip('\0').split('\0')

    def test_both_architectures_pass_quoted_native_flags_and_build_both_tools(self):
        for arch in ('arm64', 'x86_64'):
            with self.subTest(arch=arch):
                result = self.run_build(arch)
                self.assertEqual(result.returncode, 0, result.stderr)
                args = self.arguments('configure')
                for flag in (
                    '--cc=clang', f'--arch={arch}', '--target-os=darwin',
                    '--enable-cross-compile', '--enable-network', '--enable-pthreads',
                    '--enable-videotoolbox', '--enable-securetransport',
                    f'--extra-cflags=-arch {arch} -mmacosx-version-min=13.0',
                    f'--extra-ldflags=-arch {arch} -mmacosx-version-min=13.0',
                ):
                    self.assertIn(flag, args)
                self.assertEqual((self.capture / 'target').read_text(), '13.0')
                self.assertEqual(self.arguments('make'), ['-j4', 'ffmpeg', 'ffprobe'])

    def test_components_remain_allowlisted_with_native_tls_and_no_gpl(self):
        result = self.run_build('arm64')
        self.assertEqual(result.returncode, 0, result.stderr)
        args = self.arguments('configure')
        for flag in ('--disable-everything', '--disable-autodetect', '--disable-gpl',
                     '--disable-version3', '--disable-nonfree'):
            self.assertIn(flag, args)
        for flag in ('--disable-network', '--enable-gpl', '--enable-nonfree',
                     '--enable-version3', '--enable-openssl', '--enable-gnutls',
                     '--enable-mbedtls', '--enable-libtls'):
            self.assertNotIn(flag, args)
        self.assertFalse(any(arg.startswith('--enable-lib') for arg in args))
        components = {}
        for kind in ('protocol', 'demuxer', 'muxer', 'parser', 'bsf', 'decoder',
                     'encoder', 'filter', 'indev'):
            prefix = f'--enable-{kind}='
            options = [arg[len(prefix):] for arg in args if arg.startswith(prefix)]
            self.assertEqual(len(options), 1, kind)
            self.assertRegex(options[0], r'^[a-z0-9_]+(?:,[a-z0-9_]+)*$')
            components[kind] = set(options[0].split(','))
            self.assertEqual(len(components[kind]), len(options[0].split(',')), kind)
            self.assertNotIn(f'--enable-{kind}s', args)
        self.assertEqual(components['protocol'], {
            'file', 'pipe', 'concat', 'crypto', 'data', 'http', 'https',
            'tcp', 'tls', 'rtmp', 'rtmps',
        })
        self.assertTrue({'hls', 'segment', 'matroska', 'mpegts', 'flv', 'mp4'}
                        <= components['muxer'])
        self.assertTrue({'hls', 'mov', 'matroska', 'flv', 'mpegts', 'avi', 'mp3', 'm4v',
                         'aac', 'flac', 'ogg', 'wav', 'mpegvideo', 'h264', 'hevc'}
                        <= components['demuxer'])
        self.assertTrue({'aac', 'h264_videotoolbox'} <= components['encoder'])
        self.assertTrue({'h264', 'hevc', 'aac'} <= components['decoder'])

    def test_disabled_or_missing_runtime_capability_stops_before_make(self):
        for feature in REQUIRED_CONFIG:
            for state in ('disabled', 'missing'):
                with self.subTest(feature=feature, state=state):
                    self.write_config(**{state: feature})
                    result = self.run_build('arm64')
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(f'Required FFmpeg capability {feature}', result.stderr)
                    self.assertIn('macOS SDK', result.stderr)
                    self.assertIn('ffbuild/config.log', result.stderr)
                    self.assertFalse((self.capture / 'make.args').exists())

    def test_configure_and_make_failures_propagate(self):
        self.env['XDOWNLOAD_TEST_CONFIGURE_EXIT'] = '7'
        result = self.run_build('arm64')
        self.assertEqual(result.returncode, 7)
        self.assertFalse((self.capture / 'make.args').exists())
        self.env['XDOWNLOAD_TEST_CONFIGURE_EXIT'] = '0'
        self.env['XDOWNLOAD_TEST_MAKE_EXIT'] = '9'
        result = self.run_build('x86_64')
        self.assertEqual(result.returncode, 9)
        self.assertEqual(self.arguments('make'), ['-j4', 'ffmpeg', 'ffprobe'])

    def test_invalid_architecture_never_configures_or_builds(self):
        for args in ((), ('',), ('armv7',), ('arm64 --enable-gpl',), ('arm64; false',)):
            with self.subTest(args=args):
                result = self.run_build(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn('Unsupported architecture', result.stderr)
                self.assertFalse((self.capture / 'configure.args').exists())
                self.assertFalse((self.capture / 'make.args').exists())


if __name__ == '__main__':
    unittest.main()
