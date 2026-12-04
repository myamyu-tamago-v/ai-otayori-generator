"""AI プロバイダの抽象。

生成プログラムはこの Protocol だけに依存し、具体的な AI サービス
（Gemini など）や将来の MCP サーバー連携は実装クラスを差し替えて足す。
"""

from __future__ import annotations

from typing import Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel

SchemaT = TypeVar("SchemaT", bound=BaseModel)


@runtime_checkable
class ToolProvider(Protocol):
    """テキスト生成プロバイダの最小インターフェース。"""

    def generate(self, prompt: str) -> str:
        """プロンプトを受け取り、生成テキスト（プレーンテキスト）を返す。"""
        ...

    def generate_structured(self, prompt: str, schema: type[SchemaT]) -> SchemaT:
        """スキーマを指定して生成し、検証済みのモデルインスタンスを返す。

        構造化データ（リスナー生成・生活ログ更新など）はこちらを使う。
        応答の形はスキーマで固定され、JSON の読み取り崩れは起きない前提。
        """
        ...
