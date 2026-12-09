import json

import httpx
import pytest

from app import config, llm
from tests.conftest import register_user


@pytest.mark.parametrize("json_mode", [True, False])
def test_challenge_logs_full_reply_before_parsing(client, seeded_topics, monkeypatch, tmp_path, json_mode):
    raw_reply = '  不完整的模型结构\n' + '诊断内容' * 200 + '\n'
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "length", "message": {"content": raw_reply},
        }]})

    make_client = httpx.Client
    monkeypatch.setattr(llm.httpx, "Client", lambda **kw: make_client(transport=httpx.MockTransport(respond), **kw))
    monkeypatch.setattr(config, "LLM_ENABLED", True)
    monkeypatch.setattr(config, "MODEL_API_KEY", "test-key")
    monkeypatch.setattr(config, "LLM_CHALLENGE_JSON_MODE", json_mode)
    monkeypatch.setattr(config, "LLM_CHALLENGE_REPLY_LOG_DIR", tmp_path, raising=False)
    headers = register_user(client)["headers"]
    sid = client.post("/api/sessions", json={"topic_id": "fx-binary"}, headers=headers).json()["id"]
    response = client.post(f"/api/sessions/{sid}/judgment", headers=headers,
                           json={"stance": "oppose", "reason": "独立写下的理由"})

    assert response.status_code == 200
    assert response.json()["state"] == "reason_clarification"
    expected_format = {"type": "json_object"} if json_mode else None
    assert [request.get("response_format") for request in requests] == [expected_format]
    [log] = tmp_path.glob("challenge-reply-*.json")
    content = log.read_text(encoding="utf-8")
    entry = json.loads(content)
    assert entry["stage"] == "opening"
    assert entry["finish_reason"] == "length"
    assert entry["content"] == raw_reply
    assert "独立写下的理由" not in content
    assert "test-key" not in content
