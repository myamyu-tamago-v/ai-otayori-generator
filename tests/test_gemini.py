"""GeminiProvider のテスト。クライアントはスタブに差し替え、待機もしない。"""

from __future__ import annotations

import pytest

from ai_otayori_generator.ai.gemini import GeminiProvider
from ai_otayori_generator.ai.schemas import ListenerBatch


class StubResponse:
    def __init__(self, *, parsed=None, text: str = "") -> None:  # noqa: ANN001
        self.parsed = parsed
        self.text = text


class StubError(Exception):
    """HTTP ステータスコードを持つエラー（genai の APIError を模す）。"""

    def __init__(self, code: int) -> None:
        super().__init__(f"status {code}")
        self.code = code


class StubModels:
    def __init__(self, outcomes: list) -> None:
        self._outcomes = list(outcomes)
        self.calls = 0
        self.configs: list = []

    def generate_content(self, *, model: str, contents: str, config=None):  # noqa: ANN001, ANN202
        self.calls += 1
        self.configs.append(config)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class StubClient:
    def __init__(self, outcomes: list) -> None:
        self.models = StubModels(outcomes)


def make_provider(outcomes: list) -> tuple[GeminiProvider, list[float]]:
    sleeps: list[float] = []
    provider = GeminiProvider(client=StubClient(outcomes), sleep=sleeps.append)
    return provider, sleeps


def test_structured_returns_parsed() -> None:
    batch = ListenerBatch(listeners=[])
    provider, sleeps = make_provider([StubResponse(parsed=batch)])

    result = provider.generate_structured("prompt", ListenerBatch)

    assert result is batch
    assert sleeps == []


def test_structured_retries_on_server_error() -> None:
    batch = ListenerBatch(listeners=[])
    provider, sleeps = make_provider([StubError(503), StubResponse(parsed=batch)])

    result = provider.generate_structured("prompt", ListenerBatch)

    assert result is batch
    assert provider._client.models.calls == 2
    assert sleeps == [5]


def test_structured_retries_on_validation_failure() -> None:
    provider, sleeps = make_provider(
        [
            StubResponse(text="これは JSON ではありません"),
            StubResponse(text='{"listeners": []}'),
        ]
    )

    result = provider.generate_structured("prompt", ListenerBatch)

    assert result == ListenerBatch(listeners=[])
    assert provider._client.models.calls == 2
    assert sleeps == [5]


def test_structured_does_not_retry_client_error() -> None:
    provider, sleeps = make_provider([StubError(400)])

    with pytest.raises(StubError):
        provider.generate_structured("prompt", ListenerBatch)

    assert provider._client.models.calls == 1
    assert sleeps == []


def test_structured_gives_up_after_retries() -> None:
    provider, sleeps = make_provider([StubError(503)] * 4)

    with pytest.raises(RuntimeError):
        provider.generate_structured("prompt", ListenerBatch)

    assert provider._client.models.calls == 4  # 初回＋リトライ3回
    assert sleeps == [5, 15, 45]


def test_generate_is_plain_text_without_json_config() -> None:
    provider, _ = make_provider([StubResponse(text="おたより本文")])

    assert provider.generate("prompt") == "おたより本文"
    # 本文生成では JSON を強制する config を渡さない。
    assert provider._client.models.configs == [None]


def test_generate_retries_on_server_error() -> None:
    provider, sleeps = make_provider([StubError(503), StubResponse(text="本文")])

    assert provider.generate("prompt") == "本文"
    assert sleeps == [5]
