"""Synthetic OpenCode v2 contracts; live subscription access is checked separately."""

import base64
import json

import httpx
import pytest

from navigator.generation import Generator, GenerationError
from navigator.sources import reference


def fixture():
    doc = {"document_id": "synthetic", "version_id": "a" * 64, "name": "Synthetic",
           "sha256": "b" * 64, "warnings": [],
           "blocks": [{"text": "Заявку подают до 16:00.", "locator": {"page": 1}}]}
    ref = reference(doc, 0, 0, len(doc["blocks"][0]["text"]))
    retrieved = {"corpus_revision": "synthetic", "results": [{"citation": ref}]}
    answer = {"result_type": "answered", "summary": [{"text": "Подайте заявку до 16:00.", "citation_ids": ["S1"]}],
              "steps": [], "missing_information": [], "clarifications": [], "conflicts": []}
    return retrieved, answer


def generator(handler):
    return Generator("synthetic-password", model="openai/test-model", backend="opencode",
                     base_url="http://private-server:4097", transport=httpx.MockTransport(handler))


def test_opencode_retains_citation_validation_and_deletes_separate_sessions():
    retrieved, answer = fixture()
    calls, prompts = [], []
    def handler(request):
        assert request.headers["authorization"] == "Basic " + base64.b64encode(b"opencode:synthetic-password").decode()
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/session":
            body = json.loads(request.content)
            assert body["agent"] == "navigator"
            assert body["model"] == {"providerID": "openai", "id": "test-model"}
            assert body["permissions"] == [{"action": "*", "resource": "*", "effect": "deny"}]
            return httpx.Response(200, json={"data": {"id": f"ses_{len(calls)}"}})
        if request.method == "DELETE":
            return httpx.Response(204)
        prompts.append(json.loads(request.content)["prompt"])
        return httpx.Response(200, json={"data": {"text": json.dumps(answer), "cost": 0,
                              "tokens": {"input": 100, "output": 30, "reasoning": 5, "cache": {"read": 20, "write": 0}}}})
    g = generator(handler)
    try:
        for question in ("Когда подать?", "Во сколько подать?"):
            result = g.answer(question, retrieved)
            assert result["citations"] == [retrieved["results"][0]["citation"]]
            assert result["summary"][0]["citation_ids"] == [retrieved["results"][0]["citation"]["source_id"]]
            assert result["usage"] == {"prompt_tokens": 120, "completion_tokens": 35}
    finally:
        g.close()
    assert "Когда подать?" in prompts[0] and "Когда подать?" not in prompts[1]
    assert "Во сколько подать?" in prompts[1]
    assert [path for method, path in calls if method == "DELETE"] == ["/api/session/ses_1", "/api/session/ses_4"]


@pytest.mark.parametrize("failure", ["rate_limit", "server_error", "invalid_structure", "unknown_citation", "timeout"])
def test_opencode_failure_is_a_technical_error_and_session_is_cleaned(failure):
    retrieved, answer = fixture()
    deleted = []
    def handler(request):
        if request.url.path == "/api/session":
            return httpx.Response(200, json={"data": {"id": "ses_test"}})
        if request.method == "DELETE":
            deleted.append(request.url.path)
            return httpx.Response(204)
        if failure == "timeout":
            raise httpx.ReadTimeout("Synthetic timeout", request=request)
        if failure in ("rate_limit", "server_error"):
            return httpx.Response(429 if failure == "rate_limit" else 503)
        if failure == "unknown_citation":
            answer["summary"][0]["citation_ids"] = ["invented"]
        return httpx.Response(200, json={"data": {"text": "{}" if failure == "invalid_structure" else json.dumps(answer),
                                                 "tokens": {"input": 10, "output": 10}}})
    g = generator(handler)
    try:
        with pytest.raises(GenerationError):
            g.answer("Когда подать?", retrieved)
    finally:
        g.close()
    assert deleted


def test_opencode_mail_intent_uses_the_same_isolation():
    deleted = []
    def handler(request):
        if request.url.path == "/api/session":
            return httpx.Response(200, json={"data": {"id": "ses_mail"}})
        if request.method == "DELETE":
            deleted.append(True)
            return httpx.Response(204)
        assert "subject" in json.loads(request.content)["prompt"]
        return httpx.Response(200, json={"data": {"text": '{"question":null}', "tokens": {"input": 10, "output": 4}}})
    g = generator(handler)
    try:
        assert g.classify_mail("Спасибо", "Вопросов нет").question is None
    finally:
        g.close()
    assert deleted == [True]
