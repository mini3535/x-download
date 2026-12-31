"""An optional direct listener sharing the app, event loop and jobs of the local worker."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from functools import partial
import logging
import os
from pathlib import Path
import ssl
from urllib.parse import urlsplit


TLS_ROOT = Path('/etc/xd-invite-tls')


def generation(folder):
    stat = folder.stat()
    return stat.st_dev, stat.st_ino, stat.st_ctime_ns


def certificate_context(folder):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(folder / 'fullchain.pem', folder / 'privkey.pem', password='')
    return context


class LiveCertificate:
    """New handshakes use the current certificate, including clients without SNI."""

    def __init__(self, folder):
        self.folder = folder
        self.generation = generation(folder)
        self.current = certificate_context(folder)

    def select(self, connection, _name, _context):
        connection.context = self.current

    async def follow(self):
        logger = logging.getLogger('uvicorn.error')
        while True:
            await asyncio.sleep(1)
            try:
                new = generation(self.folder)
                if self.generation != new:
                    # Use a fresh context. No mutation of TLS contexts in use.
                    self.current = certificate_context(self.folder)
                    self.generation = new
                    logger.info('已热加载 HTTPS 证书。')
            except (OSError, ValueError):
                logger.warning('载入新证书失败，保留现有 HTTPS 监听。')
                await asyncio.sleep(5)


@asynccontextmanager
async def listen(app, origin, http_bind=None):
    # Use the pinned Uvicorn HTTP implementation without starting another ASGI
    # lifespan, installing signal handlers, or creating a second worker process.
    from uvicorn import Config
    from uvicorn.server import ServerState

    url = urlsplit(origin)
    if (url.scheme != ('http' if http_bind else 'https') or not url.hostname or url.hostname in ('.', '..') or
            not url.port or url.port < 1024 or url.port == int(os.getenv('XDOWNLOAD_LOCAL_PORT', '18113'))):
        raise ValueError('请检查直连站点地址。')
    folder = TLS_ROOT / url.hostname
    certificate = None
    config = Config(app, http='h11', ws='none', lifespan='off', proxy_headers=False,
                    access_log=False, server_header=False, log_config=None,
                    limit_concurrency=32, h11_max_incomplete_event_size=65536)
    config.load()
    state = ServerState()
    protocol = partial(config.http_protocol_class, config=config, server_state=state, app_state={})
    try:
        options = {}
        if not http_bind:
            certificate = LiveCertificate(folder)
            initial = certificate.current
            initial.sni_callback = certificate.select
            options.update(ssl=initial, ssl_handshake_timeout=8, ssl_shutdown_timeout=3)
        server = await asyncio.get_running_loop().create_server(
            protocol, http_bind or '0.0.0.0', url.port, backlog=64, **options)
    except (OSError, ValueError):
        # Keep loopback management available for repair after a reboot.
        logging.getLogger('uvicorn.error').exception('直连端口 %d 启动失败，请检查监听地址、端口和证书。', url.port)
        yield
        return
    watcher = asyncio.create_task(certificate.follow()) if certificate else None
    try:
        yield
    finally:
        if watcher:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
        server.close()
        for connection in list(state.connections):
            connection.shutdown()
        if state.tasks:
            _, pending = await asyncio.wait(list(state.tasks), timeout=3)
            for task in pending:
                task.cancel()
        with suppress(TimeoutError):
            await asyncio.wait_for(server.wait_closed(), timeout=2)
