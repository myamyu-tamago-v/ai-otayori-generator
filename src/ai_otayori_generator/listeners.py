"""リスナー生成コマンド（generate-listeners）。

振る舞いの正本は docs/spec-listener.md、データ形式の正本はデータリポの docs/spec.md。

- 既存住民の分布を読んで、偏りをならしながら新規住民を1人ずつ生成する
  （バッチ生成は平均的な人物に寄るためやめた。個性の方向付けはコード側で
  ランダムに割り当てる「個性シード」が担う）
- 年齢と性別もコード側で先にランダムに割り当て、その前提で人物を作らせる
  （モデルに決めさせると50代男性ばかりに偏ったため。モデル応答に年齢・
  性別が含まれていても使わない）
- 全員分の生成と検証が終わるまで、データ側には一切書き込まない
- 公開リポのログには件数だけを出す（プロフィールやログ本文は出さない）
"""

from __future__ import annotations

import argparse
import random
import re
import sys
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from string import Template

from ai_otayori_generator.ai.gemini import GeminiProvider
from ai_otayori_generator.ai.provider import ToolProvider
from ai_otayori_generator.ai.schemas import ListenerBatch
from ai_otayori_generator.data import (
    DataError,
    DataStore,
    distribution_summary,
    format_listener_id,
    load_data,
    write_listeners,
)
from ai_otayori_generator.personality import (
    Demographics,
    PersonalitySeed,
    assign_demographics,
    assign_seed,
    format_demographics_section,
    format_seed_section,
)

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


def _avoid_section(store: DataStore, generated: list[tuple[dict, PersonalitySeed]]) -> str:
    """重なり回避用の一覧（既存住民＋今回生成済みの人の名前と傾向）を作る。"""
    lines: list[str] = []
    for profile in store.profiles:
        lines.append(
            f"- 「{profile.get('radio_name', '')}」"
            f"（性格: {profile.get('personality', '')}／口癖: {profile.get('catchphrase', '')}）"
        )
    for raw, seed in generated:
        lines.append(
            f"- 「{raw.get('radio_name', '')}」"
            f"（モチーフ: {seed.name_motif}／口調: {seed.speech_style}）"
        )
    if not lines:
        return "（まだ住民はいません）"
    return "\n".join(lines)


def build_prompt(
    store: DataStore,
    listener_id: str,
    seed: PersonalitySeed,
    demographics: Demographics,
    generated: list[tuple[dict, PersonalitySeed]],
    extra_instructions: str = "",
) -> str:
    template = Template(PROMPT_PATH.read_text(encoding="utf-8"))
    return template.substitute(
        town_section=_town_section(store),
        distribution=distribution_summary(store.profiles),
        listener_id=listener_id,
        seed_section=format_seed_section(seed),
        demographics_section=format_demographics_section(demographics),
        avoid_section=_avoid_section(store, generated),
        extra_instructions=extra_instructions,
    )


