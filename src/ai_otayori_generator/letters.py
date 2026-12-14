"""おたより生成コマンド（generate-letters）。

振る舞いの正本は docs/spec-otayori.md、データ形式の正本はデータリポの docs/spec.md。

1回の実行で行うこと:
1. 新規リスナーを迎える（全員がその回のおたよりを書く）
2. 書く人を決める（新規全員＋既存住民からランダムで補充。スコア化はしない）
3. 生活ログを更新する（書く人は全員。その他の既存住民は直近で動いていない人から
   優先し、更新する既存住民が全体の指定割合ほどになるまで）。
   ログのジャンルはコード側で割り当てる（GenreAllocator が回全体で管理し、
   quirk ジャンルは全体の3割以下に抑える）
4. 持ち越し（pending のまま残ったおたより）のうち、テーマが今回と一致するもの
   だけを今回の対象に取り込む。取り込みは生成通数の30%まで（持ち越しで
   その回が埋まってしまわないように）
5. 書く人ごとに、未使用の生活ログから主となる1件を材料におたよりを生成する。
   材料は、その回ですでに使われたジャンルを避けて選ぶ（話題の偏り対策。
   文面ルールは docs/spec-otayori.md「おたよりの文面ルール」参照）。
   おたよりの形式（通常／パーソナリティへの問いかけ／リスナーへの問いかけ）は
   コード側で割り当てる（テーマ指定時は全通通常、フリーテーマでは問いかけが約2/3）

全ての生成と検証が終わるまで、データ側には一切書き込まない。
公開リポのログには件数・episode・テーマだけを出す（本文やプロフィールは出さない）。
"""

from __future__ import annotations

import argparse
import math
import random
import sys
from datetime import date, timedelta
from pathlib import Path
from string import Template

from ai_otayori_generator.ai.gemini import GeminiProvider
from ai_otayori_generator.ai.provider import ToolProvider
from ai_otayori_generator.ai.schemas import LifeLogUpdateBatch
from ai_otayori_generator.data import (
    DataError,
    DataStore,
    Letter,
    allocate_letter_ids,
    load_data,
    load_letters,
    load_life_logs,
    save_manifest,
    write_episode_record,
    write_letter,
    write_life_logs,
    write_listener_records,
)
from ai_otayori_generator.listeners import (
    GenerationError,
    _town_section,
    filter_related_ids,
    generate_records,
    log_progress,
)
from ai_otayori_generator.personality import (
    QUIRK_GENRE,
    QUIRK_GENRE_MAX_RATIO,
    UNKNOWN_GENRE,
    GenreAllocator,
    format_genres_section,
    format_log_slots_section,
    scatter_log_slots,
)

PROMPTS_DIR = Path(__file__).resolve().parents[2] / "prompts"
UPDATE_PROMPT_PATH = PROMPTS_DIR / "update_life_logs.md"
LETTER_PROMPT_PATH = PROMPTS_DIR / "generate_letter.md"

FREE_THEME = "フリーテーマ"
DEFAULT_HOST_NAME = "みゃみゅ玉子"
MAX_MATERIAL_LOGS = 1
UPDATE_WINDOW_DAYS = 7
MAX_UPDATE_ATTEMPTS = 2
# おたより本文の上限（プロンプトの目安は100〜200字）。超えたら1回だけ生成し直す。
MAX_LETTER_CHARS = 280
MAX_LETTER_ATTEMPTS = 2

# おたよりの形式。日記めいた単調さを避けるため、コード側で割り当てる。
# テーマ指定時は全通「通常」（テーマ準拠）。フリーテーマでは通常が約1/3の
# 少数派になり、残り約2/3が問いかけ形式になる。
LETTER_FORMAT_NORMAL = "通常"
LETTER_FORMAT_ASK_HOST = "パーソナリティへの問いかけ"
LETTER_FORMAT_ASK_LISTENERS = "リスナーへの問いかけ"
QUESTION_FORMATS = (LETTER_FORMAT_ASK_HOST, LETTER_FORMAT_ASK_LISTENERS)

