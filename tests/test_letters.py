"""generate-letters のテスト。AI はフェイクプロバイダに差し替える。"""

from __future__ import annotations

import json
import random
import re
from datetime import date
from pathlib import Path

import pytest

from ai_otayori_generator.data import DataError, Letter, load_data, load_letters, parse_letter
from ai_otayori_generator.letters import (
    FREE_THEME,
    LETTER_FORMAT_ASK_HOST,
    LETTER_FORMAT_ASK_LISTENERS,
    LETTER_FORMAT_NORMAL,
    MAX_LETTER_CHARS,
    _select_materials,
    assign_letter_formats,
    carryover_cap,
    generate_letter_body,
    run,
    select_carryovers,
)
from ai_otayori_generator.personality import LOG_GENRES, QUIRK_GENRE

TODAY = date(2026, 12, 10)
LETTER_BODY = (
    "こんにちは、いつも楽しく聞いています。先日、中央公園を散歩していたら、"
    "冬の空気がとても気持ちよくて、思わず深呼吸をしてしまいました。"
    "これからも放送を楽しみにしています。"
)


class FakeProvider:
    """プロンプトの種類を見て応答を返すフェイク。呼ばれた回数も数える。"""

    def __init__(self) -> None:
        self.calls = 0

    def generate(self, prompt: str) -> str:
        self.calls += 1
        if "おたより生成プロンプト" in prompt:
            return LETTER_BODY
        raise AssertionError("想定外のプロンプトが来ました")

    def generate_structured(self, prompt: str, schema):  # noqa: ANN001, ANN202
        self.calls += 1
        if "生活ログ更新プロンプト" in prompt:
            entries = [
                {
                    "days_ago": 0,
                    "place": "中央公園",
                    "event": "新しい出来事",
                    "feeling": "たのしい",
                    "related_listener_ids": [],
                }
            ]
            return schema.model_validate({"entries": entries})
        if "リスナー生成プロンプト" in prompt:
            # 生成は1人ずつ。対象の ID はプロンプトに1つだけ書かれている。
            match = re.search(r"この住民の ID は (LIS-\d{4})", prompt)
            assert match is not None
            return schema.model_validate({"listeners": [person("新規さん")]})
        raise AssertionError("想定外のプロンプトが来ました")


