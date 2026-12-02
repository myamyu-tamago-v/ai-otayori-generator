"""AI プロバイダの抽象。

生成プログラムはこの Protocol だけに依存し、具体的な AI サービス
（Gemini など）や将来の MCP サーバー連携は実装クラスを差し替えて足す。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class ToolProvider(Protocol):
    """テキスト生成プロバイダの最小インターフェース。"""

    def generate(self, prompt: str) -> str:
        """プロンプトを受け取り、生成テキスト（JSON 文字列を想定）を返す。"""
        ...
