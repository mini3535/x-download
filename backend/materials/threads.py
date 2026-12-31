# Adapted from hiyufan/shizhen 2975710. MIT license in this directory.
"""Threads 帖子：yt-dlp 没有 Threads 提取器，以前所有 Threads 链接都失败（issue #9）。

未登录用手机浏览器打开帖子页时，服务器直接把整条帖子写进页面内嵌的 JSON，字段和 Instagram 同一套
（image_versions2 / video_versions / carousel_media）；桌面浏览器拿到的只是要再跑脚本的空壳。
/share/ 分享短链同样只对手机浏览器跳到帖子页。页面里还有回复和推荐帖，按帖子 code 认出这一条。
外层只有文字的引用帖，媒体可能位于它明确关联的 quoted_attachment_post，不能当作空帖。
"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urljoin, urlparse


from .base import BaseParser, ImgInfo, MediaAsset, VideoAuthor, VideoInfo
from .quality import number
from .errors import ParseError

HOSTS = {"threads.com", "www.threads.com", "threads.net", "www.threads.net"}
ROOT = "https://www.threads.com"
_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1"
)
CODE = r"[A-Za-z0-9_-]{5,40}"
_POST = re.compile(rf"(/(?:@[\w.]{{1,40}}/post|t)/{CODE})(?:/media)?/?")
_SHARE = re.compile(rf"/share/{CODE}/?")
_JSON_SCRIPT = re.compile(r'<script type="application/json"[^>]*>(.*?)</script>', re.S)
POST_HINT = "请打开 Threads 里的单条帖子，再复制分享链接"


def _post_path(url: str) -> str:
    parsed = urlparse(url)
    if parsed.hostname not in HOSTS:
        return ""
    match = _POST.fullmatch(parsed.path)
    return match[1] if match else ""


def canonical_share(url: str) -> str:
    """已知的分享参数不影响媒体，合并同一地址的并发请求与缓存。"""
    parsed = urlparse(url)
    if parsed.netloc.lower() not in HOSTS or parsed.params or parsed.fragment:
        return url
    if parse_qs(parsed.query, keep_blank_values=True).keys() - {"xmt", "slof"}:
        return url
    if _SHARE.fullmatch(parsed.path):
        return ROOT + parsed.path.rstrip("/")
    path = _post_path(url)
    return ROOT + path if path else url


def find_post(html: str, code: str) -> dict | None:
    for blob in _JSON_SCRIPT.findall(html):
        if code not in blob:
            continue
        try:
            post = _post_in(json.loads(blob), code)
        except ValueError:
            continue
        if post:
            return post
    return None


def _post_in(obj, code: str) -> dict | None:
    if isinstance(obj, dict):
        if obj.get("code") == code and "media_type" in obj:
            return obj
        children = obj.values()
    elif isinstance(obj, list):
        children = obj
    else:
        return None
    for child in children:
        if (found := _post_in(child, code)) is not None:
            return found
    return None


def _quoted_post(post: dict) -> dict | None:
    app_info = post.get("text_post_app_info")
    if not isinstance(app_info, dict):
        return None
    share = app_info.get("share_info")
    if not isinstance(share, dict):
        return None
    if share.get("quoted_attachment_post_unavailable"):
        raise ParseError("restricted", "此帖引用的原帖当前不可公开读取")
    quoted = share.get("quoted_attachment_post")
    return quoted if isinstance(quoted, dict) else None


def _media_info(post: dict, code: str) -> tuple[VideoInfo, dict]:
    # 只沿选中帖子的明确引用关系读取，不扫描回复、推荐或外链预览；最多经过三层引用。
    for depth in range(4):
        if info := to_video_info(post, code):
            if depth:
                info.notice = "以下媒体来自此帖引用的原帖，作者信息保留原作者。"
            return info, post
        quoted = _quoted_post(post)
        if quoted is None:
            break
        post = quoted
    else:
        raise ParseError("unsupported", "引用层级过多，请复制原帖链接")
    raise ParseError("empty", "这条 Threads 帖子没有图片或视频")


class Threads(BaseParser):
    def get_default_headers(self) -> dict[str, str]:
        return {
            "User-Agent": _UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }

    async def parse_video_id(self, video_id: str) -> VideoInfo:
        if not re.fullmatch(CODE, video_id):
            raise ParseError("unsupported", POST_HINT)
        return await self.parse_share_url(f"{ROOT}/t/{video_id}")

    async def parse_share_url(self, share_url: str) -> VideoInfo:
        path = _post_path(share_url)
        if not path:
            parsed = urlparse(share_url)
            if parsed.hostname not in HOSTS or not _SHARE.fullmatch(parsed.path):
                raise ParseError("unsupported", POST_HINT)
            target = urljoin(share_url, await self.redirect_target(share_url))
            path = _post_path(target)
            if not path:
                raise ParseError("unsupported", "这个 Threads 分享链接没有跳到帖子")

        # 已知用户名时直接取正式页，避免再走一次 /t/<code> 跳转。只使用校验过的站内路径。
        video_id = path.rsplit("/", 1)[1]
        response = await self.fetch("GET", ROOT + path, follow_redirects=True)
        post = find_post(response.text, video_id)
        if not post:
            raise ParseError("restricted", "Threads 没有公开这条帖子，可能已删除或仅部分人可见")
        info, media_post = _media_info(post, video_id)
        user = media_post.get("user") or {}
        info.source = "threads"
        info.author.avatar = str(user.get("profile_pic_url") or "")
        # 来源页保留用户分享的外层帖子；作者与标题来自实际供图 / 供视频的帖子。
        username = str((post.get("user") or {}).get("username") or "")
        if not re.fullmatch(r"[\w.]{1,40}", username):
            username = "_"
        info.page_url = f"{ROOT}/@{username}/post/{video_id}"
        return info


def to_video_info(post: dict, code: str) -> VideoInfo | None:
    items = post.get("carousel_media") or [post]
    images = [ImgInfo(url=url) for item in items if item.get("media_type") == 1 and (url := _original(item))]
    videos = [
        (url, _original(item))
        for item in items
        if item.get("media_type") == 2 and (url := _largest(item.get("video_versions") or []))
    ]
    if not images and not videos:
        return None
    user = post.get("user") or {}
    # 只有一个视频时照常作为主视频；多个视频（含图视混排）逐个列为素材，避免只剩第一个
    single = videos[0] if len(videos) == 1 else ("", "")
    return VideoInfo(
        title=((post.get("caption") or {}).get("text") or "").strip()[:80],
        video_url=single[0],
        cover_url=images[0].url if images else _original(items[0]),
        images=images,
        assets=[]
        if single[0]
        else [MediaAsset(url=url, cover_url=cover, kind="video", ext="mp4") for url, cover in videos],
        author=VideoAuthor(uid=str(user.get("pk") or ""), name=user.get("username") or "", avatar=""),
    )


def _original(item: dict) -> str:
    """从实际尺寸选择图片；平台的 candidates 不保证一直按尺寸排序。"""
    candidates = (item.get("image_versions2") or {}).get("candidates") or []
    return _largest(candidates)


def _largest(candidates: list[dict]) -> str:
    best = max(
        (c for c in candidates if c.get("url")),
        key=lambda c: (number(c.get("width")) * number(c.get("height")), number(c.get("bit_rate"))),
        default={},
    )
    return best.get("url", "")
