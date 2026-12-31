"""Public-facing failures. Never expose raw extractor exceptions or upstream queries."""
from __future__ import annotations

import re


class ParseError(Exception):
    def __init__(self, reason, message=''):
        self.reason = reason
        fallback = {'unsupported': '请粘贴单条公开作品的完整链接。', 'deleted': '作品不存在或已删除。',
                    'restricted': '平台没有开放这条作品，请在原站确认访问权限。',
                    'empty': '作品没有公开可下载的素材。', 'network': '连接来源平台超时，请稍后重试。'}
        if not isinstance(message, str) or re.search(r'https?://|cookie[=:]|token[=:]|[<>]', message, re.I):
            message = ''
        super().__init__(message.strip()[:180] or fallback.get(reason, '平台未提供可用的公开素材。'))


class LiveShare(ParseError):
    def __init__(self, room):
        self.room = room
        super().__init__('live_share', '这是直播间分享，请在直播管理中单独解析。')
