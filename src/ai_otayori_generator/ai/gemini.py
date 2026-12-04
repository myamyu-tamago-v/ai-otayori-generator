"""Gemini 実装（google-genai SDK）。

モデル名は環境変数 GEMINI_MODEL で差し替え可能。未指定なら DEFAULT_MODEL。
API キーは環境変数 GEMINI_API_KEY から読む（コードに直書きしない）。

構造化データの生成は Structured Output（response_schema）で受け取る。
以前は JSON モード（response_mime_type のみ）で、本番実行で応答の後ろに
余分な文が付き「JSON として読めませんでした（Extra data）」で落ちたため。

サーバーエラー（5xx）と応答の検証失敗は、一時的な問題として間隔を空けて
最大 MAX_RETRIES 回まで試し直す。4xx など恒常的なエラーは即失敗にする。

無料枠の RPM 制限（429）にも繰り返し当たったため、呼び出しの開始間隔に
最低間隔（ペーシング）を設け、429 は通常より長い間隔で試し直す。
ペーシングの間隔は環境変数 GEMINI_MIN_INTERVAL_SECONDS で調整できる。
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
# 429（レート制限）は回復に時間がかかるため、通常より長い間隔で試し直す。
RATE_LIMIT_DELAYS = (30, 60, 120)

# 呼び出し開始間隔の既定値（秒）。無料枠の Flash Lite は 15 RPM 程度のため、
# 余裕を見て 12 RPM 相当（5秒間隔）を既定にする。速さより確実さ優先。
DEFAULT_MIN_INTERVAL_SECONDS = 5.0

SchemaT = TypeVar("SchemaT", bound=BaseModel)


def _error_status(exc: Exception) -> int | None:
    """例外が HTTP ステータスコードを持っていれば返す。"""
    code = getattr(exc, "code", None)
    return code if isinstance(code, int) else None


def _is_retryable_error(exc: Exception) -> bool:
    """一時的なエラー（429 または 5xx）かどうか。"""
    code = _error_status(exc)
    if code is not None:
        return code == 429 or code >= 500
    return exc.__class__.__name__ == "ServerError"


def _retry_after_seconds(exc: Exception) -> float | None:
    """Retry-After（秒）が例外から取れれば返す。取れなければ None。"""
    value = getattr(exc, "retry_after", None)
    if isinstance(value, (int, float)) and value >= 0:
        return float(value)
    response = getattr(exc, "response", None)
    headers = getattr(response, "headers", None)
    if headers is not None:
        raw = headers.get("Retry-After") or headers.get("retry-after")
        if isinstance(raw, str):
            try:
                seconds = float(raw)
            except ValueError:
                return None
            if seconds >= 0:
                return seconds
    return None


def _retry_delay(exc: Exception, attempt: int) -> float:
    """リトライまでの待機秒数。429 は長めに待ち、Retry-After があれば尊重する。"""
    if _error_status(exc) == 429:
        retry_after = _retry_after_seconds(exc)
        if retry_after is not None:
            return retry_after
        return RATE_LIMIT_DELAYS[attempt]
    return RETRY_DELAYS[attempt]


def _log_retry(exc: Exception, attempt: int, delay: float) -> None:
    """リトライ前の待機を標準出力に出す（公開リポの Actions ログ向け）。

    長い待機の間も処理が進んでいることが分かるようにするための進捗表示。
    出すのは失敗の種別・待機秒数・再試行の回数だけ。プロンプトや応答などの
    中身は出さない。
    """
    status = _error_status(exc)
    if status == 429:
        reason = "レート制限（429）"
    elif status is not None:
        reason = f"サーバーエラー（{status}）"
    elif isinstance(exc, ValidationError):
        reason = "応答の検証失敗"
    else:
        reason = "一時的なエラー"
    print(
        f"Gemini へのリクエストが{reason}のため失敗しました。"
        f"{delay:g} 秒待って再試行します（再試行 {attempt + 1}/{MAX_RETRIES}）",
        flush=True,
    )


def _default_min_interval() -> float:
    """環境変数 GEMINI_MIN_INTERVAL_SECONDS から最低間隔（秒）を決める。"""
    raw = os.environ.get("GEMINI_MIN_INTERVAL_SECONDS")
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return DEFAULT_MIN_INTERVAL_SECONDS


class GeminiProvider:
    """ToolProvider の Gemini 実装。

    フィールド:
        _client: google-genai のクライアント。API キーで初期化する。
        _model: 使用するモデル名。引数 model、環境変数 GEMINI_MODEL、
            DEFAULT_MODEL の順で決まる（model プロパティで参照できる）。
        _sleep: 待機関数。テストで差し替えられるよう注入可能にする。
        _now: 現在時刻（単調時計）の取得関数。テストで差し替えられるよう
            注入可能にする。
        _min_interval: 呼び出し開始間隔の最低値（秒）。引数 min_interval、
            環境変数 GEMINI_MIN_INTERVAL_SECONDS、既定値の順で決まる。
        _last_call_started_at: 前回の API 呼び出しを開始した時刻。
    """

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        *,
        client: object | None = None,
        sleep: Callable[[float], None] | None = None,
        now: Callable[[], float] | None = None,
        min_interval: float | None = None,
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
        self._now = now or time.monotonic
        if min_interval is None:
            min_interval = _default_min_interval()
        self._min_interval = max(0.0, min_interval)
        self._last_call_started_at: float | None = None

    @property
    def model(self) -> str:
        return self._model

    def _pace(self) -> None:
        """前回の呼び出し開始から最低間隔が経つまで待つ（RPM 制限の回避）。"""
        if self._min_interval <= 0:
            return
        started = self._now()
        if self._last_call_started_at is not None:
            wait = self._min_interval - (started - self._last_call_started_at)
            if wait > 0:
                self._sleep(wait)
                started = self._now()
        self._last_call_started_at = started

    def _call(self, prompt: str, config=None):  # noqa: ANN202
        self._pace()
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
                    delay = _retry_delay(exc, attempt)
                    _log_retry(exc, attempt, delay)
                    self._sleep(delay)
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
                delay = _retry_delay(last_error, attempt)
                _log_retry(last_error, attempt, delay)
                self._sleep(delay)
        raise RuntimeError(
            f"Gemini へのリクエストが繰り返し失敗しました: {last_error}"
        ) from last_error
