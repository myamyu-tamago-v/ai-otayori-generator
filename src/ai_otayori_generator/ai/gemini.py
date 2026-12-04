"""Gemini 実装（google-genai SDK）。

モデル名は環境変数 GEMINI_MODEL で差し替え可能。未指定なら DEFAULT_MODEL。
API キーは環境変数 GEMINI_API_KEY から読む（コードに直書きしない）。

構造化データの生成は Structured Output（response_schema）で受け取る。
以前は JSON モード（response_mime_type のみ）で、本番実行で応答の後ろに
余分な文が付き「JSON として読めませんでした（Extra data）」で落ちたため。

サーバーエラー（5xx）と応答の検証失敗は、一時的な問題として間隔を空けて
最大 MAX_RETRIES 回まで試し直す。4xx など恒常的なエラーは即失敗にする。
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import TypeVar

from pydantic import BaseModel, ValidationError

# 既定モデルは Flash Lite 系の現行最新（2026-12-02 に Gemini API 公式モデル一覧で確認）。
# Gemini 3.5 Flash-Lite（Stable）。3.8 Flash-Lite は TTS 専用のため対象外。
DEFAULT_MODEL = "gemini-3.5-flash-lite"

MAX_RETRIES = 3
RETRY_DELAYS = (5, 15, 45)

SchemaT = TypeVar("SchemaT", bound=BaseModel)


def _is_retryable_error(exc: Exception) -> bool:
    """一時的なサーバーエラー（5xx）かどうか。"""
    code = getattr(exc, "code", None)
    if isinstance(code, int):
        return code >= 500
    return exc.__class__.__name__ == "ServerError"


class GeminiProvider:
    """ToolProvider の Gemini 実装。

    フィールド:
        _client: google-genai のクライアント。API キーで初期化する。
        _model: 使用するモデル名。引数 model、環境変数 GEMINI_MODEL、
            DEFAULT_MODEL の順で決まる（model プロパティで参照できる）。
        _sleep: リトライ時の待機関数。テストで差し替えられるよう注入可能にする。
    """

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        *,
        client: object | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        if client is None:
            # SDK の import は生成実行時まで遅らせる（テストでは不要なため）。
            from google import genai

            key = api_key or os.environ.get("GEMINI_API_KEY")
            if not key:
                raise RuntimeError("GEMINI_API_KEY が設定されていません")
            client = genai.Client(api_key=key)
        self._client = client
        self._model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL
        self._sleep = sleep or time.sleep

    @property
    def model(self) -> str:
        return self._model

    def _call(self, prompt: str, config=None):  # noqa: ANN202
        return self._client.models.generate_content(
            model=self._model,
            contents=prompt,
            config=config,
        )

    def generate(self, prompt: str) -> str:
        """プレーンテキストを生成する（おたより本文用。JSON の強制はしない）。"""
        last_error: Exception | None = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = self._call(prompt)
                return response.text or ""
            except Exception as exc:
                if not _is_retryable_error(exc):
                    raise
                last_error = exc
                if attempt < MAX_RETRIES:
                    self._sleep(RETRY_DELAYS[attempt])
        raise RuntimeError(f"Gemini へのリクエストが繰り返し失敗しました: {last_error}")

    def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        """スキーマを指定して生成し、検証済みのモデルインスタンスを返す。

        Structured Output（response_schema）で形を固定する。サーバーエラーと
        応答の検証失敗は一時的な問題として試し直す。
        """
        from google.genai import types

        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schema,
        )
        last_error: Exception | None = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = self._call(prompt, config=config)
                parsed = getattr(response, "parsed", None)
                if parsed is not None:
                    return parsed
                # parsed が無い実装・応答では、テキストをスキーマで検証する。
                return schema.model_validate_json(response.text or "")
            except ValidationError as exc:
                last_error = exc
            except Exception as exc:
                if not _is_retryable_error(exc):
                    raise
                last_error = exc
            if attempt < MAX_RETRIES:
                self._sleep(RETRY_DELAYS[attempt])
        raise RuntimeError(
            f"Gemini へのリクエストが繰り返し失敗しました: {last_error}"
        ) from last_error
