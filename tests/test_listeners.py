"""generate-listeners のテスト。AI はフェイクプロバイダに差し替える。"""

from __future__ import annotations

import json
import random
import re
from datetime import date
from pathlib import Path

import pytest

from ai_otayori_generator.data import DataError
from ai_otayori_generator.listeners import GenerationError, run
from ai_otayori_generator.personality import (
    AGE_DECADES,
    CATCHPHRASE_TYPES,
    GENDERS,
    HOUSEHOLD_TYPES,
    LOG_GENRES,
    NAME_MOTIFS,
    NAME_STYLES,
    OCCUPATION_CATEGORIES,
    QUIRK_DIRECTIONS,
    QUIRK_GENRE,
    SPEECH_STYLES,
    GenreAllocator,
    RunAllocator,
    assign_demographics,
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
    schema_version: int = 6,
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
        # 地区はコード側の割り当て値（街の地区リスト内）が入る。
        assert profile["district"] in ("プルーニャ", "カーキ")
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
        # 日付と場所はコード側の割り当て：日付は過去14日以内で重ならず、
        # 場所は街の施設・地区の中から入る（モデルの応答値は使われない）。
        dates = {log["date"] for log in logs}
        assert len(dates) == 3
        for log in logs:
            parsed = date.fromisoformat(log["date"])
            assert 0 <= (TODAY - parsed).days < 14
            assert log["place"] in ("中央公園", "プルーニャ", "カーキ")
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
    profile = json.loads(
        (data_dir / "listeners" / "LIS-0001" / "profile.json").read_text(encoding="utf-8")
    )
    # 保存されるのはモデルの紛れ込み値ではなく、コード側の割り当て値の範囲。
    assert profile["age"] != 3
    assert 10 <= profile["age"] <= 79
    assert profile["gender"] != "不明"
    assert profile["gender"] in GENDERS


def test_no_partial_writes_when_generation_fails(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    # 形は正しいが必須項目（quirk）が空で、意味的な検証で落ち続ける候補。
    broken = person("壊れた人")
    broken["quirk"] = ""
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
    # 年齢・性別と、地区・職業カテゴリ・世帯タイプの割り当ても渡っている。
    assert "年齢・性別（固定" in provider.prompts[0]
    assert re.search(r"年齢: \d+歳", provider.prompts[0])
    assert re.search(r"性別: (男性|女性|その他)", provider.prompts[0])
    assert "住む地区: " in provider.prompts[0]
    assert any(c in provider.prompts[0] for c in OCCUPATION_CATEGORIES)
    assert any(h in provider.prompts[0] for h in HOUSEHOLD_TYPES)


def test_district_assignment_prefers_sparse_districts() -> None:
    # 既存住民が10人いる地区と0人の地区では、0人の地区が優先して選ばれる。
    allocator = RunAllocator(
        random.Random(3),
        districts=["プルーニャ", "カーキ"],
        district_counts={"プルーニャ": 10, "カーキ": 0},
        places=[],
    )
    drawn = [allocator.next_district() for _ in range(100)]
    assert drawn.count("カーキ") > drawn.count("プルーニャ")


def test_allocator_avoids_duplicates_within_run() -> None:
    allocator = RunAllocator(
        random.Random(5),
        districts=["プルーニャ", "カーキ"],
        district_counts={},
        places=["中央公園"],
    )
    seeds = [allocator.next_seed() for _ in range(6)]
    # キャッチフレーズの型（プール6種）は6人で重複しない。
    assert len({s.catchphrase_type for s in seeds}) == 6
    # quirk の方向（プール12種）も重複しない。
    assert len({s.quirk_direction for s in seeds}) == 6
    # 職業カテゴリと世帯タイプも、ラン内では重複を避けて割り当てられる。
    categories = [allocator.next_occupation_category(40) for _ in range(5)]
    assert len(set(categories)) == 5
    households = [allocator.next_household_type(40) for _ in range(5)]
    assert len(set(households)) == 5


def test_initial_log_dates_and_places_spread_per_person(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    provider = FakeProvider(
        [json.dumps({"listeners": [person(f"散らばりさん{i}")]}) for i in range(3)]
    )

    created = run(data_dir, 3, provider, today=TODAY, rng=random.Random(11))

    date_sets = []
    all_places: set[str] = set()
    for listener_id in created:
        logs = [
            json.loads(line)
            for line in (data_dir / "listeners" / listener_id / "life_log.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        # 1人の中では日付が重ならず、場所も偏らない。
        assert len({log["date"] for log in logs}) == 3
        date_sets.append(frozenset(log["date"] for log in logs))
        all_places.update(log["place"] for log in logs)
    # 全員が同じ日刻みパターンにはならない。
    assert len(set(date_sets)) >= 2
    # 場所は1か所に集中しない。
    assert len(all_places) >= 2


def test_genre_allocator_avoids_duplicates_and_caps_quirk() -> None:
    allocator = GenreAllocator(random.Random(0))
    total = 0
    quirk = 0
    for _ in range(200):
        batch = allocator.assign_batch(3)
        # バッチ内ではジャンルは重複せず、quirk は最大1件まで。
        assert len(set(batch)) == 3
        assert all(g in LOG_GENRES for g in batch)
        assert batch.count(QUIRK_GENRE) <= 1
        total += len(batch)
        quirk += batch.count(QUIRK_GENRE)
    # ラン全体でも quirk は3割以下。それでいて quirk 自体は出てくる。
    assert quirk * 10 <= total * 3
    assert quirk > 0


def test_initial_logs_have_assigned_genres(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    provider = FakeProvider(
        [json.dumps({"listeners": [person(f"ジャンルさん{i}")]}) for i in range(4)]
    )

    created = run(data_dir, 4, provider, today=TODAY, rng=random.Random(6))

    total = 0
    quirk = 0
    for listener_id in created:
        logs = [
            json.loads(line)
            for line in (data_dir / "listeners" / listener_id / "life_log.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        ]
        genres = [log["genre"] for log in logs]
        # ジャンルはコード側の割り当て値（プール内）が保存され、1人の中では重複しない。
        assert all(g in LOG_GENRES for g in genres)
        assert len(set(genres)) == 3
        assert genres.count(QUIRK_GENRE) <= 1
        total += len(genres)
        quirk += genres.count(QUIRK_GENRE)
    # ラン全体でも quirk は3割以下。
    assert quirk * 10 <= total * 3


def test_related_ids_require_mention_in_event(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path, next_listener_id=2, existing=[existing_profile()])
    newcomer = person("関係さん")
    newcomer["life_logs"] = [
        {
            "days_ago": 0,
            "place": "中央公園",
            "event": "中央公園で既存さんとばったり会って、畑の話を聞いた",
            "feeling": "たのしい",
            "related_listener_ids": ["LIS-0001"],
        },
        {
            "days_ago": 1,
            "place": "中央公園",
            "event": "一人で静かに本を読んだ",
            "feeling": "おちつく",
            "related_listener_ids": ["LIS-0001"],
        },
        {
            "days_ago": 2,
            "place": "中央公園",
            "event": "駅前を散歩した",
            "feeling": "すっきり",
            "related_listener_ids": [],
        },
    ]
    provider = FakeProvider([json.dumps({"listeners": [newcomer]})])

    created = run(data_dir, 1, provider, today=TODAY, rng=random.Random(2))

    assert created == ["LIS-0002"]
    logs = [
        json.loads(line)
        for line in (data_dir / "listeners" / "LIS-0002" / "life_log.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    by_event = {log["event"]: log["related_listener_ids"] for log in logs}
    # 本文でラジオネームに触れている分だけ残り、触れていない分は落ちる。
    assert by_event["中央公園で既存さんとばったり会って、畑の話を聞いた"] == ["LIS-0001"]
    assert by_event["一人で静かに本を読んだ"] == []
    assert by_event["駅前を散歩した"] == []