def _generate_candidate(provider: ToolProvider, prompt: str) -> dict:
    """Structured Output で1人分を生成し、検証しやすい dict に変換する。"""
    batch = provider.generate_structured(prompt, ListenerBatch)
    if len(batch.listeners) != 1:
        raise GenerationError(f"AI の応答件数が合いません（期待: 1, 実際: {len(batch.listeners)}）")
    return batch.listeners[0].model_dump()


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
    for key in ("radio_name", "occupation", "district", "personality", "quirk", "catchphrase"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            problems.append(f"{key} が空です")
    # 年齢・性別は検証対象にしない。コード側の割り当て値を使うため、
    # モデル応答に含まれていても見ない（スキーマにも含めていない）。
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
    demographics: Demographics,
    first_episode: int,
    today: date,
) -> dict:
    """検証済みの候補を、データ形式（profile / life_log 行）の dict に変換する。

    年齢・性別はモデルの応答ではなく、コード側の割り当て値を使う。
    """
    profile = {
        "id": listener_id,
        "radio_name": raw["radio_name"],
        "radio_name_history": [],
        "pending_radio_name": None,
        "radio_name_change_letter_id": None,
        "age": demographics.age,
        "gender": demographics.gender,
        "occupation": raw["occupation"],
        "district": raw["district"],
        "personality": raw["personality"],
        "quirk": raw["quirk"],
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


def generate_one(
    store: DataStore,
    provider: ToolProvider,
    listener_id: str,
    seed: PersonalitySeed,
    demographics: Demographics,
    taken_names: set[str],
    known_ids: set[str],
    generated: list[tuple[dict, PersonalitySeed]],
    today: date,
) -> dict:
    """1人分を生成・検証し、レコードに変換して返す。

    検証に落ちたら、問題点を伝えて同じ個性シードのまま作り直す（上限あり）。
    個性シードはその人に割り当てた方向なので、作り直しでも振り直さない。
    年齢・性別の割り当ても同様に固定で、作り直しでも振り直さない。
    """
    extra = ""
    for attempt in range(MAX_REGENERATION + 1):
        prompt = build_prompt(store, listener_id, seed, demographics, generated, extra)
        raw = _generate_candidate(provider, prompt)
        problems = validate_candidate(raw, store, taken_names, known_ids)
        if not problems:
            taken_names.add(normalize_radio_name(raw["radio_name"]))
            generated.append((raw, seed))
            return _to_records(raw, listener_id, demographics, store.next_episode, today)
        if attempt >= MAX_REGENERATION:
            raise GenerationError(
                f"{listener_id} の生成が検証を通りませんでした: {', '.join(problems)}"
            )
        extra = (
            "## 作り直しのお願い\n\n"
            "次の問題を直して、同じ住民を作り直してください。"
            "個性シードの方向は変えないこと。\n" + "\n".join(f"- {p}" for p in problems)
        )
    raise AssertionError("unreachable")


def generate_records(
    store: DataStore,
    count: int,
    provider: ToolProvider,
    today: date,
    rng: random.Random | None = None,
) -> tuple[list[dict], list[str]]:
    """新規リスナーを count 人生成・検証し、レコードと ID 一覧を返す。

    1人ずつ生成する（バッチ生成はしない）。1人ごとに個性シードと
    年齢・性別をコード側でランダムに割り当て、生成済みの人の傾向を
    次の人のプロンプトに渡して重なりを避ける。
    データ側には一切書き込まない。おたより生成からも再利用される。
    """
    rng = rng or random.Random()
    start = store.next_listener_number
    all_ids = [format_listener_id(start + i) for i in range(count)]
    known_ids = {p["id"] for p in store.profiles} | set(all_ids)
    taken_names = {normalize_radio_name(str(p.get("radio_name", ""))) for p in store.profiles}

    generated: list[tuple[dict, PersonalitySeed]] = []
    records: list[dict] = []
    for listener_id in all_ids:
        seed = assign_seed(rng)
        demographics = assign_demographics(rng)
        records.append(
            generate_one(
                store,
                provider,
                listener_id,
                seed,
                demographics,
                taken_names,
                known_ids,
                generated,
                today,
            )
        )
    return records, all_ids


def run(
    data_dir: Path,
    count: int,
    provider: ToolProvider,
    today: date | None = None,
    rng: random.Random | None = None,
) -> list[str]:
    """リスナーを count 人生成してデータ側に書き込み、作った ID の一覧を返す。"""
    if count <= 0:
        raise GenerationError("--count は1以上で指定してください")
    store = load_data(data_dir)
    if not store.town.districts:
        raise DataError("街の地区が未設定です（town/town.yaml の districts）")

    today = today or date.today()
    # 全員分の生成と検証が終わるまで、データ側には書き込まない。
    records, all_ids = generate_records(store, count, provider, today, rng=rng)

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
