"""Document JSON bodies for endpoints that keep their existing error responses."""


def json_body(*required: str, **optional: dict) -> dict:
    schema = {
        "type": "object",
        "required": list(required),
        "properties": {**{name: {"type": "string"} for name in required}, **optional},
    }
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": schema}}}}


URL_BODY = json_body("url")
PARSE_BODY = json_body("url", refresh={"type": "boolean", "default": False}, wechat_public={
    "type": "boolean", "description": "旧版桌面选项。网页版不会将此参数当作 MTO 授权。",
}, wechat_mto={
    "type": "boolean", "description": "仅限已登录网页版。用户明确同意将本条公开短链交给 MTO 和腾讯元宝处理。",
}, wechat_offer={
    "type": "string", "description": "微信预览已核对作品且没有视频时签发的一次性确认，10 分钟内有效。",
})
DOWNLOAD_BODY = json_body("url", "format_id", merge_audio={"type": "boolean", "default": True},
                         title={"type": "string", "description": "解析结果显示的作品标题"})
RECORDING_BODY = json_body("url", "stream_name", result_id={"type": "string", "description": "直播解析返回的 result_id"})
