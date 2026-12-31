"""Single-use, per-member MTO confirmations for the authenticated Linux site."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import json
import secrets
import time

import httpx

from backend.wechat import _verified_formats, channels_share_id, public_resolver_mode

_API = 'https://v.mtotech.com/api/resolve'


async def _mto_feed(source: str) -> dict:
    # A new client per confirmation. No proxy environment, browser cookies,
    # WeChat preview session, tracking query, Referer or redirect to another site.
    async with httpx.AsyncClient(timeout=30, trust_env=False, follow_redirects=False) as client:
        async with client.stream('POST', _API, json={'url': source},
                                 headers={'Accept-Encoding': 'identity'}) as response:
            response.raise_for_status()
            if response.status_code != 200 or response.headers.get('content-encoding', 'identity') != 'identity':
                return {}
            content = bytearray()
            async for chunk in response.aiter_bytes(16384):
                if len(content) + len(chunk) > 512 * 1024:
                    return {}
                content.extend(chunk)
    payload = json.loads(content)
    if not isinstance(payload, dict) or payload.get('ok') is not True:
        return {}
    data = payload.get('data')
    return data if isinstance(data, dict) else {}


def _retry_delay(value: str) -> float:
    if value.isascii() and value.isdecimal() and len(value) <= 10:
        return max(1, int(value))
    try:
        return max(1, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        return 60


@dataclass(frozen=True, repr=False)
class _Offer:
    expires: float
    token: str
    info: dict


class SiteWeChat:
    """Only store the recent official identity. A confirmation is never a standing permission."""
    def __init__(self):
        self.offers = OrderedDict()
        self.retry_after = 0.0

    def prune(self):
        now = time.monotonic()
        while self.offers and next(iter(self.offers.values())).expires <= now:
            self.offers.popitem(last=False)

    def forget_offer(self, owner: int, key: str):
        self.offers.pop((owner, key), None)

    def offer(self, owner: int, key: str, info: dict) -> str:
        self.prune()
        self.forget_offer(owner, key)
        if (not owner or not key or public_resolver_mode() != 'ask' or info.get('wechat_error') != 'no_video'
                or channels_share_id(info.get('source')) != key
                or info.get('wechat_resolver') != 'official' or info.get('source') != 'https://weixin.qq.com/sph/' + key
                or not info.get('uploader') or not info.get('desc') or info.get('url') or info.get('formats')):
            return ''
        if len(json.dumps(info, ensure_ascii=False).encode()) > 64 * 1024:
            return ''
        token = secrets.token_hex(16)
        self.offers[owner, key] = _Offer(time.monotonic() + 600, token, info)
        if len(self.offers) > 128:
            self.offers.popitem(last=False)
        return token

    async def resolve(self, owner: int, url: str, token: str) -> dict:
        self.prune()
        key = channels_share_id(url)
        offer = self.offers.get((owner, key))
        if not offer or token != offer.token or not owner or public_resolver_mode() != 'ask':
            return {'wechat_error': 'offer_expired'}
        # Consume before any await. A failed or cancelled request cannot be replayed.
        del self.offers[owner, key]
        info = offer.info
        if self.retry_after > time.monotonic():
            return dict(info, wechat_error='mto_limited')
        attempted = dict(info, public_attempted=True, wechat_resolver='mto')
        try:
            row = await asyncio.wait_for(_mto_feed(info['source']), timeout=35)
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status == 429:
                delay = _retry_delay(exc.response.headers.get('retry-after', ''))
                self.retry_after = max(self.retry_after, time.monotonic() + delay)
                code = 'mto_limited'
            elif status in (401, 403) or 300 <= status < 400:
                code = 'mto_denied'
            else:
                code = 'mto_network' if status == 408 or status >= 500 else 'mto_empty'
            return dict(attempted, wechat_error=code)
        except (httpx.HTTPError, OSError, asyncio.TimeoutError):
            return dict(attempted, wechat_error='mto_network')
        except (ValueError, RecursionError, httpx.InvalidURL):
            return dict(attempted, wechat_error='mto_empty')
        candidates = [(row.get('h264_url'), 'H.264'), (row.get('h265_url'), 'H.265')]
        if not any(address for address, _ in candidates):
            return dict(attempted, wechat_error='mto_empty')
        description = row.get('description')
        if (row.get('author') != info['uploader'] or not isinstance(description, str)
                or description.split() != info['desc'].split()):
            return dict(attempted, wechat_error='mto_mismatch')
        formats = await _verified_formats(candidates, strict=True)
        if not formats or (len(formats) == 2 and abs(formats[0]['duration'] - formats[1]['duration']) > 1):
            return dict(attempted, wechat_error='mto_media')
        # Keep all display fields from WeChat, including the title used for downloads.
        result = dict(info, wechat_resolver='mto', formats=formats, url=formats[0]['url'],
                      duration=formats[0]['duration'], http_headers={})
        result.pop('wechat_error', None)
        result.pop('public_attempted', None)
        return result
