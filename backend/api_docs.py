"""Document JSON bodies for endpoints that keep their existing error responses."""


def json_body(*required: str, **optional: dict) -> dict:
    schema = {
        "type": "object",
        "required": list(required),
        "properties": {**{name: {"type": "string"} for name in required}, **optional},
    }
    return {"requestBody": {"required": True, "content": {"application/json": {"schema": schema}}}}


URL_BODY = json_body("url")
PARSE_BODY = json_body("url", refresh={"type": "boolean", "default": False})
DOWNLOAD_BODY = json_body("url", format_id={"type": "string", "description": "分轨或分段视频必填，使用解析结果中的 format_id"},
                         media_url={"type": "string", "description": "完整直链视频使用解析结果中的媒体 URL；与 format_id 至少提供一个"},
                         merge_audio={"type": "boolean", "default": True},
                         title={"type": "string", "description": "解析结果显示的作品标题"})
RECORDING_BODY = json_body("url", "stream_name", result_id={"type": "string", "description": "直播解析返回的 result_id"})
