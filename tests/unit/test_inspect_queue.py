"""app_inspect: 判定できなかったときの扱いと、SQS を挟む経路"""
import json

import pytest

import app_inspect.handler as handler
from app_inspect.services.models import ModerationResult

QUEUE_URL = "https://sqs.example.com/queue"


def _result(**kw) -> ModerationResult:
    base = dict(is_violation=False, severity="low", categories=[], rationale="", recommended_reply="")
    return ModerationResult(**{**base, **kw})


UNDETERMINED = _result(undetermined=True)
VIOLATION = _result(is_violation=True, severity="high", rationale="理由", article_id="11-xiii")

NEW = {"type": "message", "text": "投稿", "channel": "C1", "ts": "123.4", "user": "U1"}
EDITED = {
    "type": "message", "subtype": "message_changed", "channel": "C1",
    "message": {"text": "編集後", "ts": "123.4", "user": "U1"},
    "previous_message": {"text": "編集前", "ts": "123.4", "user": "U1"},
}


def _body(ev) -> str:
    return json.dumps({"type": "event_callback", "team_id": "T1", "event_id": "E1", "event": ev})


def _http(ev, headers=None) -> dict:
    return {"body": _body(ev), "headers": {"content-type": "application/json", **(headers or {})}}


def _sqs(ev, receive_count=1) -> dict:
    return {"Records": [{
        "eventSource": "aws:sqs", "messageId": "m1", "body": _body(ev),
        "attributes": {"ApproximateReceiveCount": str(receive_count)},
    }]}


@pytest.fixture
def services(mock_external_services, mock_config, mocker, monkeypatch):
    monkeypatch.delenv("INSPECT_QUEUE_URL", raising=False)
    mock_external_services["signature"].is_valid_request.return_value = True
    mock_external_services["slack"].users_info.return_value = {"user": {"real_name": "受講生", "profile": {}}}
    mock_external_services["slack"].chat_getPermalink.return_value = {"permalink": "https://slack.example/p1"}
    mocker.patch("app_inspect.handler.write_health")
    mock_external_services["moderate"] = mocker.patch("app_inspect.handler.run_moderation")
    mock_external_services["sqs"] = mocker.MagicMock()
    monkeypatch.setattr(handler, "_sqs_client", mock_external_services["sqs"])
    return mock_external_services


@pytest.mark.parametrize("ev", [NEW, EDITED])
def test_undetermined_is_notified_and_never_closes_record(services, ev):
    services["moderate"].return_value = UNDETERMINED

    resp = handler.lambda_handler(_http(ev), None)

    assert resp["body"] == "undetermined"
    text = services["slack"].chat_postMessage.call_args.kwargs["text"]
    assert "自動で判定できませんでした" in text and "https://slack.example/p1" in text
    services["notion"].mark_closed_by_edit.assert_not_called()
    services["notion"].create_violation_log.assert_not_called()


def test_undetermined_notice_survives_permalink_failure(services):
    services["moderate"].return_value = UNDETERMINED
    services["slack"].chat_getPermalink.side_effect = RuntimeError("ratelimited")

    handler.lambda_handler(_http(NEW), None)

    assert "123.4" in services["slack"].chat_postMessage.call_args.kwargs["text"]


def test_with_queue_acks_without_judging(services, monkeypatch):
    monkeypatch.setenv("INSPECT_QUEUE_URL", QUEUE_URL)

    resp = handler.lambda_handler(_http(NEW), None)

    assert resp == {"statusCode": 200, "body": "queued"}
    services["sqs"].send_message.assert_called_once_with(QueueUrl=QUEUE_URL, MessageBody=_body(NEW))
    services["moderate"].assert_not_called()


def test_with_queue_slack_retry_is_accepted(services, monkeypatch):
    monkeypatch.setenv("INSPECT_QUEUE_URL", QUEUE_URL)

    resp = handler.lambda_handler(_http(NEW, {"x-slack-retry-num": "1"}), None)

    assert resp["body"] == "queued"


def test_with_queue_rejects_invalid_signature(services, monkeypatch):
    monkeypatch.setenv("INSPECT_QUEUE_URL", QUEUE_URL)
    services["signature"].is_valid_request.return_value = False

    assert handler.lambda_handler(_http(NEW), None)["statusCode"] == 401
    services["sqs"].send_message.assert_not_called()


def test_enqueue_failure_returns_500_so_slack_retries(services, monkeypatch):
    monkeypatch.setenv("INSPECT_QUEUE_URL", QUEUE_URL)
    services["sqs"].send_message.side_effect = RuntimeError("sqs down")

    assert handler.lambda_handler(_http(NEW), None)["statusCode"] == 500


def test_worker_sends_violation_alert(services):
    services["moderate"].return_value = VIOLATION
    services["slack"].chat_postMessage.return_value = {"ok": True, "ts": "1"}

    assert handler.lambda_handler(_sqs(NEW), None) == {"batchItemFailures": []}
    services["notion"].create_violation_log.assert_called_once()


def test_worker_retries_quietly_then_notifies_on_last_attempt(services):
    services["moderate"].return_value = UNDETERMINED

    first = handler.lambda_handler(_sqs(NEW, receive_count=1), None)
    assert first == {"batchItemFailures": [{"itemIdentifier": "m1"}]}
    services["slack"].chat_postMessage.assert_not_called()

    last = handler.lambda_handler(_sqs(NEW, receive_count=5), None)
    assert last == {"batchItemFailures": []}
    services["slack"].chat_postMessage.assert_called_once()


def test_worker_returns_message_when_alert_fails(services):
    services["moderate"].return_value = VIOLATION
    services["slack"].chat_postMessage.side_effect = RuntimeError("slack down")

    assert handler.lambda_handler(_sqs(NEW), None)["batchItemFailures"]