# 持ち越しを取り込む上限の割合（生成通数に対する割合）。
# 持ち越しが溜まっていても、その回の大半は新規のおたよりにする。
CARRYOVER_MAX_RATIO = 0.3


def carryover_cap(letters_count: int) -> int:
    """持ち越しを取り込む上限（生成通数の30%、四捨五入）。

    例：10通→3通、5通→2通。浮動小数の誤差を避けるため整数演算で出す。
    """
    return (letters_count * 3 + 5) // 10


def select_carryovers(matched: list[Letter], cap: int, rng: random.Random) -> list[Letter]:
    """テーマ一致の持ち越しから、上限までランダムに選ぶ。

    古い順などの固定順にすると、特定のおたよりが毎回先に選ばれたり
    逆にいつまでも残ったりする偏りが出るため、rng でランダムに選ぶ。
    返す並びは ID 順にそろえる（回の記録の見通しのため）。
    """
    if len(matched) <= cap:
        return list(matched)
    selected = rng.sample(matched, cap)
    return sorted(selected, key=lambda letter: str(letter.meta.get("id", "")))


def _normalized_theme(theme: object) -> str:
    """テーマの比較用に正規化する。未設定（旧形式）はフリーテーマとして扱う。"""
    return str(theme or FREE_THEME).strip()


def _profile_section(profile: dict) -> str:
    return "\n".join(
        [
            f"ラジオネーム: {profile.get('radio_name', '')}",
            f"年齢: {profile.get('age', '')} / 性別: {profile.get('gender', '')}",
            f"職業: {profile.get('occupation', '')}",
            f"住んでいる地区: {profile.get('district', '')}",
            f"性格: {profile.get('personality', '')}",
            f"こだわり・癖（quirk）: {profile.get('quirk', '')}",
            f"口癖: {profile.get('catchphrase', '')}",
        ]
    )


def _recent_logs_section(logs: list[dict], limit: int = 5) -> str:
    if not logs:
        return "（まだ生活ログがありません）"
    return "\n".join(
        f"- {log.get('date', '')} / {log.get('place', '')} / "
        f"{log.get('event', '')}（{log.get('feeling', '')}）"
        for log in logs[-limit:]
    )


def _next_log_number(logs: list[dict]) -> int:
    numbers = []
    for log in logs:
        log_id = str(log.get("id", ""))
        if log_id.startswith("LOG-") and log_id[4:].isdigit():
            numbers.append(int(log_id[4:]))
    return (max(numbers) if numbers else len(logs)) + 1


def _validate_log_entries(entries: list, known_ids: set[str]) -> list[str]:
    problems: list[str] = []
    if not (1 <= len(entries) <= 2):
        problems.append("生活ログの更新は1〜2件必要です")
    for entry in entries:
        if not isinstance(entry, dict):
            problems.append("life_logs の要素がオブジェクトではありません")
            continue
        # days_ago と place はコード側の割り当てを使うため、ここでは検証しない。
        for key in ("event", "feeling"):
            if not isinstance(entry.get(key), str) or not entry[key].strip():
                problems.append(f"life_logs の {key} が空です")
        related = entry.get("related_listener_ids") or []
        if not isinstance(related, list) or any(r not in known_ids for r in related):
            problems.append("related_listener_ids に未知の ID があります")
    return problems


