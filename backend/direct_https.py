"""An optional TLS listener sharing the app, event loop and jobs of the local worker."""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from functools import partial
import logging
from pathlib import Path
import ssl
from urllib.parse import urlsplit


TLS_ROOT = Path('/etc/xd-invite-tls')


@asynccontextmanager
async def listen(app, origin):
    # Use the pinned Uvicorn HTTP implementation without starting another ASGI
    # lifespan, installing signal handlers, or creating a second worker process.
    from uvicorn import Config
    from uvicorn.server import ServerState

    url = urlsplit(origin)
    if (url.scheme != 'https' or not url.hostname or url.hostname in ('.', '..') or
            not url.port or url.port < 1024 or url.port == 18113):
        raise ValueError('请检查自定义 HTTPS 站点地址。')
    folder = TLS_ROOT / url.hostname
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    config = Config(app, http='h11', ws='none', lifespan='off', proxy_headers=False,
                    access_log=False, server_header=False, log_config=None,
                    limit_concurrency=32, h11_max_incomplete_event_size=65536)
    config.load()
    state = ServerState()
    protocol = partial(config.http_protocol_class, config=config, server_state=state, app_state={})
    try:
        context.load_cert_chain(folder / 'fullchain.pem', folder / 'privkey.pem', password='')
        server = await asyncio.get_running_loop().create_server(
            protocol, '0.0.0.0', url.port, ssl=context, backlog=64,
            ssl_handshake_timeout=8, ssl_shutdown_timeout=3)
    except (OSError, ValueError):
        # Keep loopback management available so x access can repair a conflict
        # after a reboot. The installer checks both listeners before committing.
        logging.getLogger('uvicorn.error').exception('HTTPS 端口 %d 启动失败，请检查端口和证书。', url.port)
        yield
        return
    try:
        yield
    finally:
        server.close()
        for connection in list(state.connections):
            connection.shutdown()
        if state.tasks:
            _, pending = await asyncio.wait(list(state.tasks), timeout=3)
            for task in pending:
                task.cancel()
        with suppress(TimeoutError):
            await asyncio.wait_for(server.wait_closed(), timeout=2)
