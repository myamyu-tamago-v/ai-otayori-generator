"""Gemini 実装（google-genai SDK）。

モデル名は環境変数 GEMINI_MODEL で差し替え可能。未指定なら DEFAULT_MODEL。
API キーは環境変数 GEMINI_API_KEY から読む（コードに直書きしない）。
"""

from __future__ import annotations

import os

# 既定モデルは Flash Lite 系の現行最新（2026-12-02 に Gemini API 公式モデル一覧で確認）。
# Gemini 3.5 Flash-Lite（Stable）。3.8 Flash-Lite は TTS 専用のため対象外。
DEFAULT_MODEL = "gemini-3.5-flash-lite"


class GeminiProvider:
    """ToolProvider の Gemini 実装。

    フィールド:
        _client: google-genai のクライアント。API キーで初期化する。
        _model: 使用するモデル名。引数 model、環境変数 GEMINI_MODEL、
            DEFAULT_MODEL の順で決まる（model プロパティで参照できる）。
    """

    def __init__(self, model: str | None = None, api_key: str | None = None) -> None:
        # SDK の import は生成実行時まで遅らせる（テストでは不要なため）。
        from google import genai

        key = api_key or os.environ.get("GEMINI_API_KEY")
        if not key:
            raise RuntimeError("GEMINI_API_KEY が設定されていません")
        self._client = genai.Client(api_key=key)
        self._model = model or os.environ.get("GEMINI_MODEL") or DEFAULT_MODEL

    @property
    def model(self) -> str:
        return self._model

    def generate(self, prompt: str) -> str:
        response = self._client.models.generate_content(
            model=self._model,
            contents=prompt,
            config={"response_mime_type": "application/json"},
        )
        return response.text or ""