def generate_log_updates(
    store: DataStore,
    profile: dict,
    logs: list[dict],
    provider: ToolProvider,
    known_ids: set[str],
    today: date,
    rng: random.Random,
    place_counts: dict[str, int],
    name_by_id: dict[str, str],
    genre_allocator: GenreAllocator,
) -> list[dict]:
    """1人分の生活ログの追加分（1〜2件）を生成・検証して返す。

    日付（何日前か）と場所・ジャンルはコード側で割り当て、プロンプトで
    前提として渡す（モデル任せだと全員同じ日刻み・同じ場所に固まり、
    話題も quirk 実演ばかりに寄るため）。ジャンルの割り当て状況は
    genre_allocator がラン全体で管理する。
    related_listener_ids は、本文で相手のラジオネームに触れている
    ものだけに絞る。
    """
    places = list(dict.fromkeys([*store.town.places, *store.town.districts]))
    slots = scatter_log_slots(rng, places, place_counts, 2, UPDATE_WINDOW_DAYS)
    genres = genre_allocator.assign_batch(len(slots))
    template = Template(UPDATE_PROMPT_PATH.read_text(encoding="utf-8"))
    prompt = template.substitute(
        town_section=_town_section(store),
        profile_section=_profile_section(profile),
        recent_logs=_recent_logs_section(logs),
        slots_section=format_log_slots_section(slots),
        genres_section=format_genres_section(genres),
    )
    problems: list[str] = []
    for _ in range(MAX_UPDATE_ATTEMPTS):
        batch = provider.generate_structured(prompt, LifeLogUpdateBatch)
        entries = [entry.model_dump() for entry in batch.entries]
        problems = _validate_log_entries(entries, known_ids)
        if not problems:
            start = _next_log_number(logs)
            return [
                {
                    "id": f"LOG-{start + i:04d}",
                    "date": (today - timedelta(days=slot.days_ago)).isoformat(),
                    "place": slot.place,
                    "genre": genre,
                    "event": entry["event"],
                    "feeling": entry["feeling"],
                    "related_listener_ids": filter_related_ids(
                        entry["event"],
                        list(entry.get("related_listener_ids") or []),
                        str(profile.get("id", "")),
                        name_by_id,
                    ),
                    "used_in_letter": False,
                }
                for i, (slot, entry, genre) in enumerate(zip(slots, entries, genres, strict=False))
            ]
    raise GenerationError(
        f"{profile.get('id', '?')} の生活ログ更新が検証を通りませんでした: {', '.join(problems)}"
    )


def _latest_log_date(logs: list[dict]) -> str:
    """その人の一番新しいログの日付。ログが無い人は空文字（＝最も古い扱い）。"""
    return max((str(log.get("date", "")) for log in logs), default="")


def select_update_targets(
    existing_ids: list[str],
    writer_ids: list[str],
    logs_by_id: dict[str, list[dict]],
    ratio: float,
) -> list[str]:
    """生活ログを更新する人の一覧を決める。

    書く人は全員（新規含む）。加えて、更新される既存住民が全体の ratio ほどに
    なるまで、直近で動いていない人（最新のログが古い人）から順に足す。
    """
    targets = list(writer_ids)
    existing_writers = [lid for lid in writer_ids if lid in existing_ids]
    target_existing = math.ceil(len(existing_ids) * ratio)
    fill_candidates = sorted(
        (lid for lid in existing_ids if lid not in writer_ids),
        key=lambda lid: (_latest_log_date(logs_by_id[lid]), lid),
    )
    for lid in fill_candidates:
        if len(existing_writers) >= target_existing:
            break
        targets.append(lid)
        existing_writers.append(lid)
    return targets


def _log_genre(log: dict) -> str:
    """ログのジャンル。未設定の旧ログは「不明」として扱う。"""
    return str(log.get("genre") or UNKNOWN_GENRE)


def _select_materials(
    logs: list[dict],
    used_genres: set[str] | None = None,
    *,
    quirk_letters: int = 0,
    letters_done: int = 0,
) -> list[dict]:
    """おたよりの材料にする未使用ログを選ぶ。

    話題を1つに絞るため、主となる1件だけを材料にする
    （based_on_log_ids もその1件になる）。
    選出の優先順位は「ジャンルの重なり回避 → 新しさ」：
    その回ですでに使われたジャンルを避け、その中では新しいログを選ぶ。
    ジャンル未設定の旧ログ（「不明」）は選出の妨げにしない（いつでも
    選んでよい）。その回のおたより全体でも、quirk ジャンルのおたよりは
    QUIRK_GENRE_MAX_RATIO 以下を目安とし、上限に達していたら quirk の
    ログは後回しにする。ただし、書き手に他のログが無ければ止めずに使う。
    """
    used_genres = used_genres or set()
    unused = [log for log in logs if not log.get("used_in_letter")]
    unused.sort(key=lambda log: (str(log.get("date", "")), str(log.get("id", ""))), reverse=True)
    if not unused:
        return []
    quirk_capped = (quirk_letters + 1) * 10 > (letters_done + 1) * int(QUIRK_GENRE_MAX_RATIO * 10)

    def is_preferred(log: dict) -> bool:
        genre = _log_genre(log)
        if genre == UNKNOWN_GENRE:
            return True
        if genre in used_genres:
            return False
        return not (genre == QUIRK_GENRE and quirk_capped)

    for log in unused:
        if is_preferred(log):
            return [log]
    # 優先できるログが無い場合は、quirk の上限だけは避けて新しいものを選ぶ。
    for log in unused:
        if _log_genre(log) != QUIRK_GENRE or not quirk_capped:
            return [log]
    return unused[:MAX_MATERIAL_LOGS]


