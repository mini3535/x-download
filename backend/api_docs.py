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
    "type": "boolean", "description": "仅对本次视频号解析有效。true 同意必要时向秋源图发送公开短链，false 仅用微信。省略时遵从站点设置。",
})
DOWNLOAD_BODY = json_body("url", "format_id", merge_audio={"type": "boolean", "default": True},
                         title={"type": "string", "description": "解析结果显示的作品标题"})
RECORDING_BODY = json_body("url", "stream_name", result_id={"type": "string", "description": "直播解析返回的 result_id"})
