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

    def __init__(self, code: int, *, retry_after: float | None = None) -> None:
        super().__init__(f"status {code}")
        self.code = code
        self.retry_after = retry_after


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


def make_provider(outcomes: list, **kwargs) -> tuple[GeminiProvider, list[float]]:
    sleeps: list[float] = []
    # 既存のリトライ検証ではペーシングを無効にし、待機はリトライ分だけを見る。
    kwargs.setdefault("min_interval", 0)
    provider = GeminiProvider(client=StubClient(outcomes), sleep=sleeps.append, **kwargs)
    return provider, sleeps


class FakeClock:
    """sleep で時刻が進むフェイクの時計（ペーシング検証用）。"""

    def __init__(self) -> None:
        self.t = 0.0
        self.sleeps: list[float] = []

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.t += seconds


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


def test_generate_retries_on_rate_limit_with_longer_delay() -> None:
    provider, sleeps = make_provider([StubError(429), StubResponse(text="本文")])

    assert provider.generate("prompt") == "本文"
    # 429 の待機（30秒）は 5xx の待機（5秒）より長い。
    assert sleeps == [30]


def test_structured_retries_on_rate_limit() -> None:
    batch = ListenerBatch(listeners=[])
    provider, sleeps = make_provider([StubError(429), StubResponse(parsed=batch)])

    result = provider.generate_structured("prompt", ListenerBatch)

    assert result is batch
    assert sleeps == [30]


def test_rate_limit_gives_up_after_retries() -> None:
    provider, sleeps = make_provider([StubError(429)] * 4)

    with pytest.raises(RuntimeError):
        provider.generate("prompt")

    assert provider._client.models.calls == 4  # 初回＋リトライ3回
    assert sleeps == [30, 60, 120]


def test_rate_limit_respects_retry_after() -> None:
    provider, sleeps = make_provider([StubError(429, retry_after=7), StubResponse(text="本文")])

    assert provider.generate("prompt") == "本文"
    assert sleeps == [7]


def test_pacing_waits_between_calls() -> None:
    clock = FakeClock()
    provider = GeminiProvider(
        client=StubClient([StubResponse(text="a"), StubResponse(text="b"), StubResponse(text="c")]),
        sleep=clock.sleep,
        now=clock.now,
        min_interval=5,
    )

    provider.generate("p1")
    provider.generate("p2")
    provider.generate("p3")

    # 呼び出しが一瞬で終わる場合、2回目以降は間隔分だけ待つ。
    assert clock.sleeps == [5, 5]


def test_pacing_skips_wait_when_interval_already_elapsed() -> None:
    clock = FakeClock()
    provider = GeminiProvider(
        client=StubClient([StubResponse(text="a"), StubResponse(text="b")]),
        sleep=clock.sleep,
        now=clock.now,
        min_interval=5,
    )

    provider.generate("p1")
    clock.t += 10  # 前回の呼び出し開始から十分な時間が経った想定
    provider.generate("p2")

    assert clock.sleeps == []


def test_min_interval_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_MIN_INTERVAL_SECONDS", "2.5")
    provider = GeminiProvider(client=StubClient([]), sleep=lambda _: None)

    assert provider._min_interval == 2.5


def test_min_interval_env_invalid_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_MIN_INTERVAL_SECONDS", "abc")
    provider = GeminiProvider(client=StubClient([]), sleep=lambda _: None)

    assert provider._min_interval == 5.0


def test_retry_prints_progress_without_prompt(capsys: pytest.CaptureFixture[str]) -> None:
    provider, _ = make_provider([StubError(429), StubResponse(text="本文")])

    assert provider.generate("ひみつのプロンプト") == "本文"

    out = capsys.readouterr().out
    # 待機中であることが分かる行が出る（種別と再試行の回数まで）。
    assert "レート制限（429）" in out
    assert "再試行します（再試行 1/3）" in out
    # プロンプトなどの中身は出ない。
    assert "ひみつのプロンプト" not in out


def test_structured_retry_prints_progress(capsys: pytest.CaptureFixture[str]) -> None:
    provider, _ = make_provider(
        [
            StubResponse(text="これは JSON ではありません"),
            StubResponse(text='{"listeners": []}'),
        ]
    )

    provider.generate_structured("prompt", ListenerBatch)

    out = capsys.readouterr().out
    assert "応答の検証失敗" in out
    assert "再試行します" in out