def _request_letter_body(provider: ToolProvider, prompt: str, profile: dict) -> str:
    """プロンプトを1回投げて本文を取り出す（コードフェンス除去と空チェック）。"""
    body = provider.generate(prompt).strip()
    if body.startswith("```"):
        lines = body.splitlines()
        body = "\n".join(lines[1:-1] if lines[-1].startswith("```") else lines[1:]).strip()
    if not body:
        raise GenerationError(f"{profile.get('id', '?')} のおたより本文が空でした")
    return body


def assign_letter_formats(count: int, theme: str, rng: random.Random) -> list[str]:
    """その回のおたより各通の形式を決める。

    テーマ指定がある回では問いかけは不自然なので、全通を通常形式にする。
    フリーテーマでは、通常形式が全体の約1/3（少数派）になり、残り約2/3が
    問いかけ形式になるよう割り当てる。問いかけはパーソナリティ宛てと
    リスナー宛てを交互にする。どの通を通常形式にするかは rng で決める
    （テストでは種を固定して決定的に検証できる）。
    """
    if theme != FREE_THEME or count <= 0:
        return [LETTER_FORMAT_NORMAL] * max(count, 0)
    normal_count = round(count / 3)
    order = list(range(count))
    rng.shuffle(order)
    normal_positions = set(order[:normal_count])
    formats: list[str] = []
    question_index = 0
    for i in range(count):
        if i in normal_positions:
            formats.append(LETTER_FORMAT_NORMAL)
        else:
            formats.append(QUESTION_FORMATS[question_index % len(QUESTION_FORMATS)])
            question_index += 1
    return formats


def _format_section(letter_format: str) -> str:
    return (
        f"今回の形式は「{letter_format}」です。"
        "下の「形式について」にある、この形式の書き方に従ってください。"
    )


def generate_letter_body(
    store: DataStore,
    profile: dict,
    materials: list[dict],
    theme: str,
    theme_description: str,
    provider: ToolProvider,
    host_name: str = DEFAULT_HOST_NAME,
    letter_format: str = LETTER_FORMAT_NORMAL,
) -> str:
    """1通分のおたより本文を生成する。Frontmatter は付けない。

    上限（MAX_LETTER_CHARS）を超えたら1回だけ生成し直し、それでも超えたら
    そのまま採用する（保存自体は止めない）。本文に署名は書かず、書き手の
    ラジオネームは呼び出し側が Frontmatter の radio_name に記録する。
    形式（letter_format）は呼び出し側が assign_letter_formats で割り当てる。
    """
    if theme == FREE_THEME:
        theme_section = (
            "フリーテーマ（テーマの指定はありません。材料の出来事から自由に書いてください）"
        )
    else:
        theme_section = f"テーマ: {theme}"
        if theme_description:
            theme_section += f"\nテーマの説明: {theme_description}"
    materials_section = "\n".join(
        f"- {log.get('date', '')} / {log.get('place', '')} / "
        f"{log.get('event', '')}（{log.get('feeling', '')}）"
        + (f"［ジャンル: {log['genre']}］" if log.get("genre") else "")
        for log in materials
    )
    template = Template(LETTER_PROMPT_PATH.read_text(encoding="utf-8"))
    prompt = template.substitute(
        town_name=store.town.name,
        host_name=host_name,
        theme_section=theme_section,
        format_section=_format_section(letter_format),
        profile_section=_profile_section(profile),
        materials=materials_section,
    )
    body = ""
    for _ in range(MAX_LETTER_ATTEMPTS):
        body = _request_letter_body(provider, prompt, profile)
        if len(body) <= MAX_LETTER_CHARS:
            break
    return body


