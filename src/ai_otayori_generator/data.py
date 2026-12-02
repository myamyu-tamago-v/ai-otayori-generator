"""データリポ（--data-dir）の読み書き。

形式の正本はデータリポの docs/spec.md。ここではその形式だけを扱い、
導出物（residents.md / letters_index.json）は作らない。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

EXPECTED_SCHEMA_VERSION = 2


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


def write_listeners(store: DataStore, listeners: list[dict]) -> None:
    """生成済みリスナー（profile と life_log の dict）を一括で書き出す。

    呼び出し側で全員分の生成と検証が終わってから呼ぶこと。
    manifest の更新は最後に行う。
    """
    for item in listeners:
        profile = item["profile"]
        listener_dir = store.data_dir / "listeners" / profile["id"]
        listener_dir.mkdir(parents=True, exist_ok=False)
        (listener_dir / "profile.json").write_text(
            json.dumps(profile, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        lines = [json.dumps(log, ensure_ascii=False) for log in item["life_logs"]]
        (listener_dir / "life_log.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")

    store.manifest["next_listener_id"] = store.next_listener_number + len(listeners)
    (store.data_dir / "manifest.json").write_text(
        json.dumps(store.manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
