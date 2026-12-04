"""generate-listeners のテスト。AI はフェイクプロバイダに差し替える。"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from ai_otayori_generator.data import DataError
from ai_otayori_generator.listeners import GenerationError, run

TODAY = date(2026, 12, 2)


class FakeProvider:
    """応答を順番に返すフェイク。呼ばれた回数も数える。"""

    def __init__(self, responses: list[str]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def generate(self, prompt: str) -> str:
        self.calls += 1
        if not self._responses:
            raise AssertionError("FakeProvider の応答が足りません")
        return self._responses.pop(0)

    def generate_structured(self, prompt: str, schema):  # noqa: ANN001, ANN202
        # 応答キューにある JSON 文字列を、指定スキーマで検証して返す
        # （Structured Output の挙動を模す）。
        text = self.generate(prompt)
        return schema.model_validate_json(text)


def person(radio_name: str, district: str = "プルーニャ") -> dict:
    return {
        "radio_name": radio_name,
        "age": 34,
        "gender": "女性",
        "occupation": "パン屋",
        "district": district,
        "personality": "のんびり屋",
        "catchphrase": "まあまあ",
        "family": ["母と二人暮らし"],
        "life_logs": [
            {
                "days_ago": i,
                "place": "中央公園",
                "event": f"出来事{i}",
                "feeling": "うれしい",
                "related_listener_ids": [],
            }
            for i in range(3)
        ],
    }


def make_data_dir(
    tmp_path: Path,
    *,
    schema_version: int = 3,
    next_listener_id: int = 1,
    existing: list[dict] | None = None,
) -> Path:
    data_dir = tmp_path / "data"
    (data_dir / "town").mkdir(parents=True)
    (data_dir / "listeners").mkdir()
    manifest = {
        "schema_version": schema_version,
        "town_name": "ティグレタウン",
        "next_episode": 1,
        "next_listener_id": next_listener_id,
    }
    (data_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    (data_dir / "town" / "town.yaml").write_text(
        "name: ティグレタウン\n"
        "districts:\n  - プルーニャ\n  - カーキ\n"
        "facilities:\n  - 中央公園\n"
        "shops: []\nschools: []\nseasonal_events: []\nweather_tendency: 温暖\n",
        encoding="utf-8",
    )
    for profile in existing or []:
        listener_dir = data_dir / "listeners" / profile["id"]
        listener_dir.mkdir()
        (listener_dir / "profile.json").write_text(
            json.dumps(profile, ensure_ascii=False), encoding="utf-8"
        )
    return data_dir


def existing_profile() -> dict:
    return {
        "id": "LIS-0001",
        "radio_name": "既存さん",
        "radio_name_history": [],
        "pending_radio_name": None,
        "radio_name_change_letter_id": None,
        "age": 50,
        "gender": "男性",
        "occupation": "農家",
        "district": "カーキ",
        "personality": "頑固",
        "catchphrase": "ほれみい",
        "family": [],
        "first_episode": 1,
    }


def test_creates_profiles_logs_and_updates_manifest(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    provider = FakeProvider([json.dumps({"listeners": [person("新規さんA"), person("新規さんB")]})])

    created = run(data_dir, 2, provider, today=TODAY)

    assert created == ["LIS-0001", "LIS-0002"]
    for listener_id in created:
        profile = json.loads(
            (data_dir / "listeners" / listener_id / "profile.json").read_text(encoding="utf-8")
        )
        assert profile["id"] == listener_id
        assert profile["gender"] == "女性"
        assert profile["first_episode"] == 1
        assert profile["radio_name_history"] == []
        lines = (
            (data_dir / "listeners" / listener_id / "life_log.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        )
        assert len(lines) == 3
        logs = [json.loads(line) for line in lines]
        assert [log["id"] for log in logs] == ["LOG-0001", "LOG-0002", "LOG-0003"]
        assert all(log["used_in_letter"] is False for log in logs)
        dates = {log["date"] for log in logs}
        assert dates == {"2026-12-02", "2026-12-01", "2026-11-30"}
    manifest = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["next_listener_id"] == 3


def test_schema_version_mismatch_stops(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path, schema_version=1)
    provider = FakeProvider([])

    with pytest.raises(DataError):
        run(data_dir, 1, provider, today=TODAY)

    assert provider.calls == 0
    assert list((data_dir / "listeners").iterdir()) == []


def test_duplicate_radio_name_is_regenerated(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path, next_listener_id=2, existing=[existing_profile()])
    duplicate = person("既存さん")  # 既存と重複
    fixed = person("新しい名前さん")
    provider = FakeProvider(
        [json.dumps({"listeners": [duplicate]}), json.dumps({"listeners": [fixed]})]
    )

    created = run(data_dir, 1, provider, today=TODAY)

    assert created == ["LIS-0002"]
    assert provider.calls == 2  # バッチ1回 + 再生成1回
    profile = json.loads(
        (data_dir / "listeners" / "LIS-0002" / "profile.json").read_text(encoding="utf-8")
    )
    assert profile["radio_name"] == "新しい名前さん"


def test_invalid_gender_is_regenerated(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    invalid = person("性別おかしいさん")
    invalid["gender"] = "不明"
    fixed = person("性別ただしいさん")
    provider = FakeProvider(
        [json.dumps({"listeners": [invalid]}), json.dumps({"listeners": [fixed]})]
    )

    created = run(data_dir, 1, provider, today=TODAY)

    assert created == ["LIS-0001"]
    assert provider.calls == 2
    profile = json.loads(
        (data_dir / "listeners" / "LIS-0001" / "profile.json").read_text(encoding="utf-8")
    )
    assert profile["gender"] == "女性"


def test_no_partial_writes_when_generation_fails(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    # 形は正しいが地区が存在しない（意味的な検証で落ち続ける）候補。
    broken = person("壊れた人", district="存在しない地区")
    provider = FakeProvider([json.dumps({"listeners": [broken]})] * 3)
    manifest_before = (data_dir / "manifest.json").read_text(encoding="utf-8")

    with pytest.raises(GenerationError):
        run(data_dir, 1, provider, today=TODAY)

    # 再生成の上限（2回）まで試してから止まり、データ側には何も残らない。
    assert provider.calls == 3
    assert list((data_dir / "listeners").iterdir()) == []
    assert (data_dir / "manifest.json").read_text(encoding="utf-8") == manifest_before
