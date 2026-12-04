"""個性シード（リスナー生成の方向付けを、コード側でランダムに割り当てる）。

モデル任せの自由生成だけだと、ラジオネーム・性格・口癖が「平均的」なものに
寄ってしまい、人数が増えるほど没個性になる（2026-12-04 ユーザー指摘）。
そこで、名前のモチーフや口調などの「方向」だけはコード側でランダムに決めて
プロンプトで渡し、モデルにはその方向の中で具体化させる。
方向の割り当てはランダムで、モデルには選ばせない。

年齢と性別も同じ考え方で、ここでコード側が先に割り当てる
（モデル任せにしたら50代男性ばかりに偏ったため、2026-12-04 追加）。

さらに、生成 PR の精査で地区・職業・家族構成・quirk の方向・ログの
日付と場所にも偏りが見つかったため、地区・職業カテゴリ・世帯タイプ・
ログの日付と場所もコード側で割り当てる（2026-12-04 追加）。
割り当ては1回の生成ラン（RunAllocator）単位で管理し、シード項目は
ラン内でなるべく重複させない。

生活ログのジャンルもコード側で割り当てる（2026-12-04 追加、schema_version 6）。
episode 1 のおたよりが全通「quirk 実演」型に揃ったのは、材料になった
最新ログ自体が全員 quirk 実演エピソードだったためで、ログの話題の
偏りがそのままおたよりの偏りになった。ジャンルは GenreAllocator が
ラン単位で管理し、quirk ジャンルは全体の3割以下に抑える。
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


# 職業カテゴリのプール。具体的な職業名は、このカテゴリの範囲内でモデルに
# 決めさせる（カテゴリまでコード側で割り当てないと、事務職や天気系・植物系
# のように同系統が固まったため、2026-12-04 追加）。
OCCUPATION_CATEGORIES = (
    "事務・販売",
    "医療・福祉",
    "教育",
    "職人・技術",
    "農業・自然",
    "サービス・接客",
    "運輸",
    "専門職",
    "学生",
    "家事・専業主婦主夫",
    "年金・無職",
)


def eligible_occupation_categories(age: int) -> list[tuple[str, int]]:
    """年齢に合った職業カテゴリと重みの候補を返す。

    年齢の割り当てと矛盾しないよう、年代で選べるカテゴリを絞る
    （10代は学生中心、70代は年金・家事寄り）。
    """
    decade = age // 10 * 10
    if decade <= 10:
        return [("学生", 4), ("サービス・接客", 1)]
    if decade == 20:
        return [(c, 1) for c in OCCUPATION_CATEGORIES if c != "年金・無職"]
    if decade in (30, 40, 50):
        return [(c, 1) for c in OCCUPATION_CATEGORIES if c not in ("学生", "年金・無職")]
    if decade == 60:
        return [(c, 1) for c in OCCUPATION_CATEGORIES if c != "学生"]
    return [
        ("年金・無職", 3),
        ("家事・専業主婦主夫", 2),
        ("農業・自然", 1),
        ("サービス・接客", 1),
        ("職人・技術", 1),
    ]


# 世帯タイプのプール。family の具体的な続柄の書き方はモデルに任せ、
# 世帯の形だけをコード側で割り当てる（「妻と二人暮らし」ばかりに
# 固まったため、2026-12-04 追加）。
HOUSEHOLD_TYPES = (
    "一人暮らし",
    "配偶者のみ",
    "配偶者と子供",
    "親と同居",
    "兄弟姉妹と同居",
    "ペットと暮らす",
    "三世代同居",
)


def eligible_household_types(age: int) -> tuple[str, ...]:
    """年齢に合った世帯タイプの候補を返す（未成年に配偶者系は割り当てない）。"""
    if age < 20:
        return ("親と同居", "兄弟姉妹と同居", "ペットと暮らす", "三世代同居")
    return HOUSEHOLD_TYPES


# 生活ログのジャンルのプール。出来事の話題の方向をコード側で割り当てる
# （モデル任せだと、その人の quirk を実演するエピソードばかりに寄るため）。
LOG_GENRES = (
    "家族",
    "街の人との交流",
    "季節・行事",
    "仕事・学校",
    "食べ物",
    "失敗・ハプニング",
    "趣味・推し",
    "懐かしい話・思い出",
    "日常の発見",
    "quirk（こだわり実演）",
)

# quirk（その人のこだわり・癖を実演する出来事）のジャンル。
QUIRK_GENRE = "quirk（こだわり実演）"

# ジャンル未設定の旧ログ（schema_version 6 より前）の扱い。
UNKNOWN_GENRE = "不明"

# 1回の生成ランの中で、quirk ジャンルが占めてよい割合の上限。
QUIRK_GENRE_MAX_RATIO = 0.3


class GenreAllocator:
    """生活ログのジャンルを、1回の生成ラン単位で割り当てる。

    ジャンルはプールを使い切るまで重複なく引く（山札方式）。
    quirk ジャンルは、バッチ（1人分のログのまとまり）内では最大1件まで、
    ラン全体でも QUIRK_GENRE_MAX_RATIO 以下に抑える。quirk を引いても
    上限を超える場合は、そのカードを手元に残して別のジャンルを引き直す。
    """

    def __init__(self, rng: random.Random) -> None:
        self._rng = rng
        self._deck: list[str] = []
        self._total = 0
        self._quirk = 0

    def _refill(self, exclude: set[str]) -> None:
        self._deck = [g for g in LOG_GENRES if g not in exclude]
        self._rng.shuffle(self._deck)

    def _accepts(self, genre: str, batch: list[str]) -> bool:
        if genre != QUIRK_GENRE:
            return True
        if QUIRK_GENRE in batch:
            return False  # バッチ内では quirk は最大1件まで
        # ラン全体の割合が上限以下に収まる場合だけ quirk を許可する。
        prospective_quirk = self._quirk + 1
        prospective_total = self._total + len(batch) + 1
        return prospective_quirk * 10 <= prospective_total * 3

    def assign_batch(self, count: int) -> list[str]:
        """ログ count 件分のジャンルを割り当てる（バッチ内では重複なし）。"""
        genres: list[str] = []
        held: list[str] = []
        while len(genres) < count:
            if not self._deck:
                self._refill(set(held) | set(genres))
            if not self._deck:
                # バッチがプールより大きい場合の保険（通常は来ない）。
                self._refill(set(held))
            card = self._deck.pop()
            if card in genres or not self._accepts(card, genres):
                held.append(card)
                continue
            genres.append(card)
            self._total += 1
            if card == QUIRK_GENRE:
                self._quirk += 1
        # 見送ったカードは山札の底に戻す（次に引かれるのは最後になる）。
        self._deck[:0] = held
        return genres


def format_genres_section(genres: tuple[str, ...] | list[str]) -> str:
    """プロンプトに渡す生活ログのジャンルの割り当てを説明文にする。"""
    return "\n".join(f"- {i}件目: ジャンル「{g}」" for i, g in enumerate(genres, start=1))


@dataclass(frozen=True)
class LogSlot:
    """生活ログ1件分に割り当てる日付（何日前か）と場所。"""

    days_ago: int
    place: str


def scatter_log_slots(
    rng: random.Random,
    places: list[str],
    place_counts: dict[str, int],
    count: int,
    window_days: int,
) -> list[LogSlot]:
    """ログの日付と場所を count 件分、散らして割り当てる。

    日付は window_days の中から重ならないようにランダムに選ぶ（全員が
    同じ日刻みになるのを防ぐ）。場所は、これまでの使用回数が少ない場所を
    優先しつつランダムに選ぶ（駅と公園ばかりになるのを防ぐ）。
    place_counts は呼び出し側がラン全体で共有し、使用回数を数える。
    """
    if count <= 0:
        return []
    days = sorted(rng.sample(range(window_days), k=min(count, window_days)))
    slots: list[LogSlot] = []
    for days_ago in days:
        place = ""
        if places:
            top = max(place_counts.get(p, 0) for p in places)
            weights = [top - place_counts.get(p, 0) + 1 for p in places]
            place = rng.choices(places, weights=weights, k=1)[0]
            place_counts[place] = place_counts.get(place, 0) + 1
        slots.append(LogSlot(days_ago=days_ago, place=place))
    return slots


class _Deck:
    """プールを使い切るまで重複なく引く山札（使い切ったら作り直す）。"""

    def __init__(self, rng: random.Random, pool: tuple[str, ...]) -> None:
        self._rng = rng
        self._pool = list(pool)
        self._deck: list[str] = []

    def draw(self) -> str:
        if not self._deck:
            self._deck = list(self._pool)
            self._rng.shuffle(self._deck)
        return self._deck.pop()


@dataclass(frozen=True)
class ListenerAssignment:
    """リスナー1人分へのコード側の割り当て一式。"""

    seed: PersonalitySeed
    demographics: Demographics
    district: str
    occupation_category: str
    household_type: str
    log_slots: tuple[LogSlot, ...]
    log_genres: tuple[str, ...] = ()


class RunAllocator:
    """1回の生成ラン全体の割り当てを管理する。

    個性シードの各項目・職業カテゴリ・世帯タイプは、ラン内ではなるべく
    重複しないように割り当てる（プールを使い切ったらリセットする）。
    地区は既存住民の分布を見て、少ない地区を優先しつつランダムに選ぶ。
    ログの場所の使用回数もラン全体で数え、偏りを抑える。
    """

    def __init__(
        self,
        rng: random.Random,
        *,
        districts: list[str],
        district_counts: dict[str, int] | None = None,
        places: list[str] | None = None,
        genre_allocator: GenreAllocator | None = None,
    ) -> None:
        self._rng = rng
        self._motif_deck = _Deck(rng, NAME_MOTIFS)
        self._style_deck = _Deck(rng, NAME_STYLES)
        self._speech_deck = _Deck(rng, SPEECH_STYLES)
        self._catchphrase_deck = _Deck(rng, CATCHPHRASE_TYPES)
        self._quirk_deck = _Deck(rng, QUIRK_DIRECTIONS)
        self._districts = list(districts)
        self._district_counts = dict(district_counts or {})
        self._places = list(places or [])
        self._place_counts: dict[str, int] = {p: 0 for p in self._places}
        self._used_categories: set[str] = set()
        self._used_households: set[str] = set()
        # ログのジャンル割り当て。おたより生成では、ログ更新とジャンルの
        # 使用状況（quirk の割合）を共有するため、外から渡すこともできる。
        self._genre_allocator = genre_allocator or GenreAllocator(rng)

    def next_seed(self) -> PersonalitySeed:
        """個性シードを、ラン内でなるべく重複なく1人分割り当てる。"""
        return PersonalitySeed(
            name_motif=self._motif_deck.draw(),
            name_style=self._style_deck.draw(),
            speech_style=self._speech_deck.draw(),
            catchphrase_type=self._catchphrase_deck.draw(),
            quirk_direction=self._quirk_deck.draw(),
        )

    def next_district(self) -> str:
        """地区を、既存＋割当済みの人数が少ない地区を優先して割り当てる。"""
        if not self._districts:
            raise ValueError("地区リストが空です")
        top = max(self._district_counts.get(d, 0) for d in self._districts)
        weights = [top - self._district_counts.get(d, 0) + 1 for d in self._districts]
        district = self._rng.choices(self._districts, weights=weights, k=1)[0]
        self._district_counts[district] = self._district_counts.get(district, 0) + 1
        return district

    def next_occupation_category(self, age: int) -> str:
        """職業カテゴリを、年齢に合う範囲からラン内で重複を避けて割り当てる。"""
        candidates = eligible_occupation_categories(age)
        fresh = [(c, w) for c, w in candidates if c not in self._used_categories]
        pool = fresh or candidates
        category = self._rng.choices([c for c, _ in pool], weights=[w for _, w in pool], k=1)[0]
        self._used_categories.add(category)
        return category

    def next_household_type(self, age: int) -> str:
        """世帯タイプを、年齢に合う範囲からラン内で重複を避けて割り当てる。"""
        candidates = list(eligible_household_types(age))
        fresh = [h for h in candidates if h not in self._used_households]
        household = self._rng.choice(fresh or candidates)
        self._used_households.add(household)
        return household

    def next_assignment(self, log_count: int, log_window_days: int) -> ListenerAssignment:
        """リスナー1人分の割り当て一式（シード・年齢性別・地区・職業・世帯・ログ枠）。"""
        seed = self.next_seed()
        demographics = assign_demographics(self._rng)
        return ListenerAssignment(
            seed=seed,
            demographics=demographics,
            district=self.next_district(),
            occupation_category=self.next_occupation_category(demographics.age),
            household_type=self.next_household_type(demographics.age),
            log_slots=tuple(
                scatter_log_slots(
                    self._rng, self._places, self._place_counts, log_count, log_window_days
                )
            ),
            log_genres=tuple(self._genre_allocator.assign_batch(log_count)),
        )


def format_assignment_section(assignment: ListenerAssignment) -> str:
    """プロンプトに渡す地区・職業カテゴリ・世帯タイプの説明文にする。"""
    return "\n".join(
        [
            f"- 住む地区: {assignment.district}",
            f"- 職業カテゴリ: {assignment.occupation_category}",
            f"- 世帯タイプ: {assignment.household_type}",
        ]
    )


def format_log_slots_section(slots: tuple[LogSlot, ...] | list[LogSlot]) -> str:
    """プロンプトに渡す生活ログの日付・場所の割り当てを説明文にする。"""
    return "\n".join(
        f"- {i}件目: {slot.days_ago}日前／場所は「{slot.place}」"
        for i, slot in enumerate(slots, start=1)
    )
