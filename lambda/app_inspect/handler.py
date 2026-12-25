import base64
import json
import os
from typing import Any, Callable

import boto3

from openai import OpenAI
from slack_sdk import WebClient
from slack_sdk.signature import SignatureVerifier

from common.health import write_health
from common.notion_client import NotionClient
from common.observability import Timer, build_context, emit_metric, log_error, log_info

from .components.slack_event_parser import parse_slack_message_event
from .services.config import load_config, load_signing_secret
from .services.inspection_flow import handle_edited_message, handle_new_message
from .services.moderation import run_moderation
from .services.models import InspectEvent, ModerationResult
from .services.violation_detector import uses_bedrock

SERVICE = "app_inspect"

# 設定すると、投稿を SQS に入れてすぐ Slack に返事をし、判定は同じ Lambda が SQS から受けて行う。
# 未設定なら、これまでどおり受け取ったその場で判定する
QUEUE_URL_ENV = "INSPECT_QUEUE_URL"
MAX_RECEIVE_ENV = "INSPECT_MAX_RECEIVE_COUNT"

_sqs_client = None


class RetryableInspectionError(RuntimeError):
    """今回は処理できなかった。SQS に戻して、後でもう一度処理する"""


def _enqueue(queue_url: str, body: str) -> None:
    global _sqs_client
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs")
    _sqs_client.send_message(QueueUrl=queue_url, MessageBody=body)


def _decode_body(event: dict) -> str:
    body = event.get("body", "") or ""
    if event.get("isBase64Encoded"):
        body = base64.b64decode(body).decode("utf-8")
    return body


def _build_moderation_executor(
    context: Any, cfg: Any, notion: NotionClient, team_id: str,
) -> Callable[[str], ModerationResult]:
    def _moderate(text: str) -> ModerationResult:
        log_info(context, action="start_moderation", text_length=len(text))
        inference_timer = Timer()

        if cfg.use_mock_openai:
            is_mock_violation = "違反" in text
            result = ModerationResult(
                is_violation=is_mock_violation,
                severity="medium",
                categories=["mock_test"],
                rationale="[MOCK] 違反ワード検知",
                recommended_reply="[MOCK] 削除を推奨します",
                confidence=0.9,
                article_id="mock_article_123",
                method="Mock",
            )
        else:
            # WS ローカルルール条文を Notion から取得 (失敗しても本体処理は続行)
            extra_articles: list = []
            try:
                ws_page_id = notion.query_workspace_page_id(team_id)
                if ws_page_id:
                    extra_articles = notion.query_workspace_local_rules(ws_page_id)
                    log_info(
                        context, action="local_rules_fetched",
                        team_id=team_id, count=len(extra_articles),
                    )
                else:
                    log_info(
                        context, action="local_rules_skipped",
                        team_id=team_id, reason="no_ws_page_id",
                    )
            except Exception as e:
                log_error(context, action="fetch_local_rules", error=e)

            openai_client = None if uses_bedrock() else OpenAI(api_key=cfg.openai_api_key)
            log_info(context, action="info_text", text=text[:20]) # 違反対象のメッセージ最初の20文字を記録
            
            result = run_moderation(
                openai_client,
                cfg.openai_model,
                text,
                extra_articles=extra_articles,
            )

        emit_metric(context, "InferenceLatencyMs", inference_timer.ms(), unit="Milliseconds")
        return result

    return _moderate


def _process_message(
    body_json: dict, inspect_event: InspectEvent, team_id: str, context: Any, total_timer: Timer,
    notify_undetermined: bool = True,
) -> dict:
    cfg = load_config(team_id)
    slack_client = WebClient(token=cfg.slack_bot_token)

    # 運営者 (松尾研スタッフ) の投稿は監視対象外
    user_id = body_json.get("event", {}).get("user")
    if user_id:
        user_info = slack_client.users_info(user=user_id)
        user_name = user_info.get("user", {}).get("real_name", "")
        if "松尾研" in user_name:
            return {"statusCode": 200, "body": "ignored_admin"}

    notion = NotionClient(
        cfg.notion_api_key,
        cfg.notion_db_id,
        articles_db_id=cfg.notion_articles_db_id,
        ws_list_db_id=cfg.notion_ws_list_db_id,
    )
    moderate_text = _build_moderation_executor(context, cfg, notion, team_id)

    if inspect_event.kind == "new_message":
        response = handle_new_message(
            context=context,
            cfg=cfg,
            inspect_event=inspect_event,
            slack_client=slack_client,
            notion=notion,
            moderate_text=moderate_text,
            notify_undetermined=notify_undetermined,
        )
    else:
        response = handle_edited_message(
            context=context,
            cfg=cfg,
            inspect_event=inspect_event,
            slack_client=slack_client,
            notion=notion,
            moderate_text=moderate_text,
            notify_undetermined=notify_undetermined,
        )

    emit_metric(context, "TotalLatencyMs", total_timer.ms(), unit="Milliseconds")
    write_health(SERVICE, "正常", notion_api_key=cfg.notion_api_key)
    return response


