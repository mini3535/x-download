"""Apply the Linux site's download policy without changing desktop downloads."""
from __future__ import annotations

import logging

from fastapi.responses import JSONResponse

from backend.sharing import member, shared

log = logging.getLogger(__name__)


class DownloadCharge:
    def __init__(self, store=None, record=None):
        self.store, self.record = store, record

    def finish(self, status):
        if self.record is not None:
            try:
                self.store.finish_download(self.record, status)
            except Exception:
                # Keep the reservation if the ledger is temporarily unavailable.
                log.exception('无法更新下载记录状态')

    def response(self, reply):
        if self.record is not None:
            self.finish('ready' if 200 <= getattr(reply, 'status_code', 500) < 300 else 'failed')
        return reply


def charge_download(request, source='', title=None, kind='video'):
    if not shared() or request.method == 'HEAD':
        return DownloadCharge()
    from backend.accounts import DownloadLimit, MembershipInactive
    store = request.app.state.accounts
    try:
        return DownloadCharge(store, store.reserve_download(member(request), source=source, title=title or '', kind=kind))
    except DownloadLimit as exc:
        return JSONResponse({'success': False, 'error_code': 'daily_download_limit', 'error': str(exc)}, status_code=429)
    except MembershipInactive as exc:
        return JSONResponse({'success': False, 'error_code': 'membership_inactive', 'error': str(exc)}, status_code=403)
