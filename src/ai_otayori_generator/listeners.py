"""リスナー生成コマンド（generate-listeners）。

振る舞いの正本は docs/spec-listener.md、データ形式の正本はデータリポの docs/spec.md。

- 既存住民の分布を読んで、偏りをならしながら新規住民をバッチ生成する
- 全員分の生成と検証が終わるまで、データ側には一切書き込まない
- 公開リポのログには件数だけを出す（プロフィールやログ本文は出さない）
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from string import Template

from ai_otayori_generator.ai.gemini import GeminiProvider
from ai_otayori_generator.ai.provider import ToolProvider
from ai_otayori_generator.data import (
    DataError,
    DataStore,
    distribution_summary,
    format_listener_id,
    load_data,
    write_listeners,
)

BATCH_SIZE = 5
GENDERS = ("男性", "女性", "その他")
INITIAL_LOG_COUNT = 3
INITIAL_LOG_WINDOW_DAYS = 14
MAX_REGENERATION = 2

PROMPT_PATH = Path(__file__).resolve().parents[2] / "prompts" / "generate_listeners.md"


class GenerationError(RuntimeError):
    """生成が完了できなかったときのエラー（データ側は変更されていない）。"""


def normalize_radio_name(name: str) -> str:
    """ラジオネームの表記ゆれを吸収した比較用文字列にする。"""
    normalized = unicodedata.normalize("NFKC", name).casefold()
    return re.sub(r"[\s\-_・]", "", normalized)


def _town_section(store: DataStore) -> str:
    town = store.town
    lines = [f"街の名前: {town.name}"]
    lines.append(f"地区リスト: {'、'.join(town.districts)}")
    if town.places:
        lines.append(f"施設・店・学校: {'、'.join(town.places)}")
    if town.seasonal_events:
        lines.append(f"季節の行事: {'、'.join(town.seasonal_events)}")
    if town.weather_tendency:
        lines.append(f"天気の傾向: {town.weather_tendency}")
    return "\n".join(lines)


def build_prompt(
    store: DataStore,
    count: int,
    batch_ids: list[str],
    extra_instructions: str = "",
) -> str:
    template = Template(PROMPT_PATH.read_text(encoding="utf-8"))
    return template.substitute(
        town_section=_town_section(store),
        distribution=distribution_summary(store.profiles),
        count=count,
        batch_ids="、".join(batch_ids),
        extra_instructions=extra_instructions,
    )


def _parse_response(text: str) -> list[dict]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GenerationError(f"AI の応答が JSON として読めませんでした: {exc}") from exc
    if not isinstance(data, list):
        raise GenerationError("AI の応答が JSON 配列ではありませんでした")
    return data


def validate_candidate(
    raw: dict,
    store: DataStore,
    taken_names: set[str],
    known_ids: set[str],
) -> list[str]:
    """生成候補1人分の検証。問題点のリストを返す（空なら合格）。"""
    problems: list[str] = []
    if not isinstance(raw, dict):
        return ["形式がオブジェクトではありません"]
    for key in ("radio_name", "occupation", "district", "personality", "catchphrase"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            problems.append(f"{key} が空です")
    age = raw.get("age")
    if not isinstance(age, int) or not (0 <= age <= 120):
        problems.append("age が不正です")
    if raw.get("gender") not in GENDERS:
        problems.append("gender が「男性」「女性」「その他」のいずれかではありません")
    if not isinstance(raw.get("family"), list):
        problems.append("family が配列ではありません")
    district = raw.get("district")
    if isinstance(district, str) and district not in store.town.districts:
        problems.append("district が街の地区リストにありません")
    name = raw.get("radio_name")
    if isinstance(name, str) and normalize_radio_name(name) in taken_names:
        problems.append("radio_name が既存または生成済みと重複しています")
    logs = raw.get("life_logs")
    if not isinstance(logs, list) or len(logs) != INITIAL_LOG_COUNT:
        problems.append(f"life_logs は {INITIAL_LOG_COUNT} 件ちょうど必要です")
    else:
        for log in logs:
            if not isinstance(log, dict):
                problems.append("life_logs の要素がオブジェクトではありません")
                break
            for key in ("place", "event", "feeling"):
                if not isinstance(log.get(key), str) or not log[key].strip():
                    problems.append(f"life_logs の {key} が空です")
            days_ago = log.get("days_ago")
            if not isinstance(days_ago, int) or not (0 <= days_ago < INITIAL_LOG_WINDOW_DAYS):
                problems.append("life_logs の days_ago が範囲外です")
            related = log.get("related_listener_ids") or []
            if not isinstance(related, list) or any(r not in known_ids for r in related):
                problems.append("related_listener_ids に未知の ID があります")
    return problems


def _to_records(
    raw: dict,
    listener_id: str,
    first_episode: int,
    today: date,
) -> dict:
    """検証済みの候補を、データ形式（profile / life_log 行）の dict に変換する。"""
    profile = {
        "id": listener_id,
        "radio_name": raw["radio_name"],
        "radio_name_history": [],
        "pending_radio_name": None,
        "radio_name_change_letter_id": None,
        "age": raw["age"],
        "gender": raw["gender"],
        "occupation": raw["occupation"],
        "district": raw["district"],
        "personality": raw["personality"],
        "catchphrase": raw["catchphrase"],
        "family": [str(f) for f in raw["family"]],
        "first_episode": first_episode,
    }
    life_logs = []
    for index, log in enumerate(raw["life_logs"], start=1):
        life_logs.append(
            {
                "id": f"LOG-{index:04d}",
                "date": (today - timedelta(days=log["days_ago"])).isoformat(),
                "place": log["place"],
                "event": log["event"],
                "feeling": log["feeling"],
                "related_listener_ids": list(log.get("related_listener_ids") or []),
                "used_in_letter": False,
            }
        )
    return {"profile": profile, "life_logs": life_logs}


def generate_batch(
    store: DataStore,
    provider: ToolProvider,
    ids: list[str],
    taken_names: set[str],
    known_ids: set[str],
    today: date,
) -> list[dict]:
    """1バッチ分を生成し、不合格の人だけ個別に再生成する。"""
    prompt = build_prompt(store, len(ids), ids)
    candidates = _parse_response(provider.generate(prompt))
    if len(candidates) != len(ids):
        raise GenerationError(
            f"AI の応答件数が合いません（期待: {len(ids)}, 実際: {len(candidates)}）"
        )

    accepted: dict[str, dict] = {}
    pending: dict[str, dict] = dict(zip(ids, candidates, strict=True))
    for attempt in range(MAX_REGENERATION + 1):
        if not pending:
            break
        still_pending: dict[str, dict] = {}
        for listener_id, raw in pending.items():
            problems = validate_candidate(raw, store, taken_names, known_ids)
            if not problems:
                accepted[listener_id] = raw
                taken_names.add(normalize_radio_name(raw["radio_name"]))
            elif attempt < MAX_REGENERATION:
                extra = (
                    "## 作り直しのお願い\n\n"
                    f"ID {listener_id} の住民について、次の問題を直して"
                    "もう1人分だけ作ってください。"
                    "出力は要素1件の JSON 配列にすること。\n"
                    + "\n".join(f"- {p}" for p in problems)
                )
                retry_prompt = build_prompt(store, 1, [listener_id], extra)
                retry = _parse_response(provider.generate(retry_prompt))
                if len(retry) != 1:
                    raise GenerationError("再生成の応答件数が合いませんでした")
                still_pending[listener_id] = retry[0]
            else:
                raise GenerationError(
                    f"{listener_id} の生成が検証を通りませんでした: {', '.join(problems)}"
                )
        pending = still_pending

    return [
        _to_records(accepted[listener_id], listener_id, store.next_episode, today)
        for listener_id in ids
    ]


def generate_records(
    store: DataStore,
    count: int,
    provider: ToolProvider,
    today: date,
) -> tuple[list[dict], list[str]]:
    """新規リスナーを count 人生成・検証し、レコードと ID 一覧を返す。

    データ側には一切書き込まない。おたより生成からも再利用される。
    """
    start = store.next_listener_number
    all_ids = [format_listener_id(start + i) for i in range(count)]
    known_ids = {p["id"] for p in store.profiles} | set(all_ids)
    taken_names = {normalize_radio_name(str(p.get("radio_name", ""))) for p in store.profiles}

    records: list[dict] = []
    for offset in range(0, count, BATCH_SIZE):
        batch_ids = all_ids[offset : offset + BATCH_SIZE]
        records.extend(generate_batch(store, provider, batch_ids, taken_names, known_ids, today))
    return records, all_ids


def run(
    data_dir: Path,
    count: int,
    provider: ToolProvider,
    today: date | None = None,
) -> list[str]:
    """リスナーを count 人生成してデータ側に書き込み、作った ID の一覧を返す。"""
    if count <= 0:
        raise GenerationError("--count は1以上で指定してください")
    store = load_data(data_dir)
    if not store.town.districts:
        raise DataError("街の地区が未設定です（town/town.yaml の districts）")

    today = today or date.today()
    # 全バッチの生成と検証が終わるまで、データ側には書き込まない。
    records, all_ids = generate_records(store, count, provider, today)

    write_listeners(store, records)
    return all_ids


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="リスナー（住民）を生成する")
    parser.add_argument("--count", type=int, required=True, help="生成する人数")
    parser.add_argument("--data-dir", type=Path, required=True, help="データリポのパス")
    parser.add_argument(
        "--model", default=None, help="Gemini のモデル名（既定は GEMINI_MODEL / 既定モデル）"
    )
    args = parser.parse_args(argv)

    try:
        provider = GeminiProvider(model=args.model)
        created = run(args.data_dir, args.count, provider)
    except (DataError, GenerationError, RuntimeError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    # 公開リポのログには件数だけを出す（中身は出さない）。
    print(f"リスナーを {len(created)} 人生成しました")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
