"""AI 応答のスキーマ（Structured Output 用の Pydantic モデル）。

Gemini へは JSON モードではなく、ここのモデルを response_schema として渡し、
形の決まった応答だけを受け取る（本番で、応答の後ろに余分な文が付いて
JSON として読めなかった事故を受けた対策）。
検証の細かいルール（地区リスト・重複チェックなど）は、従来どおり
呼び出し側の検証関数が担う。ここは「形」だけを担う。
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class GeneratedLifeLog(BaseModel):
    """生活ログ1件分の生成結果（初期ログ・更新ログで共通）。"""

    days_ago: int
    place: str
    event: str
    feeling: str
    related_listener_ids: list[str] = Field(default_factory=list)


class GeneratedListener(BaseModel):
    """新規リスナー1人分の生成結果（初期の生活ログを含む）。

    年齢と性別はここに含めない。モデルに決めさせると特定の層に偏るため、
    コード側で先に割り当ててプロンプトで前提として渡し、profile の
    組み立て時に割り当て値をセットする（personality.assign_demographics）。
    地区も同じ理由で含めない（コード側で割り当ててセットする）。
    職業は、コード側が割り当てたカテゴリの範囲内でモデルが決めた
    具体的な職業名だけを受け取る。
    生活ログの days_ago と place も、コード側の割り当てを正とし、
    モデル応答の値は使わない。
    """

    radio_name: str
    occupation: str
    personality: str
    quirk: str
    catchphrase: str
    family: list[str] = Field(default_factory=list)
    life_logs: list[GeneratedLifeLog] = Field(default_factory=list)


class ListenerBatch(BaseModel):
    """リスナー生成バッチの応答全体。"""

    listeners: list[GeneratedListener]


class LifeLogUpdateBatch(BaseModel):
    """生活ログ更新の応答全体（1人分の追加ログ）。"""

    entries: list[GeneratedLifeLog]