def _handle_sqs_record(record: dict, aws_context: Any) -> None:
    body = record.get("body") or ""
    context = build_context({"body": body}, aws_context, service=SERVICE)
    receive_count = int((record.get("attributes") or {}).get("ApproximateReceiveCount", "1"))
    is_last = receive_count >= int(os.getenv(MAX_RECEIVE_ENV, "5"))
    log_info(context, action="queue_received", receive_count=receive_count, is_last=is_last)

    body_json = json.loads(body)
    team_id = body_json.get("team_id") or context.slack_team_id
    inspect_event = parse_slack_message_event(body_json, default_team_id=team_id)
    if inspect_event is None:
        return

    try:
        response = _process_message(
            body_json, inspect_event, team_id, context, Timer(), notify_undetermined=is_last
        )
    except Exception as e:
        log_error(context, action="queue_process", error=e)
        emit_metric(context, "handler_error", 1)
        write_health(SERVICE, "エラー", str(e))
        raise
    # 結論が出ない・通知できないまま終わらせない。最後の回まで失敗したものは DLQ に残る
    if response["body"] == "error_handled" or (response["body"] == "undetermined" and not is_last):
        raise RetryableInspectionError(response["body"])


def _handle_sqs_event(event: dict, aws_context: Any) -> dict:
    """失敗したメッセージだけを SQS に戻す (ReportBatchItemFailures)"""
    failures = []
    for record in event["Records"]:
        try:
            _handle_sqs_record(record, aws_context)
        except Exception:
            failures.append({"itemIdentifier": record.get("messageId")})
    return {"batchItemFailures": failures}


def _is_sqs_event(event: dict) -> bool:
    records = event.get("Records")
    return bool(records) and records[0].get("eventSource") == "aws:sqs"


def lambda_handler(event: dict, context: Any) -> dict:
    if _is_sqs_event(event):
        return _handle_sqs_event(event, context)

    context = build_context(event, context, service=SERVICE)
    total_timer = Timer()
    log_info(context, action="request_received")
    queue_url = os.getenv(QUEUE_URL_ENV, "")

    try:
        raw_headers = event.get("headers") or {}
        lower_headers = {k.lower(): v for k, v in raw_headers.items()}
        # キューがあるときの送り直しは「前回キューに入れられなかった」ことを示すので捨てない
        if lower_headers.get("x-slack-retry-num") and not queue_url:
            log_info(
                context,
                action="retry_skip",
                retry_num=lower_headers["x-slack-retry-num"],
            )
            return {"statusCode": 200, "body": "ok"}

        body = _decode_body(event)
        headers = event.get("headers") or {}
        verifier = SignatureVerifier(load_signing_secret())
        if not verifier.is_valid_request(body, headers):
            log_info(
                context,
                action="verify_signature",
                result="fail",
                detail="invalid signature",
            )
            return {"statusCode": 401, "body": "invalid signature"}

        try:
            body_json = json.loads(body)
        except Exception as e:
            log_error(context, action="parse_json", error=e)
            return {"statusCode": 400, "body": "invalid json"}

        if body_json.get("type") == "url_verification":
            log_info(context, action="url_verification", result="success")
            return {
                "statusCode": 200,
                "headers": {"Content-Type": "application/json"},
                "body": json.dumps({"challenge": body_json.get("challenge", "")}),
            }

        team_id = body_json.get("team_id") or context.slack_team_id
        if not team_id:
            log_info(context, action="missing_team_id", result="fail")
            return {"statusCode": 400, "body": "missing team_id"}

        inspect_event = parse_slack_message_event(body_json, default_team_id=team_id)
        if inspect_event is None:
            return {"statusCode": 200, "body": "ignored"}

        if queue_url:
            _enqueue(queue_url, body)
            log_info(context, action="enqueued")
            return {"statusCode": 200, "body": "queued"}

        return _process_message(body_json, inspect_event, team_id, context, total_timer)

    except Exception as e:
        log_error(context, action="handler_process", error=e)
        emit_metric(context, "handler_error", 1)
        write_health(SERVICE, "エラー", str(e))
        if queue_url:
            # 200 を返すと Slack が送り直さず、投稿が失われる
            return {"statusCode": 500, "body": "enqueue_failed"}
        return {"statusCode": 200, "body": "error_handled"}
