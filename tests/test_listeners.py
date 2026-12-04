"""generate-listeners のテスト。AI はフェイクプロバイダに差し替える。"""

from __future__ import annotations

import json
import random
from datetime import date
from pathlib import Path

import pytest

from ai_otayori_generator.data import DataError
from ai_otayori_generator.listeners import GenerationError, run
from ai_otayori_generator.personality import (
    AGE_DECADES,
    CATCHPHRASE_TYPES,
    GENDERS,
    NAME_MOTIFS,
    NAME_STYLES,
    QUIRK_DIRECTIONS,
    SPEECH_STYLES,
    assign_demographics,
    assign_seed,
)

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
    # 年齢・性別はモデル応答に含めない（コード側の割り当て値が使われる）。
    return {
        "radio_name": radio_name,
        "occupation": "パン屋",
        "district": district,
        "personality": "のんびり屋",
        "quirk": "焼きたてパンの匂いを嗅ぐと、つい小声で実況してしまう",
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
    schema_version: int = 4,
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
        "quirk": "畑の作物に名前を付けて話しかける",
        "catchphrase": "ほれみい",
        "family": [],
        "first_episode": 1,
    }


def test_creates_profiles_logs_and_updates_manifest(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    # 生成は1人ずつ（1人＝1回）なので、応答も1人分ずつ用意する。
    provider = FakeProvider(
        [
            json.dumps({"listeners": [person("新規さんA")]}),
            json.dumps({"listeners": [person("新規さんB")]}),
        ]
    )

    created = run(data_dir, 2, provider, today=TODAY)

    assert created == ["LIS-0001", "LIS-0002"]
    assert provider.calls == 2
    for listener_id in created:
        profile = json.loads(
            (data_dir / "listeners" / listener_id / "profile.json").read_text(encoding="utf-8")
        )
        assert profile["id"] == listener_id
        # 年齢・性別はコード側の割り当て値（候補の範囲内）が入る。
        assert profile["gender"] in GENDERS
        assert isinstance(profile["age"], int)
        assert 10 <= profile["age"] <= 79
        assert profile["quirk"] == "焼きたてパンの匂いを嗅ぐと、つい小声で実況してしまう"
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
    assert provider.calls == 2  # 生成1回 + 再生成1回
    profile = json.loads(
        (data_dir / "listeners" / "LIS-0002" / "profile.json").read_text(encoding="utf-8")
    )
    assert profile["radio_name"] == "新しい名前さん"


def test_assign_demographics_stays_in_range() -> None:
    rng = random.Random(123)
    for _ in range(500):
        demo = assign_demographics(rng)
        assert demo.gender in GENDERS
        assert demo.age // 10 * 10 in AGE_DECADES
        assert 10 <= demo.age <= 79


def test_assign_demographics_is_reproducible_with_seed() -> None:
    first = [assign_demographics(random.Random(99)) for _ in range(1)]
    rng_a, rng_b = random.Random(99), random.Random(99)
    seq_a = [assign_demographics(rng_a) for _ in range(20)]
    seq_b = [assign_demographics(rng_b) for _ in range(20)]
    assert seq_a == seq_b
    assert first[0] == seq_a[0]


def test_model_returned_age_and_gender_are_ignored(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    # モデルが割り当てと違う年齢・性別を返してきても（余分な項目として
    # 混ざってきても）、保存されるのはコード側の割り当て値。
    sneaky = person("紛れ込みさん")
    sneaky["age"] = 3
    sneaky["gender"] = "不明"
    provider = FakeProvider([json.dumps({"listeners": [sneaky]})])

    rng = random.Random(7)
    created = run(data_dir, 1, provider, today=TODAY, rng=rng)

    assert created == ["LIS-0001"]
    assert provider.calls == 1  # 余分な年齢・性別では再生成にならない
    # 割り当ての再現：同じ種からは、個性シード→年齢・性別の順で同じ値になる。
    replay = random.Random(7)
    assign_seed(replay)
    expected = assign_demographics(replay)
    profile = json.loads(
        (data_dir / "listeners" / "LIS-0001" / "profile.json").read_text(encoding="utf-8")
    )
    assert profile["age"] == expected.age
    assert profile["gender"] == expected.gender
    assert profile["age"] != 3
    assert profile["gender"] != "不明"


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


class RecordingProvider(FakeProvider):
    """プロンプトを記録するフェイク（個性シードの確認用）。"""

    def __init__(self, responses: list[str]) -> None:
        super().__init__(responses)
        self.prompts: list[str] = []

    def generate(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return super().generate(prompt)


def test_seed_is_assigned_per_person_and_passed_to_prompt(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    provider = RecordingProvider(
        [
            json.dumps({"listeners": [person("シード確認さんA")]}),
            json.dumps({"listeners": [person("シード確認さんB")]}),
        ]
    )

    created = run(data_dir, 2, provider, today=TODAY, rng=random.Random(0))

    assert created == ["LIS-0001", "LIS-0002"]
    # 1人ずつ呼ばれる（人数分の呼び出し）。
    assert len(provider.prompts) == 2
    pools = (NAME_MOTIFS, NAME_STYLES, SPEECH_STYLES, CATCHPHRASE_TYPES, QUIRK_DIRECTIONS)
    for prompt in provider.prompts:
        # 個性シードの各項目が、プールの中の値でプロンプトに渡っている。
        assert "個性シード" in prompt
        for pool in pools:
            assert any(item in prompt for item in pool)
    # 2人目のプロンプトには、1人目の名前が重なり回避の一覧に入っている。
    assert "シード確認さんA" in provider.prompts[1]
    # 年齢・性別の割り当てもプロンプトに渡っている（1人目分を再現して照合）。
    replay = random.Random(0)
    assign_seed(replay)
    demo = assign_demographics(replay)
    assert "年齢・性別（固定" in provider.prompts[0]
    assert f"年齢: {demo.age}歳" in provider.prompts[0]
    assert f"性別: {demo.gender}" in provider.prompts[0]
