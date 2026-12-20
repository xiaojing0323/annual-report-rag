"""LLM 空返回重试：偶发空内容不应直接变成拒答。"""

from app.generation.client import OpenAICompatibleClient


class _Response:
    status_code = 200

    def __init__(self, content: str):
        self.content = content

    def json(self):
        return {"choices": [{"message": {"content": self.content}}]}


class _FlakyClient:
    def __init__(self, contents):
        self.contents = list(contents)
        self.calls = 0

    def post(self, *args, **kwargs):
        self.calls += 1
        return _Response(self.contents.pop(0))

    def close(self):
        pass


def test_empty_content_is_retried():
    http = _FlakyClient(["", '{"status":"answered"}'])
    client = OpenAICompatibleClient(http_client=http)
    assert client.complete([{"role": "user", "content": "hi"}]) == '{"status":"answered"}'
    assert http.calls == 2


def test_persistent_empty_content_raises():
    http = _FlakyClient(["", "", ""])
    client = OpenAICompatibleClient(http_client=http)
    try:
        client.complete([{"role": "user", "content": "hi"}])
    except Exception as exc:
        assert "空" in str(exc)
    else:
        raise AssertionError("应抛出 LLMError")
    assert http.calls == 3