def run(
    data_dir: Path,
    provider: ToolProvider,
    *,
    letters_count: int = 10,
    new_listeners: int = 2,
    log_update_ratio: float = 0.5,
    theme: str | None = None,
    theme_description: str | None = None,
    host_name: str = DEFAULT_HOST_NAME,
    today: date | None = None,
    rng: random.Random | None = None,
) -> dict:
    """おたより生成を1回分実行し、その回の生成記録（episodes の内容）を返す。"""
    if letters_count <= 0:
        raise GenerationError("--letters は1以上で指定してください")
    if new_listeners < 0:
        raise GenerationError("--new-listeners は0以上で指定してください")
    if not (0.0 <= log_update_ratio <= 1.0):
        raise GenerationError("--log-update-ratio は 0〜1 で指定してください")
    store = load_data(data_dir)
    if not store.town.districts:
        raise DataError("街の地区が未設定です（town/town.yaml の districts）")

    today = today or date.today()
    rng = rng or random.Random()
    episode = store.next_episode
    theme_name = theme or FREE_THEME
    theme_desc = theme_description or ""
    # 進捗は件数・episode・テーマだけを出す（中身は出さない）。
    log_progress(
        f"episode {episode} のおたより生成を開始します"
        f"（おたより {letters_count} 通、新規リスナー {new_listeners} 人、テーマ: {theme_name}）"
    )

    existing_ids = [p["id"] for p in store.profiles]
    profiles_by_id: dict[str, dict] = {p["id"]: p for p in store.profiles}
    logs_by_id: dict[str, list[dict]] = {
        lid: load_life_logs(store.data_dir, lid) for lid in existing_ids
    }

    # ログのジャンル割り当ては、この回全体（新規の初期ログ＋ログ更新）で
    # 1つの GenreAllocator を共有し、quirk の割合をまとめて管理する。
    genre_allocator = GenreAllocator(rng)

    # 1. 新規リスナーを迎える（メモリ上のみ。全員が書く人になる）。
    new_records: list[dict] = []
    new_ids: list[str] = []
    if new_listeners > 0:
        new_records, new_ids = generate_records(
            store, new_listeners, provider, today, rng=rng, genre_allocator=genre_allocator
        )
        for record in new_records:
            profiles_by_id[record["profile"]["id"]] = record["profile"]
            logs_by_id[record["profile"]["id"]] = list(record["life_logs"])
    known_ids = set(profiles_by_id)

    # 持ち越し（pending のまま残っている既存のおたより）。
    # テーマが今回と一致するものだけを取り込む（テーマ指定の回に前回の
    # フリーテーマ分が混ざる、といった事故を防ぐため）。一致しないものは
    # episodes の記録にも入れず、target_episode も更新しないまま pending で
    # 残し、将来テーマが一致した回で使えるようにする。
    # 取り込み件数には生成通数の30%までの上限を付ける（持ち越しでその回が
    # 埋まってしまわないように）。上限を超える場合はランダムに選ぶ。
    # 選ばれなかった分は、テーマ不一致分と同じく記録にも target_episode にも
    # 触れず pending のまま次回へ残す。
    pending_letters = [
        letter for letter in load_letters(store) if letter.meta.get("status") == "pending"
    ]
    matched_carryovers = [
        letter
        for letter in pending_letters
        if _normalized_theme(letter.meta.get("theme")) == _normalized_theme(theme_name)
    ]
    carryovers = select_carryovers(matched_carryovers, carryover_cap(letters_count), rng)
    skipped_carryovers = len(pending_letters) - len(matched_carryovers)
    capped_carryovers = len(matched_carryovers) - len(carryovers)

    # 2. 書く人の決定：新規全員＋既存住民からランダムで補充（スコア化はしない）。
    #    持ち越しが多い場合でも、新規全員が書くことは崩さない。
    new_letter_slots = max(len(new_ids), letters_count - len(carryovers))
    fill = max(0, new_letter_slots - len(new_ids))
    shuffled = list(existing_ids)
    rng.shuffle(shuffled)
    writer_ids = list(new_ids) + shuffled[:fill]
    if new_letter_slots > 0 and not writer_ids:
        raise GenerationError("おたよりを書ける住民がいません")

    # 3. 生活ログの更新：書く人は全員、その他の既存住民は直近で動いていない人から。
    #    日付・場所の割り当てはラン全体で使用回数を数えて偏りを抑える。
    update_targets = select_update_targets(existing_ids, writer_ids, logs_by_id, log_update_ratio)
    name_by_id = {lid: str(p.get("radio_name", "")) for lid, p in profiles_by_id.items()}
    place_counts: dict[str, int] = {}
    logs_added = 0
    log_progress(f"生活ログを更新します（対象 {len(update_targets)} 人）")
    for index, listener_id in enumerate(update_targets, start=1):
        log_progress(f"生活ログを更新中です（{index}/{len(update_targets)} 人目）")
        additions = generate_log_updates(
            store,
            profiles_by_id[listener_id],
            logs_by_id[listener_id],
            provider,
            known_ids,
            today,
            rng,
            place_counts,
            name_by_id,
            genre_allocator,
        )
        logs_by_id[listener_id].extend(additions)
        logs_added += len(additions)

    # 4. 持ち越しを今回の対象に取り込む。
    skip_notes = []
    if skipped_carryovers:
        skip_notes.append(f"テーマ不一致で {skipped_carryovers} 通を見送り")
    if capped_carryovers:
        skip_notes.append(f"上限（通数の30%）で {capped_carryovers} 通を見送り")
    carryover_message = f"持ち越しのおたより {len(carryovers)} 通を今回の対象に取り込みます"
    if skip_notes:
        carryover_message += "（" + "、".join(skip_notes) + "）"
    log_progress(carryover_message)
    for letter in carryovers:
        letter.meta["target_episode"] = episode

    # 5. おたよりの生成：書く人ごとに、未使用ログから主となる1件を材料に1通ずつ。
    #    材料のジャンルがその回の中で重ならないよう、使ったジャンルを記録しながら選ぶ。
    #    形式はコード側で割り当てる（テーマ指定時は全通通常、フリーテーマでは
    #    問いかけ形式が約2/3・通常が約1/3）。
    new_letters: list[Letter] = []
    used_genres: set[str] = set()
    quirk_letters = 0
    if writer_ids:
        letter_ids = allocate_letter_ids(store.manifest, len(writer_ids), today)
        letter_formats = assign_letter_formats(len(writer_ids), theme_name, rng)
        log_progress(f"おたよりを生成します（新規 {len(writer_ids)} 通）")
        for index, (listener_id, letter_id, letter_format) in enumerate(
            zip(writer_ids, letter_ids, letter_formats, strict=True), start=1
        ):
            # 書き手が誰かは出さず、何通目かだけを出す。
            log_progress(f"おたより {index}/{len(writer_ids)} 通目を生成中です")
            materials = _select_materials(
                logs_by_id[listener_id],
                used_genres,
                quirk_letters=quirk_letters,
                letters_done=len(new_letters),
            )
            if not materials:
                raise GenerationError(
                    f"{listener_id} にはおたよりの材料になる未使用の生活ログがありません"
                )
            body = generate_letter_body(
                store,
                profiles_by_id[listener_id],
                materials,
                theme_name,
                theme_desc,
                provider,
                host_name=host_name,
                letter_format=letter_format,
            )
            material_genre = _log_genre(materials[0])
            if material_genre != UNKNOWN_GENRE:
                used_genres.add(material_genre)
            if material_genre == QUIRK_GENRE:
                quirk_letters += 1
            for log in materials:
                log["used_in_letter"] = True
            meta = {
                "id": letter_id,
                "listener_id": listener_id,
                "radio_name": str(profiles_by_id[listener_id].get("radio_name", "")),
                "status": "pending",
                "theme": theme_name,
                "created_episode": episode,
                "target_episode": episode,
                "read_at": None,
                "based_on_log_ids": [log["id"] for log in materials],
            }
            new_letters.append(Letter(meta=meta, body=body))

    record = {
        "episode": episode,
        "theme": theme_name,
        "theme_description": theme_desc,
        "new_listener_ids": new_ids,
        "writer_listener_ids": writer_ids,
        "logs_added": logs_added,
        "carryover_letter_ids": [letter.meta["id"] for letter in carryovers],
        "new_letter_ids": [letter.meta["id"] for letter in new_letters],
        "read_letter_ids": [],
    }

    # 6. 一括書き込み（ここまではデータ側に何も書いていない）。
    if new_records:
        final_records = [
            {"profile": r["profile"], "life_logs": logs_by_id[r["profile"]["id"]]}
            for r in new_records
        ]
        write_listener_records(store, final_records)
        store.manifest["next_listener_id"] = store.next_listener_number + len(new_records)
    touched_existing = {lid for lid in update_targets if lid in existing_ids}
    touched_existing |= {lid for lid in writer_ids if lid in existing_ids}
    for listener_id in sorted(touched_existing):
        write_life_logs(store.data_dir, listener_id, logs_by_id[listener_id])
    for letter in carryovers:
        write_letter(store, letter)
    for letter in new_letters:
        write_letter(store, letter)
    write_episode_record(store, record)
    store.manifest["next_episode"] = episode + 1
    save_manifest(store)
    log_progress(
        f"episode {episode} の生成が完了しました"
        f"（新規リスナー {len(new_ids)} 人、生活ログ +{logs_added} 件、"
        f"おたより 新規 {len(new_letters)} 通／持ち越し {len(carryovers)} 通）"
    )
    return record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="おたよりを生成する")
    parser.add_argument("--data-dir", type=Path, required=True, help="データリポのパス")
    parser.add_argument("--letters", type=int, default=10, help="おたよりの本数（既定: 10）")
    parser.add_argument(
        "--new-listeners", type=int, default=2, help="その回に迎える新規リスナー数（既定: 2）"
    )
    parser.add_argument(
        "--log-update-ratio",
        type=float,
        default=0.5,
        help="生活ログを更新する既存住民の割合（既定: 0.5）",
    )
    parser.add_argument("--theme", default=None, help="その回のテーマ（未指定ならフリーテーマ）")
    parser.add_argument("--theme-description", default=None, help="テーマの説明")
    parser.add_argument(
        "--host-name",
        default=DEFAULT_HOST_NAME,
        help=f"番組のパーソナリティ名（既定: {DEFAULT_HOST_NAME}）",
    )
    parser.add_argument(
        "--model", default=None, help="Gemini のモデル名（既定は GEMINI_MODEL / 既定モデル）"
    )
    args = parser.parse_args(argv)

    try:
        provider = GeminiProvider(model=args.model)
        record = run(
            args.data_dir,
            provider,
            letters_count=args.letters,
            new_listeners=args.new_listeners,
            log_update_ratio=args.log_update_ratio,
            theme=args.theme,
            theme_description=args.theme_description,
            host_name=args.host_name,
        )
    except (DataError, GenerationError, RuntimeError) as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    # 公開リポのログには件数・episode・テーマだけを出す（中身は出さない）。
    total = len(record["carryover_letter_ids"]) + len(record["new_letter_ids"])
    print(
        f"episode {record['episode']}: listeners: +{len(record['new_listener_ids'])}, "
        f"logs: +{record['logs_added']}, letters: {total} "
        f"(carryover: {len(record['carryover_letter_ids'])}, "
        f"new: {len(record['new_letter_ids'])}), "
        f"theme: {record['theme']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
