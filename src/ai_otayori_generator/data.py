"""データリポ（--data-dir）の読み書き。

形式の正本はデータリポの docs/spec.md。ここではその形式だけを扱い、
導出物（residents.md / letters_index.json）は作らない。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import yaml

EXPECTED_SCHEMA_VERSION = 6


class DataError(RuntimeError):
    """データ側の前提が満たされていないときのエラー。"""


@dataclass
class Town:
    """街の設定（データ側 town/town.yaml の内容）。

    フィールド:
        name: 街の名前。
        districts: 地区名の一覧。住民の district はこの中から選ばれる。
        places: 施設・店・学校の名前の一覧。生活ログの「場所」の候補になる。
        seasonal_events: 季節の行事の一覧。
        weather_tendency: 天気の傾向（自由文）。
    """

    name: str
    districts: list[str] = field(default_factory=list)
    places: list[str] = field(default_factory=list)
    seasonal_events: list[str] = field(default_factory=list)
    weather_tendency: str = ""


@dataclass
class DataStore:
    """読み込み済みのデータ一式（--data-dir の中身のスナップショット）。

    フィールド:
        data_dir: データリポのルートパス。
        manifest: manifest.json の内容。schema_version や採番カウンタを含む辞書。
        town: 街の設定（Town）。
        profiles: 既存住民の profile.json の内容（辞書）の一覧。
    """

    data_dir: Path
    manifest: dict
    town: Town
    profiles: list[dict]

    @property
    def next_listener_number(self) -> int:
        return int(self.manifest["next_listener_id"])

    @property
    def next_episode(self) -> int:
        return int(self.manifest["next_episode"])


def format_listener_id(number: int) -> str:
    return f"LIS-{number:04d}"


def _district_name(entry: object) -> str:
    if isinstance(entry, dict):
        return str(entry.get("name", ""))
    return str(entry)


def load_data(data_dir: Path) -> DataStore:
    manifest_path = data_dir / "manifest.json"
    if not manifest_path.exists():
        raise DataError(f"manifest.json がありません: {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    version = manifest.get("schema_version")
    if version != EXPECTED_SCHEMA_VERSION:
        raise DataError(
            f"schema_version が合いません（期待: {EXPECTED_SCHEMA_VERSION}, 実際: {version}）。"
            "データ形式の移行が必要です"
        )

    town_path = data_dir / "town" / "town.yaml"
    if not town_path.exists():
        raise DataError(f"town/town.yaml がありません: {town_path}")
    raw_town = yaml.safe_load(town_path.read_text(encoding="utf-8")) or {}
    districts = [_district_name(d) for d in raw_town.get("districts") or []]
    places: list[str] = []
    for key in ("facilities", "shops", "schools"):
        places.extend(str(p) for p in raw_town.get(key) or [])
    town = Town(
        name=str(raw_town.get("name") or manifest.get("town_name", "")),
        districts=[d for d in districts if d],
        places=places,
        seasonal_events=[str(e) for e in raw_town.get("seasonal_events") or []],
        weather_tendency=str(raw_town.get("weather_tendency") or ""),
    )

    profiles: list[dict] = []
    listeners_dir = data_dir / "listeners"
    if listeners_dir.exists():
        for profile_path in sorted(listeners_dir.glob("*/profile.json")):
            profiles.append(json.loads(profile_path.read_text(encoding="utf-8")))

    return DataStore(data_dir=data_dir, manifest=manifest, town=town, profiles=profiles)


def distribution_summary(profiles: list[dict]) -> str:
    """既存住民の分布サマリ（年代・性別・職業・地区・ラジオネーム一覧）をテキストにする。"""
    if not profiles:
        return "既存住民はまだいません（今回が初回生成です）。"
    decades: dict[str, int] = {}
    genders: dict[str, int] = {}
    occupations: dict[str, int] = {}
    districts: dict[str, int] = {}
    names: list[str] = []
    for p in profiles:
        age = p.get("age")
        if isinstance(age, int):
            label = f"{age // 10 * 10}代"
            decades[label] = decades.get(label, 0) + 1
        gender = str(p.get("gender", ""))
        if gender:
            genders[gender] = genders.get(gender, 0) + 1
        occupation = str(p.get("occupation", ""))
        if occupation:
            occupations[occupation] = occupations.get(occupation, 0) + 1
        district = str(p.get("district", ""))
        if district:
            districts[district] = districts.get(district, 0) + 1
        names.append(f"{p.get('id', '?')}「{p.get('radio_name', '')}」")

    def counts(d: dict[str, int]) -> str:
        return "、".join(f"{k}: {v}人" for k, v in sorted(d.items())) or "なし"

    return "\n".join(
        [
            f"既存住民: {len(profiles)}人",
            f"年代分布: {counts(decades)}",
            f"性別分布: {counts(genders)}",
            f"職業分布: {counts(occupations)}",
            f"地区分布: {counts(districts)}",
            f"既存住民のIDとラジオネーム: {'、'.join(names)}",
        ]
    )


def save_manifest(store: DataStore) -> None:
    """manifest.json を現在の内容で書き出す（採番カウンタの確定はここ）。"""
    (store.data_dir / "manifest.json").write_text(
        json.dumps(store.manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def load_life_logs(data_dir: Path, listener_id: str) -> list[dict]:
    """1人分の生活ログ（life_log.jsonl）を全行読む。無ければ空リスト。"""
    path = data_dir / "listeners" / listener_id / "life_log.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def write_life_logs(data_dir: Path, listener_id: str, logs: list[dict]) -> None:
    """1人分の生活ログを全行書き出す（追記・used_in_letter の更新は丸ごと書き直す）。"""
    path = data_dir / "listeners" / listener_id / "life_log.jsonl"
    lines = [json.dumps(log, ensure_ascii=False) for log in logs]
    path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def write_listener_records(store: DataStore, listeners: list[dict]) -> None:
    """生成済みリスナー（profile と life_log の dict）を書き出す。manifest は触らない。"""
    for item in listeners:
        profile = item["profile"]
        listener_dir = store.data_dir / "listeners" / profile["id"]
        listener_dir.mkdir(parents=True, exist_ok=False)
        (listener_dir / "profile.json").write_text(
            json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        write_life_logs(store.data_dir, profile["id"], item["life_logs"])


def write_listeners(store: DataStore, listeners: list[dict]) -> None:
    """生成済みリスナーを一括で書き出し、manifest の採番カウンタを前進させる。

    呼び出し側で全員分の生成と検証が終わってから呼ぶこと。
    manifest の更新は最後に行う。
    """
    write_listener_records(store, listeners)
    store.manifest["next_listener_id"] = store.next_listener_number + len(listeners)
    save_manifest(store)


@dataclass
class Letter:
    """おたより1通（letters/<id>.md の中身）。

    フィールド:
        meta: Frontmatter の内容（id, listener_id, radio_name, status, theme,
            created_episode, target_episode, read_at, based_on_log_ids）。
            radio_name は生成時点の書き手のラジオネーム。本文には署名を書かない。
        body: 本文。
    """

    meta: dict
    body: str


def format_letter_id(month: str, seq: int) -> str:
    """おたより ID（L-<YYYYMM>-<3桁連番>）に整形する。"""
    return f"L-{month}-{seq:03d}"


def allocate_letter_ids(manifest: dict, count: int, today: date) -> list[str]:
    """おたより ID を count 件採番し、manifest の letter_counter を前進させる。

    連番は月（YYYYMM）ごとの管理で、月が変わったら 1 から振り直す。
    manifest への反映はメモリ上のみ。ファイルへの書き出しは save_manifest で行う。
    """
    month = today.strftime("%Y%m")
    counter = manifest.get("letter_counter") or {}
    start = int(counter.get("next", 1)) if counter.get("month") == month else 1
    ids = [format_letter_id(month, start + i) for i in range(count)]
    manifest["letter_counter"] = {"month": month, "next": start + count}
    return ids


def render_letter(meta: dict, body: str) -> str:
    """おたよりのファイル内容（Frontmatter＋本文）を組み立てる。"""
    frontmatter = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{frontmatter}\n---\n\n{body.strip()}\n"


def parse_letter(text: str) -> Letter:
    """おたよりのファイル内容を Frontmatter と本文に分解する。"""
    if not text.startswith("---\n"):
        raise DataError("おたよりの Frontmatter がありません")
    end = text.find("\n---\n", 4)
    if end == -1:
        raise DataError("おたよりの Frontmatter が閉じていません")
    meta = yaml.safe_load(text[4:end]) or {}
    if not isinstance(meta, dict) or "id" not in meta:
        raise DataError("おたよりの Frontmatter に id がありません")
    return Letter(meta=meta, body=text[end + 5 :].strip())


def _fill_radio_name(meta: dict, name_by_id: dict[str, str]) -> dict:
    """Frontmatter に radio_name が無ければ、listener_id から profile の名前で補う。

    schema_version 5 より前の旧形式のおたよりが対象。補うときは
    listener_id の直後に挿入し、フィールドの並びを新しい形式と揃える。
    """
    if meta.get("radio_name"):
        return meta
    name = name_by_id.get(str(meta.get("listener_id")), "")
    if not name:
        return meta
    filled: dict = {}
    for key, value in meta.items():
        filled[key] = value
        if key == "listener_id":
            filled["radio_name"] = name
    if "radio_name" not in filled:
        filled["radio_name"] = name
    return filled


def load_letters(store: DataStore) -> list[Letter]:
    """letters/ 配下のおたよりを全件読む（ファイル名順）。

    radio_name を持たない旧形式のおたよりは、listener_id から profile を引いて
    現在のラジオネームで補う（欠落で落とすことはしない）。
    """
    letters_dir = store.data_dir / "letters"
    if not letters_dir.exists():
        return []
    name_by_id = {
        str(profile.get("id")): str(profile.get("radio_name", "")) for profile in store.profiles
    }
    letters: list[Letter] = []
    for path in sorted(letters_dir.glob("*.md")):
        letter = parse_letter(path.read_text(encoding="utf-8"))
        letter.meta = _fill_radio_name(letter.meta, name_by_id)
        letters.append(letter)
    return letters


def write_letter(store: DataStore, letter: Letter) -> None:
    """おたより1通を letters/<id>.md に書き出す（新規・持ち越しの更新とも）。"""
    letters_dir = store.data_dir / "letters"
    letters_dir.mkdir(parents=True, exist_ok=True)
    (letters_dir / f"{letter.meta['id']}.md").write_text(
        render_letter(letter.meta, letter.body), encoding="utf-8"
    )


def write_episode_record(store: DataStore, record: dict) -> None:
    """その回の生成記録を episodes/<episode>.json に書き出す。"""
    episodes_dir = store.data_dir / "episodes"
    episodes_dir.mkdir(parents=True, exist_ok=True)
    path = episodes_dir / f"{record['episode']}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