def person(radio_name: str) -> dict:
    return {
        "radio_name": radio_name,
        "age": 34,
        "gender": "女性",
        "occupation": "パン屋",
        "district": "プルーニャ",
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


def profile(listener_id: str, radio_name: str) -> dict:
    return {
        "id": listener_id,
        "radio_name": radio_name,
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


def log(log_id: str, day: str, used: bool) -> dict:
    return {
        "id": log_id,
        "date": day,
        "place": "中央公園",
        "event": f"出来事{log_id}",
        "feeling": "うれしい",
        "related_listener_ids": [],
        "used_in_letter": used,
    }


def make_data_dir(
    tmp_path: Path,
    *,
    schema_version: int = 6,
    letter_counter: dict | None = None,
    carryover_theme: str = "フリーテーマ",
) -> Path:
    """既存住民3人＋既読1通・持ち越し1通があるデータを作る。"""
    data_dir = tmp_path / "data"
    (data_dir / "town").mkdir(parents=True)
    (data_dir / "listeners").mkdir()
    (data_dir / "letters").mkdir()
    (data_dir / "episodes").mkdir()
    manifest = {
        "schema_version": schema_version,
        "town_name": "ティグレタウン",
        "next_episode": 2,
        "next_listener_id": 4,
        "letter_counter": letter_counter or {"month": "202612", "next": 3},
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
    logs_by_id = {
        "LIS-0001": [log("LOG-0001", "2026-12-01", True), log("LOG-0002", "2026-12-05", False)],
        "LIS-0002": [log("LOG-0001", "2026-12-03", False)],
        "LIS-0003": [log("LOG-0001", "2026-11-20", True)],
    }
    for listener_id, logs in logs_by_id.items():
        listener_dir = data_dir / "listeners" / listener_id
        listener_dir.mkdir()
        (listener_dir / "profile.json").write_text(
            json.dumps(profile(listener_id, f"既存さん{listener_id[-1]}"), ensure_ascii=False),
            encoding="utf-8",
        )
        lines = [json.dumps(entry, ensure_ascii=False) for entry in logs]
        (listener_dir / "life_log.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    read_letter = (
        "---\n"
        "id: L-202612-001\n"
        "listener_id: LIS-0001\n"
        "radio_name: 既存さん1\n"
        "status: read\n"
        "theme: フリーテーマ\n"
        "created_episode: 1\n"
        "target_episode: 1\n"
        "read_at: 2026-12-03\n"
        "based_on_log_ids:\n"
        "  - LOG-0001\n"
        "---\n\n読まれたおたより。\n"
    )
    (data_dir / "letters" / "L-202612-001.md").write_text(read_letter, encoding="utf-8")
    # 持ち越しは radio_name を持たない旧形式（schema_version 5 より前）のままにする。
    carryover = (
        read_letter.replace("L-202612-001", "L-202612-002")
        .replace("listener_id: LIS-0001", "listener_id: LIS-0002")
        .replace("radio_name: 既存さん1\n", "")
        .replace("status: read", "status: pending")
        .replace("theme: フリーテーマ", f"theme: {carryover_theme}")
        .replace("read_at: 2026-12-03", "read_at: null")
    )
    (data_dir / "letters" / "L-202612-002.md").write_text(carryover, encoding="utf-8")
    return data_dir


def read_logs(data_dir: Path, listener_id: str) -> list[dict]:
    lines = (
        (data_dir / "listeners" / listener_id / "life_log.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    )
    return [json.loads(line) for line in lines]


def test_full_flow(tmp_path: Path) -> None:
    # 持ち越しはテーマが一致するものだけが取り込まれるため、この回（冬の味覚）の
    # 持ち越しはテーマを合わせて用意する。
    data_dir = make_data_dir(tmp_path, carryover_theme="冬の味覚")
    before = {
        lid: (data_dir / "listeners" / lid / "life_log.jsonl").read_text(encoding="utf-8")
        for lid in ("LIS-0001", "LIS-0002", "LIS-0003")
    }
    before_counts = {lid: len(text.splitlines()) for lid, text in before.items()}
    provider = FakeProvider()

    record = run(
        data_dir,
        provider,
        letters_count=4,
        new_listeners=1,
        log_update_ratio=0.5,
        theme="冬の味覚",
        theme_description="冬においしいものの話",
        today=TODAY,
        rng=random.Random(42),
    )

    # 回の記録：持ち越し1通＋新規3通＝4通、新規リスナーは LIS-0004。
    assert record["episode"] == 2
    assert record["theme"] == "冬の味覚"
    assert record["new_listener_ids"] == ["LIS-0004"]
    assert record["carryover_letter_ids"] == ["L-202612-002"]

    assert record["new_letter_ids"] == ["L-202612-003", "L-202612-004", "L-202612-005"]
    assert record["read_letter_ids"] == []
    writers = record["writer_listener_ids"]
    assert len(writers) == 3
    assert "LIS-0004" in writers  # 新規は必ず書く人に入る
    assert record["logs_added"] >= len(writers)

    # episode 記録ファイルが同じ内容で書かれている。
    saved = json.loads((data_dir / "episodes" / "2.json").read_text(encoding="utf-8"))
    assert saved == record

    # manifest：episode とカウンタが前進する。
    manifest = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["next_episode"] == 3
    assert manifest["next_listener_id"] == 5
    assert manifest["letter_counter"] == {"month": "202612", "next": 6}

    # 持ち越しは今回の対象に取り込まれ、既読は触られない。
    # 旧形式で radio_name が無かった持ち越しは、profile の名前で補われて書き戻される。
    carried = parse_letter((data_dir / "letters" / "L-202612-002.md").read_text(encoding="utf-8"))
    assert carried.meta["status"] == "pending"
    assert carried.meta["target_episode"] == 2
    assert carried.meta["theme"] == "冬の味覚"  # 当時のテーマのまま
    assert carried.meta["radio_name"] == "既存さん2"
    read = parse_letter((data_dir / "letters" / "L-202612-001.md").read_text(encoding="utf-8"))
    assert read.meta["status"] == "read"
    assert read.meta["target_episode"] == 1

    # 新規おたより：Frontmatter が仕様どおりで、材料のログが使用済みになる。
    for letter_id in record["new_letter_ids"]:
        letter_path = data_dir / "letters" / f"{letter_id}.md"
        letter = parse_letter(letter_path.read_text(encoding="utf-8"))
        assert letter.meta["status"] == "pending"
        assert letter.meta["theme"] == "冬の味覚"
        assert letter.meta["created_episode"] == 2
        assert letter.meta["target_episode"] == 2
        assert letter.meta["read_at"] is None
        # ラジオネームは Frontmatter に入り、本文には署名行が付かない。
        writer_profile = json.loads(
            (data_dir / "listeners" / letter.meta["listener_id"] / "profile.json").read_text(
                encoding="utf-8"
            )
        )
        assert letter.meta["radio_name"] == writer_profile["radio_name"]
        assert letter.body == LETTER_BODY
        writer_logs = read_logs(data_dir, letter.meta["listener_id"])
        used = {entry["id"]: entry["used_in_letter"] for entry in writer_logs}
        # 材料は主となる1件だけ。
        assert len(letter.meta["based_on_log_ids"]) == 1
        assert all(used[log_id] for log_id in letter.meta["based_on_log_ids"])

    # 書く人のログは必ず増えている。書いていない既存住民のログは変わらない
    # （既存3人の5割＝2人が更新枠で、書く既存住民がちょうど2人いるため）。
    for listener_id in writers:
        after = read_logs(data_dir, listener_id)
        if listener_id == "LIS-0004":
            assert len(after) >= 4  # 初期3件＋更新分
        else:
            assert len(after) > before_counts[listener_id]
    for listener_id in ("LIS-0001", "LIS-0002", "LIS-0003"):
        if listener_id not in writers:
            after_text = (data_dir / "listeners" / listener_id / "life_log.jsonl").read_text(
                encoding="utf-8"
            )
            assert after_text == before[listener_id]


def test_letter_counter_rolls_over_by_month(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    provider = FakeProvider()

    record = run(
        data_dir,
        provider,
        letters_count=2,
        new_listeners=1,
        today=date(2027, 1, 15),
        rng=random.Random(1),
    )

    # 持ち越し1通があるので新規は1通。月が変わったので連番は 001 から。
    assert record["new_letter_ids"] == ["L-202701-001"]
    manifest = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["letter_counter"] == {"month": "202701", "next": 2}


def test_schema_version_mismatch_stops(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path, schema_version=2)
    provider = FakeProvider()
    manifest_before = (data_dir / "manifest.json").read_text(encoding="utf-8")

    with pytest.raises(DataError):
        run(data_dir, provider, today=TODAY, rng=random.Random(1))

    assert provider.calls == 0
    assert (data_dir / "manifest.json").read_text(encoding="utf-8") == manifest_before
    assert not (data_dir / "episodes" / "2.json").exists()


class MentionlessUpdateProvider(FakeProvider):
    """更新ログで、本文に名前の無い関連付けと割り当て外の日付・場所を返すフェイク。"""

    def generate_structured(self, prompt: str, schema):  # noqa: ANN001, ANN202
        if "生活ログ更新プロンプト" in prompt:
            self.calls += 1
            entries = [
                {
                    "days_ago": 6,
                    "place": "モデルの場所",
                    "event": "一人で静かに本を読んだ",
                    "feeling": "おちつく",
                    "related_listener_ids": ["LIS-0002"],
                }
            ]
            return schema.model_validate({"entries": entries})
        return super().generate_structured(prompt, schema)


def test_log_updates_use_assigned_date_place_and_filter_related(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    provider = MentionlessUpdateProvider()

    record = run(
        data_dir,
        provider,
        letters_count=2,
        new_listeners=0,
        log_update_ratio=0.0,
        today=TODAY,
        rng=random.Random(4),
    )

    writers = record["writer_listener_ids"]
    assert len(writers) == 1
    logs = read_logs(data_dir, writers[0])
    added = logs[-1]
    # 日付と場所はモデルの応答ではなくコード側の割り当てが使われる。
    assert added["place"] != "モデルの場所"
    assert added["place"] in ("中央公園", "プルーニャ", "カーキ")
    parsed = date.fromisoformat(added["date"])
    assert 0 <= (TODAY - parsed).days < 7
    # 本文で相手のラジオネームに触れていない関連付けは落とされる。
    assert added["related_listener_ids"] == []


class LetterOnlyProvider:
    """おたより本文だけを返すフェイク。返す本文は差し替え可能で、プロンプトを記録する。"""

    def __init__(self, bodies: list[str]) -> None:
        self.bodies = list(bodies)
        self.prompts: list[str] = []

    def generate(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if len(self.bodies) > 1:
            return self.bodies.pop(0)
        return self.bodies[0]

    def generate_structured(self, prompt: str, schema):  # noqa: ANN001, ANN202
        raise AssertionError("このテストでは構造化生成は使いません")


def letter_setup(tmp_path: Path):  # noqa: ANN202
    """generate_letter_body 用の store・投稿者・材料を用意する。"""
    data_dir = make_data_dir(tmp_path)
    store = load_data(data_dir)
    writer = next(p for p in store.profiles if p["id"] == "LIS-0001")
    materials = [log("LOG-0002", "2026-12-05", False)]
    return store, writer, materials


def test_letter_body_has_no_signature_appended(tmp_path: Path) -> None:
    store, writer, materials = letter_setup(tmp_path)
    provider = LetterOnlyProvider(["署名のない本文です。"])

    body = generate_letter_body(store, writer, materials, "フリーテーマ", "", provider)

    # 本文は生成されたまま返る。署名行は付かず、ラジオネームも本文に足されない。
    assert body == "署名のない本文です。"
    assert "既存さん1" not in body
    assert len(provider.prompts) == 1


def test_load_letters_fills_missing_radio_name(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    store = load_data(data_dir)

    letters = {letter.meta["id"]: letter for letter in load_letters(store)}

    # Frontmatter に radio_name があるものはその値が使われる。
    assert letters["L-202612-001"].meta["radio_name"] == "既存さん1"
    # 無い旧形式のものは、listener_id から profile のラジオネームで補われる。
    assert letters["L-202612-002"].meta["radio_name"] == "既存さん2"


def test_letter_regenerated_when_too_long(tmp_path: Path) -> None:
    store, writer, materials = letter_setup(tmp_path)
    long_body = "あ" * (MAX_LETTER_CHARS + 1)
    provider = LetterOnlyProvider([long_body, "短い本文です。"])

    body = generate_letter_body(store, writer, materials, "フリーテーマ", "", provider)

    assert body == "短い本文です。"
    assert len(provider.prompts) == 2


def test_letter_accepted_when_still_too_long(tmp_path: Path) -> None:
    store, writer, materials = letter_setup(tmp_path)
    long_body = "あ" * (MAX_LETTER_CHARS + 1)
    provider = LetterOnlyProvider([long_body])

    body = generate_letter_body(store, writer, materials, "フリーテーマ", "", provider)

    # 1回だけ生成し直し、それでも超えたらそのまま採用する。
    assert len(provider.prompts) == 2
    assert body == long_body


def genre_log(log_id: str, day: str, genre: str | None, used: bool = False) -> dict:
    entry = log(log_id, day, used)
    if genre is not None:
        entry["genre"] = genre
    return entry


def test_select_materials_avoids_genre_used_in_episode() -> None:
    logs = [
        genre_log("LOG-0002", "2026-12-05", "家族"),
        genre_log("LOG-0003", "2026-12-01", "食べ物"),
    ]
    # 最新のログでも、その回で使われたジャンルは避けて別のジャンルが選ばれる。
    chosen = _select_materials(logs, {"家族"})
    assert [c["id"] for c in chosen] == ["LOG-0003"]
    # 使われたジャンルが無ければ、従来どおり最新のものが選ばれる。
    chosen = _select_materials(logs, set())
    assert [c["id"] for c in chosen] == ["LOG-0002"]


def test_select_materials_unknown_genre_is_not_blocked() -> None:
    logs = [
        genre_log("LOG-0002", "2026-12-05", None),  # genre の無い旧ログ
        genre_log("LOG-0003", "2026-12-01", "家族"),
    ]
    # 旧ログは「不明」として扱い、選出の妨げにしない（新しい方が選ばれる）。
    chosen = _select_materials(logs, {"家族", "食べ物", "日常の発見"})
    assert [c["id"] for c in chosen] == ["LOG-0002"]


def test_select_materials_quirk_cap() -> None:
    logs = [
        genre_log("LOG-0002", "2026-12-05", QUIRK_GENRE),
        genre_log("LOG-0003", "2026-12-01", "日常の発見"),
    ]
    # 回の最初では quirk は全体の3割を超えるため、他のジャンルが優先される。
    chosen = _select_materials(logs, set(), quirk_letters=0, letters_done=0)
    assert [c["id"] for c in chosen] == ["LOG-0003"]
    # 書き手に quirk のログしか無ければ、止めずにそれを使う。
    chosen = _select_materials(logs[:1], set(), quirk_letters=0, letters_done=0)
    assert [c["id"] for c in chosen] == ["LOG-0002"]


def test_episode_material_genres_diversify(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    # 既存住民のログは全部使用済みにしておく。材料は今回の更新ログだけになる。
    for listener_id in ("LIS-0001", "LIS-0002", "LIS-0003"):
        logs = read_logs(data_dir, listener_id)
        for entry in logs:
            entry["used_in_letter"] = True
        lines = [json.dumps(entry, ensure_ascii=False) for entry in logs]
        (data_dir / "listeners" / listener_id / "life_log.jsonl").write_text(
            "\n".join(lines) + "\n", encoding="utf-8"
        )
    provider = FakeProvider()

    record = run(
        data_dir,
        provider,
        letters_count=4,
        new_listeners=0,
        today=TODAY,
        rng=random.Random(42),
    )

    assert len(record["new_letter_ids"]) == 3
    material_genres = []
    for letter_id in record["new_letter_ids"]:
        letter_text = (data_dir / "letters" / f"{letter_id}.md").read_text(encoding="utf-8")
        letter = parse_letter(letter_text)
        writer_logs = read_logs(data_dir, letter.meta["listener_id"])
        by_id = {entry["id"]: entry for entry in writer_logs}
        material = by_id[letter.meta["based_on_log_ids"][0]]
        # 更新ログにはコード側で割り当てたジャンルが保存されている。
        assert material["genre"] in LOG_GENRES
        material_genres.append(material["genre"])
    # その回のおたよりの材料ジャンルは重ならない。
    assert len(set(material_genres)) == len(material_genres)


def test_letter_prompt_mentions_host_name(tmp_path: Path) -> None:
    store, writer, materials = letter_setup(tmp_path)
    provider = LetterOnlyProvider(["本文です。"])

    generate_letter_body(store, writer, materials, "フリーテーマ", "", provider)
    assert "みゃみゅ玉子" in provider.prompts[0]

    generate_letter_body(
        store, writer, materials, "フリーテーマ", "", provider, host_name="テスト花子"
    )
    assert "テスト花子" in provider.prompts[1]


def test_assign_letter_formats_themed_is_all_normal() -> None:
    # テーマ指定時は問いかけ形式を使わず、全通が通常形式になる。
    formats = assign_letter_formats(9, "怖い話", random.Random(0))
    assert formats == [LETTER_FORMAT_NORMAL] * 9


def test_assign_letter_formats_free_theme_ratio() -> None:
    # フリーテーマでは通常が約1/3の少数派、問いかけが約2/3で交互になる。
    for seed in (0, 1, 42):
        formats = assign_letter_formats(9, FREE_THEME, random.Random(seed))
        assert formats.count(LETTER_FORMAT_NORMAL) == 3
        assert formats.count(LETTER_FORMAT_ASK_HOST) == 3
        assert formats.count(LETTER_FORMAT_ASK_LISTENERS) == 3
        questions = [f for f in formats if f != LETTER_FORMAT_NORMAL]
        assert (
            questions
            == [
                LETTER_FORMAT_ASK_HOST,
                LETTER_FORMAT_ASK_LISTENERS,
            ]
            * 3
        )


def test_assign_letter_formats_deterministic_with_seed() -> None:
    a = assign_letter_formats(10, FREE_THEME, random.Random(7))
    b = assign_letter_formats(10, FREE_THEME, random.Random(7))
    assert a == b
    # 10通では通常3通（約1/3）、問いかけ7通（パーソナリティ宛て4・リスナー宛て3）。
    assert a.count(LETTER_FORMAT_NORMAL) == 3
    assert a.count(LETTER_FORMAT_ASK_HOST) == 4
    assert a.count(LETTER_FORMAT_ASK_LISTENERS) == 3


def test_letter_prompt_mentions_assigned_format(tmp_path: Path) -> None:
    store, writer, materials = letter_setup(tmp_path)
    provider = LetterOnlyProvider(["本文です。"])

    # 既定は通常形式で、プロンプトに形式の指示が渡る。
    generate_letter_body(store, writer, materials, "フリーテーマ", "", provider)
    assert "今回の形式は「通常」です" in provider.prompts[0]

    generate_letter_body(
        store,
        writer,
        materials,
        "フリーテーマ",
        "",
        provider,
        letter_format=LETTER_FORMAT_ASK_LISTENERS,
    )
    assert "今回の形式は「リスナーへの問いかけ」です" in provider.prompts[1]


class RecordingProvider(FakeProvider):
    """おたより生成プロンプトを記録するフェイク。

    新規リスナーは ID ごとに違うラジオネームを返し、複数人を迎えても
    名前が重複しないようにする。
    """

    def __init__(self) -> None:
        super().__init__()
        self.letter_prompts: list[str] = []

    def generate(self, prompt: str) -> str:
        if "おたより生成プロンプト" in prompt:
            self.letter_prompts.append(prompt)
        return super().generate(prompt)

    def generate_structured(self, prompt: str, schema):  # noqa: ANN001, ANN202
        if "リスナー生成プロンプト" in prompt:
            self.calls += 1
            match = re.search(r"この住民の ID は (LIS-\d{4})", prompt)
            assert match is not None
            return schema.model_validate({"listeners": [person(f"新規さん{match.group(1)[-2:]}")]})
        return super().generate_structured(prompt, schema)


def prompt_format(prompt: str) -> str:
    match = re.search(r"今回の形式は「(.+?)」です", prompt)
    assert match is not None
    return match.group(1)


def test_run_assigns_question_formats_in_free_theme(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    provider = RecordingProvider()

    record = run(
        data_dir,
        provider,
        letters_count=6,
        new_listeners=2,
        today=TODAY,
        rng=random.Random(42),
    )

    # 持ち越し1通＋新規5通で、書き手は5人。
    assert len(record["new_letter_ids"]) == 5
    formats = [prompt_format(p) for p in provider.letter_prompts]
    assert len(formats) == 5
    # フリーテーマでは通常が約1/3（2通）、問いかけが約2/3（3通、交互）。
    assert formats.count(LETTER_FORMAT_NORMAL) == 2
    questions = [f for f in formats if f != LETTER_FORMAT_NORMAL]
    assert questions == [
        LETTER_FORMAT_ASK_HOST,
        LETTER_FORMAT_ASK_LISTENERS,
        LETTER_FORMAT_ASK_HOST,
    ]


def test_run_assigns_only_normal_format_when_themed(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    provider = RecordingProvider()

    run(
        data_dir,
        provider,
        letters_count=6,
        new_listeners=2,
        theme="怖い話",
        today=TODAY,
        rng=random.Random(42),
    )

    # テーマ指定時は全通が通常形式（テーマ準拠）になる。
    formats = [prompt_format(p) for p in provider.letter_prompts]
    assert len(formats) == 5
    assert set(formats) == {LETTER_FORMAT_NORMAL}


def test_run_prints_progress_without_private_content(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = make_data_dir(tmp_path)
    provider = FakeProvider()

    run(
        data_dir,
        provider,
        letters_count=4,
        new_listeners=1,
        log_update_ratio=0.5,
        theme="冬の味覚",
        today=TODAY,
        rng=random.Random(42),
    )

    out = capsys.readouterr().out
    # 進捗行：開始・各ステップ・完了が、件数とともに順に出る。
    assert "episode 2 のおたより生成を開始します" in out
    assert "テーマ: 冬の味覚" in out  # テーマは公開ログに出してよい範囲
    assert "新規リスナー 1/1 人目を生成中です" in out
    assert "生活ログを更新中です（1/" in out
    # 持ち越し（フリーテーマ）は今回のテーマ（冬の味覚）と一致しないため見送られる。
    assert "持ち越しのおたより 0 通を今回の対象に取り込みます（テーマ不一致で 1 通を見送り）" in out
    assert "おたより 1/4 通目を生成中です" in out
    assert "おたより 4/4 通目を生成中です" in out
    assert "episode 2 の生成が完了しました" in out
    # Private な中身（ラジオネーム・おたより本文・ログの出来事）は出ない。
    for private in (
        "既存さん1",
        "既存さん2",
        "既存さん3",
        "新規さん",
        LETTER_BODY,
        "新しい出来事",
        "畑の作物に名前を付けて話しかける",  # profile の quirk
    ):
        assert private not in out


def carryover_meta(data_dir: Path, letter_id: str = "L-202612-002") -> dict:
    text = (data_dir / "letters" / f"{letter_id}.md").read_text(encoding="utf-8")
    return parse_letter(text).meta


def add_pending_letter(data_dir: Path, letter_id: str, theme: str = "フリーテーマ") -> None:
    """持ち越し（pending）のおたよりを1通追加する。新規採番と衝突しない ID を使う。"""
    text = (
        "---\n"
        f"id: {letter_id}\n"
        "listener_id: LIS-0002\n"
        "status: pending\n"
        f"theme: {theme}\n"
        "created_episode: 1\n"
        "target_episode: 1\n"
        "read_at: null\n"
        "based_on_log_ids:\n"
        "  - LOG-0001\n"
        "---\n\n持ち越しのおたより。\n"
    )
    (data_dir / "letters" / f"{letter_id}.md").write_text(text, encoding="utf-8")


def test_carryover_taken_when_theme_matches(tmp_path: Path) -> None:
    # テーマ指定あり＋テーマ一致の持ち越し → 取り込まれる。
    data_dir = make_data_dir(tmp_path, carryover_theme="冬の味覚")

    record = run(
        data_dir,
        FakeProvider(),
        letters_count=2,
        new_listeners=0,
        theme="冬の味覚",
        today=TODAY,
        rng=random.Random(3),
    )

    assert record["carryover_letter_ids"] == ["L-202612-002"]
    assert carryover_meta(data_dir)["target_episode"] == 2


def test_carryover_skipped_when_theme_differs(tmp_path: Path) -> None:
    # テーマ指定あり＋テーマ不一致の持ち越し → 取り込まれず、記録にも
    # target_episode にも触らない（pending のまま将来の回に残る）。
    data_dir = make_data_dir(tmp_path)  # 持ち越しはフリーテーマ

    record = run(
        data_dir,
        FakeProvider(),
        letters_count=2,
        new_listeners=0,
        theme="冬の味覚",
        today=TODAY,
        rng=random.Random(3),
    )

    assert record["carryover_letter_ids"] == []
    meta = carryover_meta(data_dir)
    assert meta["status"] == "pending"
    assert meta["target_episode"] == 1


def test_carryover_taken_in_free_theme_when_theme_is_free(tmp_path: Path) -> None:
    # フリーテーマ＋テーマなし（フリーテーマ）の持ち越し → 取り込まれる。
    data_dir = make_data_dir(tmp_path)

    record = run(
        data_dir,
        FakeProvider(),
        letters_count=2,
        new_listeners=0,
        today=TODAY,
        rng=random.Random(3),
    )

    assert record["carryover_letter_ids"] == ["L-202612-002"]
    assert carryover_meta(data_dir)["target_episode"] == 2


def test_carryover_skipped_in_free_theme_when_themed(tmp_path: Path) -> None:
    # フリーテーマ＋テーマ付きの持ち越し → フリーテーマ回にも混ぜない。
    data_dir = make_data_dir(tmp_path, carryover_theme="冬の味覚")

    record = run(
        data_dir,
        FakeProvider(),
        letters_count=2,
        new_listeners=0,
        today=TODAY,
        rng=random.Random(3),
    )

    assert record["carryover_letter_ids"] == []
    assert carryover_meta(data_dir)["target_episode"] == 1


def test_carryover_theme_match_ignores_surrounding_whitespace(tmp_path: Path) -> None:
    # テーマの一致判定は、前後の空白を正規化して比較する。
    data_dir = make_data_dir(tmp_path, carryover_theme="冬の味覚")

    record = run(
        data_dir,
        FakeProvider(),
        letters_count=2,
        new_listeners=0,
        theme=" 冬の味覚 ",
        today=TODAY,
        rng=random.Random(3),
    )

    assert record["carryover_letter_ids"] == ["L-202612-002"]


def test_carryover_cap_calculation() -> None:
    # 上限は生成通数の30%（四捨五入）。
    assert carryover_cap(1) == 0
    assert carryover_cap(2) == 1
    assert carryover_cap(3) == 1
    assert carryover_cap(4) == 1
    assert carryover_cap(5) == 2
    assert carryover_cap(10) == 3
    assert carryover_cap(15) == 5
    assert carryover_cap(20) == 6


def test_select_carryovers_is_random_and_deterministic() -> None:
    # 上限までランダムに選ぶ。同じ種なら同じ結果になる（決定的に検証できる）。
    matched = [Letter(meta={"id": f"L-202612-{number:03d}"}, body="") for number in range(1, 11)]
    first = [letter.meta["id"] for letter in select_carryovers(matched, 3, random.Random(42))]
    second = [letter.meta["id"] for letter in select_carryovers(matched, 3, random.Random(42))]
    assert first == second
    assert len(first) == 3
    assert first == sorted(first)  # 返す並びは ID 順
    # 上限以下なら全部そのまま。
    assert select_carryovers(matched[:2], 3, random.Random(42)) == matched[:2]


def test_carryover_capped_at_30_percent(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    # テーマ一致の持ち越しが上限（5通の30%＝2通）を超える場合は、
    # ランダムに上限までだけ取り込み、残りは pending のまま次回へ残す。
    data_dir = make_data_dir(tmp_path)
    for number in (101, 102, 103, 104):
        add_pending_letter(data_dir, f"L-202612-{number}")

    record = run(
        data_dir,
        FakeProvider(),
        letters_count=5,
        new_listeners=0,
        today=TODAY,
        rng=random.Random(3),
    )

    # 取り込みは上限の2通（種固定で決定的）。新規は残りの3通。
    matched_ids = {"L-202612-002", "L-202612-101", "L-202612-102", "L-202612-103", "L-202612-104"}
    taken_ids = record["carryover_letter_ids"]
    assert len(taken_ids) == 2
    assert set(taken_ids) <= matched_ids
    assert len(record["new_letter_ids"]) == 3
    # 取り込んだ分は target_episode が今回（2）になり、上限で見送った分は触らない。
    for letter_id in matched_ids:
        meta = carryover_meta(data_dir, letter_id)
        assert meta["status"] == "pending"
        assert meta["target_episode"] == (2 if letter_id in taken_ids else 1)
    out = capsys.readouterr().out
    assert (
        "持ち越しのおたより 2 通を今回の対象に取り込みます（上限（通数の30%）で 3 通を見送り）"
        in out
    )


def test_carryover_all_taken_when_under_cap(tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
    # テーマ一致の持ち越しが上限（5通の30%＝2通）以下なら全部取り込む。
    data_dir = make_data_dir(tmp_path)
    add_pending_letter(data_dir, "L-202612-101")

    record = run(
        data_dir,
        FakeProvider(),
        letters_count=5,
        new_listeners=0,
        today=TODAY,
        rng=random.Random(3),
    )

    assert record["carryover_letter_ids"] == ["L-202612-002", "L-202612-101"]
    assert len(record["new_letter_ids"]) == 3
    out = capsys.readouterr().out
    assert "持ち越しのおたより 2 通を今回の対象に取り込みます" in out
    assert "上限" not in out
