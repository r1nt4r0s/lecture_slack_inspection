"""Amazon Bedrock (Converse API) を、JSON を返す判定器として呼ぶ薄いラッパー。

- 出力の形は toolChoice で 1 つのツールを強制し、その inputSchema で指定する
  (Bedrock の Nova には OpenAI の response_format に当たる指定が無いため)
- 認証は boto3 の標準の順序に従う (Lambda では実行ロール)。キーはコードに持たない
- スロットリング・一時的なエラーは botocore の再試行に任せる。使い切ったら例外を呼び出し元へ渡す
"""
from __future__ import annotations

import os
from functools import lru_cache
from typing import Any, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

DEFAULT_MODEL_ID = "us.amazon.nova-lite-v1:0"
DEFAULT_REGION = "us-east-1"

# Lambda の制限時間に収まるように、1 回の待ち時間と試行の回数を抑える
CONNECT_TIMEOUT_SECONDS = 3
READ_TIMEOUT_SECONDS = 12
MAX_ATTEMPTS = 3

MAX_OUTPUT_TOKENS = 500
# Nova の仕様では temperature は 0 より大きい値。topK=1 と合わせて、毎回同じ判定に近づける
TEMPERATURE = 0.0001
TOP_K_SAMPLING = 1


class BedrockOutputError(ValueError):
    """呼び出しは成功したが、指定した形の出力が返らなかった"""


def model_id_from_env() -> str:
    return os.environ.get("BEDROCK_MODEL_ID") or DEFAULT_MODEL_ID


@lru_cache
def create_runtime_client(region: Optional[str] = None) -> Any:
    return boto3.client(
        "bedrock-runtime",
        region_name=region or os.environ.get("BEDROCK_REGION") or DEFAULT_REGION,
        config=Config(
            connect_timeout=CONNECT_TIMEOUT_SECONDS,
            read_timeout=READ_TIMEOUT_SECONDS,
            retries={"mode": "standard", "total_max_attempts": MAX_ATTEMPTS},
        ),
    )


def converse_json(
    client: Any,
    *,
    model_id: str,
    user_text: str,
    schema: dict,
    tool_name: str,
    system: Optional[list[dict]] = None,
) -> dict:
    """schema の形の dict を返す。形が得られなければ BedrockOutputError"""
    request: dict[str, Any] = {
        "modelId": model_id,
        "messages": [{"role": "user", "content": [{"text": user_text}]}],
        "inferenceConfig": {"maxTokens": MAX_OUTPUT_TOKENS, "temperature": TEMPERATURE},
        "additionalModelRequestFields": {"inferenceConfig": {"topK": TOP_K_SAMPLING}},
        "toolConfig": {
            "tools": [
                {
                    "toolSpec": {
                        "name": tool_name,
                        "description": "判定の結果を記録する",
                        "inputSchema": {"json": schema},
                    }
                }
            ],
            "toolChoice": {"tool": {"name": tool_name}},
        },
    }
    if system:
        request["system"] = system

    try:
        resp = client.converse(**request)
    except ClientError as e:
        # Nova がツールの出力の形を崩したときのエラー。通信の失敗ではなく、出力が使えない扱いにする
        if e.response.get("Error", {}).get("Code") == "ModelErrorException":
            raise BedrockOutputError(str(e)) from e
        raise
    content = ((resp.get("output") or {}).get("message") or {}).get("content") or []
    for block in content:
        tool_use = block.get("toolUse")
        if tool_use and isinstance(tool_use.get("input"), dict):
            return tool_use["input"]
    raise BedrockOutputError(f"tool output is missing (stopReason={resp.get('stopReason')})")
