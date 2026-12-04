"""個性シード（リスナー生成の方向付けを、コード側でランダムに割り当てる）。

モデル任せの自由生成だけだと、ラジオネーム・性格・口癖が「平均的」なものに
寄ってしまい、人数が増えるほど没個性になる（2026-12-04 ユーザー指摘）。
そこで、名前のモチーフや口調などの「方向」だけはコード側でランダムに決めて
プロンプトで渡し、モデルにはその方向の中で具体化させる。
方向の割り当てはランダムで、モデルには選ばせない。

年齢と性別も同じ考え方で、ここでコード側が先に割り当てる
（モデル任せにしたら50代男性ばかりに偏ったため、2026-12-04 追加）。
"""

from __future__ import annotations

import random
from dataclasses import dataclass

# ラジオネームのモチーフ系統。
NAME_MOTIFS = (
    "食べ物",
    "動物",
    "植物",
    "天気・自然",
    "職業・道具",
    "地名・方言",
    "数字・記号",
    "カタカナ語・英語混じり",
    "人名っぽい",
    "名字っぽい",
    "花・色",
    "乗り物",
)

# ラジオネームの語感。
NAME_STYLES = (
    "短く一言",
    "長めで説明的",
    "繰り返し音でリズミカル",
    "語呂合わせ・ダジャレ",
    "ひらがな多めでやわらかい",
    "漢字多めで硬派",
    "カタカナ長めで派手",
    "伸ばし棒や記号が入る",
)

# 話し方・文体の口調タイプ。
SPEECH_STYLES = (
    "丁寧で礼儀正しい",
    "くだけてフランク",
    "方言っぽい",
    "断言口調で言い切る",
    "のんびり間延びした感じ",
    "早口っぽく矢継ぎ早",
    "敬語とタメ口が混ざる",
    "やたら具体的な数字を出したがる",
)

# キャッチフレーズ（口癖）の型。
CATCHPHRASE_TYPES = (
    "自己紹介型（自分の特徴を名乗る）",
    "決め台詞型",
    "口癖型（文末や間投詞の癖）",
    "ことわざ・座右の銘もじり型",
    "問いかけ型",
    "自虐・謙遜型",
)

# quirk（ちょっとおかしいこだわり・習慣）の方向。
QUIRK_DIRECTIONS = (
    "食べ物",
    "収集・コレクション",
    "健康・体調管理",
    "節約・倹約",
    "推し・ファン活動",
    "天気・気象",
    "乗り物・移動",
    "地元の店・場所",
    "動物・生き物",
    "手作り・DIY",
    "数字・記録をつけること",
    "早起き・生活リズム",
)


@dataclass(frozen=True)
class PersonalitySeed:
    """リスナー1人分に割り当てる個性シード。"""

    name_motif: str
    name_style: str
    speech_style: str
    catchphrase_type: str
    quirk_direction: str


def assign_seed(rng: random.Random) -> PersonalitySeed:
    """個性シードを1人分ランダムに割り当てる。"""
    return PersonalitySeed(
        name_motif=rng.choice(NAME_MOTIFS),
        name_style=rng.choice(NAME_STYLES),
        speech_style=rng.choice(SPEECH_STYLES),
        catchphrase_type=rng.choice(CATCHPHRASE_TYPES),
        quirk_direction=rng.choice(QUIRK_DIRECTIONS),
    )


def format_seed_section(seed: PersonalitySeed) -> str:
    """プロンプトに渡す個性シードの説明文にする。"""
    return "\n".join(
        [
            f"- 名前のモチーフ系統: {seed.name_motif}",
            f"- 名前の語感: {seed.name_style}",
            f"- 口調タイプ: {seed.speech_style}",
            f"- キャッチフレーズの型: {seed.catchphrase_type}",
            f"- こだわりの方向: {seed.quirk_direction}",
        ]
    )


# 性別の候補と重み（合計100）。「その他」は少数だけ混ぜる。
GENDERS = ("男性", "女性", "その他")
GENDER_WEIGHTS = (49, 49, 2)

# 年代とその重み（合計100）。年齢は選ばれた年代の中で一様ランダムに決める。
AGE_DECADES = (10, 20, 30, 40, 50, 60, 70)
AGE_DECADE_WEIGHTS = (10, 18, 18, 18, 16, 12, 8)


@dataclass(frozen=True)
class Demographics:
    """リスナー1人分に割り当てる年齢・性別（コード側で先に決める）。"""

    age: int
    gender: str


def assign_demographics(rng: random.Random) -> Demographics:
    """年齢・性別を1人分ランダムに割り当てる。

    年齢と性別までモデルに決めさせると特定の層に偏る（50代男性ばかりに
    なった）ため、コード側で重み付きランダムに割り当て、その前提で
    人物を作らせる。乱数は引数の rng から取るので、テストで固定できる。
    """
    gender = rng.choices(GENDERS, weights=GENDER_WEIGHTS, k=1)[0]
    decade = rng.choices(AGE_DECADES, weights=AGE_DECADE_WEIGHTS, k=1)[0]
    return Demographics(age=rng.randint(decade, decade + 9), gender=gender)


def format_demographics_section(demographics: Demographics) -> str:
    """プロンプトに渡す年齢・性別の説明文にする。"""
    return "\n".join(
        [
            f"- 年齢: {demographics.age}歳",
            f"- 性別: {demographics.gender}",
        ]
    )
