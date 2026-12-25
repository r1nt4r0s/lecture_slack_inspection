"""Bedrock を使う 2 つの方式。boto3 の Stubber で、送る内容が Converse API の形に合うことも確かめる"""
import boto3
import pytest
from botocore.stub import ANY, Stubber

from app_batch.services import config as batch_config
from app_inspect.services import config as inspect_config
from app_inspect.services.violation_detector import ViolationDetector

MODEL = "us.amazon.nova-lite-v1:0"


def _tool_response(payload):
    return {
        "output": {"message": {"role": "assistant", "content": [
            {"toolUse": {"toolUseId": "t1", "name": "x", "input": payload}}]}},
        "stopReason": "tool_use",
        "usage": {"inputTokens": 1, "outputTokens": 1, "totalTokens": 2},
        "metrics": {"latencyMs": 1},
    }


TEXT_ONLY = {**_tool_response({}), "output": {"message": {"role": "assistant", "content": [{"text": "safe です"}]}}}
EXPECTED = {
    "modelId": MODEL, "messages": ANY, "inferenceConfig": ANY,
    "additionalModelRequestFields": ANY, "toolConfig": ANY,
}


@pytest.fixture
def bedrock(monkeypatch):
    monkeypatch.setenv("BEDROCK_MODEL_ID", MODEL)
    client = boto3.client("bedrock-runtime", region_name="us-east-1",
                          aws_access_key_id="x", aws_secret_access_key="x")
    with Stubber(client) as stub:
        yield client, stub
        stub.assert_no_pending_responses()


def _detect(client, mode, extra=None):
    return ViolationDetector(None, "unused", detection_mode=mode, bedrock_client=client).detect("投稿", extra)


def test_baseline_runs_both_stages_of_route_b(bedrock):
    client, stub = bedrock
    stub.add_response("converse", _tool_response(
        {"decision": "warn", "candidates": ["11-v", "11-xiii"], "reason": "r1"}), EXPECTED)
    stub.add_response("converse", _tool_response({"article_id": "11-xiii", "reason": "r2"}), EXPECTED)

    r = _detect(client, "bedrock_b")

    assert (r.is_violation, r.article_id, r.method) == (True, "11-xiii", "Bedrock-B")


def test_baseline_unknown_decision_is_an_error_not_safe(bedrock):
    client, stub = bedrock
    stub.add_response("converse", _tool_response({"decision": "maybe"}), EXPECTED)

    assert _detect(client, "bedrock_b").reason.startswith("LLM判定エラー")


def test_improved_uses_one_call_with_cached_common_prompt(bedrock):
    client, stub = bedrock
    stub.add_response("converse", _tool_response(
        {"summary": "要約", "act": "account_sharing", "certainty": "low"}),
        {**EXPECTED, "system": ANY})

    r = _detect(client, "bedrock")

    assert (r.is_violation, r.article_id, r.method) == (True, "reg-3", "Bedrock")
    assert "要約" in r.reason


def test_improved_puts_local_rules_after_the_cache_point(mocker):
    client = mocker.MagicMock()
    client.converse.return_value = _tool_response(
        {"summary": "", "act": "local_rule:ws-1", "certainty": "high"})

    r = _detect(client, "bedrock", [{"id": "ws-1", "article": "独自", "content": "独自ルール"}])

    system = client.converse.call_args.kwargs["system"]
    assert [next(iter(b)) for b in system] == ["text", "cachePoint", "text"]
    assert r.article_id == "ws-1"


@pytest.mark.parametrize("first", [
    TEXT_ONLY,
    _tool_response({"summary": "", "act": "unknown", "certainty": "high"}),
])
def test_improved_falls_back_to_route_b_when_output_is_unusable(bedrock, first):
    client, stub = bedrock
    stub.add_response("converse", first, {**EXPECTED, "system": ANY})
    stub.add_response("converse", _tool_response(
        {"decision": "safe", "candidates": [], "reason": "r"}), EXPECTED)

    r = _detect(client, "bedrock")

    assert (r.is_violation, r.method) == (False, "Bedrock-fallback")


@pytest.mark.parametrize("mode", ["bedrock_b", "bedrock"])
def test_throttling_is_reported_as_an_error(bedrock, mode):
    client, stub = bedrock
    stub.add_client_error("converse", "ThrottlingException")

    assert _detect(client, mode).reason.startswith("LLM判定エラー")


@pytest.mark.parametrize("module", [inspect_config, batch_config])
@pytest.mark.parametrize("mode,reads_key", [("bedrock", False), ("decisions", True)])
def test_openai_key_is_read_only_when_openai_is_used(mocker, monkeypatch, module, mode, reads_key):
    monkeypatch.setenv("DETECTION_MODE", mode)
    get_secret = mocker.patch.object(module, "get_secret", return_value="s")
    mocker.patch.object(module, "get_parameter_by_name", return_value="p")

    module.load_config("T1")

    assert (mocker.call("OPENAI_API_KEY_PARAM_NAME") in get_secret.call_args_list) is reads_key


def test_malformed_tool_output_error_falls_back_to_route_b(bedrock):
    client, stub = bedrock
    stub.add_client_error("converse", "ModelErrorException")
    stub.add_response("converse", _tool_response(
        {"decision": "safe", "candidates": [], "reason": "r"}), EXPECTED)

    assert _detect(client, "bedrock").method == "Bedrock-fallback"


@pytest.mark.parametrize("second,warns", [
    (_tool_response({"quote": "q", "decision": "not_decided"}), False),
    (_tool_response({"quote": "q", "decision": "decided"}), True),
    (TEXT_ONLY, True),
])
def test_permission_question_is_double_checked(bedrock, second, warns):
    client, stub = bedrock
    stub.add_response("converse", _tool_response(
        {"summary": "s", "act": "account_sharing", "asks_permission": "yes", "certainty": "high"}),
        {**EXPECTED, "system": ANY})
    stub.add_response("converse", second, {**EXPECTED, "system": ANY})

    assert _detect(client, "bedrock").is_violation is warns


def test_failed_double_check_is_an_error_not_safe(bedrock):
    client, stub = bedrock
    stub.add_response("converse", _tool_response(
        {"summary": "s", "act": "account_sharing", "asks_permission": "yes", "certainty": "high"}),
        {**EXPECTED, "system": ANY})
    stub.add_client_error("converse", "ThrottlingException")

    assert _detect(client, "bedrock").reason.startswith("LLM判定エラー")
