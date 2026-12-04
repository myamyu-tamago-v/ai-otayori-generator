"""レビューコメントによる採用の自動反映コマンド（apply-adoptions）。

生成 PR で、読みたいおたよりのファイル（letters/<letter_id>.md）への
レビューコメントに「採用」と書いてレビューを提出すると、データ側の
薄い Workflow がこのコマンドを呼び、該当おたよりを既読（status: read）
にする。本体処理はここ（公開リポ側）に置き、データ側 Workflow は
レビューコメントの取得と PR ブランチへのコミットだけを担う。

判定条件と read_at の決まり方の正本はデータリポの docs/spec.md。
公開リポのログには件数とおたより ID だけを出す（コメント本文や
おたより本文は出さない）。

なお、ラジオネーム変更の確定（pending_radio_name の確定）は、既存の
手紙側コードに確定ロジックがまだ無いため、このコマンドでは行わない。
お知らせおたよりが read になっても、改名の確定は別途の対応になる。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

from ai_otayori_generator.data import (
    DataError,
    DataStore,
    Letter,
    load_data,
    load_letters,
    write_episode_record,
    write_letter,
)

DEFAULT_AUTHOR = "myamyu"
ADOPTION_PREFIX = "採用"
# 「採用」を含んでも採用の意思ではない言い回し。これらを含むコメントは除外する。
NEGATIVE_PHRASES = (
    "採用しない",
    "採用はしない",
    "採用しません",
    "採用見送り",
    "採用は見送り",
    "採用できません",
    "採用できない",
    "不採用",
)
LETTER_PATH_PATTERN = re.compile(r"^letters/(L-\d{6}-\d{3})\.md$")
JST = timezone(timedelta(hours=9))


def load_comments(path: Path) -> list[dict]:
    """レビューコメント一覧の JSON を読む。

    gh api の出力（JSON 配列）を想定する。--paginate で複数ページを
    取得すると JSON 配列が連結されて出るため、その形も受け付ける。
    """
    if not path.exists():
        raise DataError(f"コメント JSON がありません: {path}")
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, list):
        return [c for c in parsed if isinstance(c, dict)]
    comments: list[dict] = []
    decoder = json.JSONDecoder()
    index = 0
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            break
        try:
            chunk, index = decoder.raw_decode(text, index)
        except json.JSONDecodeError as exc:
            raise DataError(f"コメント JSON を読み取れませんでした: {exc}") from exc
        if isinstance(chunk, list):
            comments.extend(c for c in chunk if isinstance(c, dict))
    if not comments:
        raise DataError("コメント JSON の形式が想定と違います（配列ではありません）")
    return comments


def adoption_letter_id(comment: dict, author: str) -> str | None:
    """コメントが採用指示なら対象のおたより ID、そうでなければ None を返す。

    条件はすべて満たすこと：投稿者が author、対象パスが
    letters/<letter_id>.md、本文が「採用」で始まる、否定の言い回しを
    含まない。
    """
    user = comment.get("user")
    if not isinstance(user, dict) or user.get("login") != author:
        return None
    match = LETTER_PATH_PATTERN.match(str(comment.get("path") or ""))
    if match is None:
        return None
    body = str(comment.get("body") or "").strip()
    if not body.startswith(ADOPTION_PREFIX):
        return None
    if any(phrase in body for phrase in NEGATIVE_PHRASES):
        return None
    return match.group(1)


def _comment_date(comment: dict) -> str:
    """コメントの投稿日時（created_at）を JST の日付（YYYY-MM-DD）にする。"""
    raw = str(comment.get("created_at") or "")
    try:
        moment = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return ""
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(JST).date().isoformat()


def _record_read_letter(store: DataStore, letter: Letter) -> None:
    """その回の生成記録（episodes）の read_letter_ids に読まれた ID を足す。"""
    episode = letter.meta.get("target_episode") or letter.meta.get("created_episode")
    if not isinstance(episode, int):
        return
    path = store.data_dir / "episodes" / f"{episode}.json"
    if not path.exists():
        return
    record = json.loads(path.read_text(encoding="utf-8"))
    read_ids = record.setdefault("read_letter_ids", [])
    if letter.meta["id"] not in read_ids:
        read_ids.append(letter.meta["id"])
        write_episode_record(store, record)


def apply_adoptions(
    data_dir: Path,
    comments: list[dict],
    *,
    author: str = DEFAULT_AUTHOR,
    read_date: date | None = None,
) -> list[str]:
    """採用コメントを既読マークに反映し、新たに read にした ID の一覧を返す。

    既に read のおたよりはそのままにする（冪等）。コメントは投稿順に
    処理し、同じおたよりへの採用が複数あれば最初のコメントの日付を使う。
    """
    store = load_data(data_dir)
    letters = {letter.meta["id"]: letter for letter in load_letters(store)}
    adopted: list[str] = []
    ordered = sorted(comments, key=lambda c: str(c.get("created_at") or ""))
    for comment in ordered:
        letter_id = adoption_letter_id(comment, author)
        if letter_id is None:
            continue
        letter = letters.get(letter_id)
        if letter is None or letter.meta.get("status") == "read":
            continue
        date_text = read_date.isoformat() if read_date else _comment_date(comment)
        if not date_text:
            continue
        letter.meta["status"] = "read"
        letter.meta["read_at"] = date_text
        write_letter(store, letter)
        _record_read_letter(store, letter)
        adopted.append(letter_id)
    return adopted


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="レビューコメントの「採用」を既読マーク（status: read）に反映する"
    )
    parser.add_argument("--data-dir", type=Path, required=True, help="データリポのパス")
    parser.add_argument(
        "--comments-json",
        type=Path,
        required=True,
        help="PR のレビューコメント一覧 JSON（gh api pulls/{n}/comments の出力）",
    )
    parser.add_argument(
        "--author",
        default=DEFAULT_AUTHOR,
        help=f"採用指示とみなすコメントの投稿者（既定: {DEFAULT_AUTHOR}）",
    )
    parser.add_argument(
        "--date",
        type=date.fromisoformat,
        default=None,
        help="read_at に使う日付（YYYY-MM-DD）。省略時は各コメントの投稿日（JST）",
    )
    args = parser.parse_args(argv)

    try:
        comments = load_comments(args.comments_json)
        adopted = apply_adoptions(args.data_dir, comments, author=args.author, read_date=args.date)
    except DataError as exc:
        print(f"エラー: {exc}", file=sys.stderr)
        return 1
    # ログには件数と ID だけを出す（コメント本文・おたより本文は出さない）。
    targets = ", ".join(adopted) if adopted else "なし"
    print(f"採用を反映しました: {len(adopted)} 件（対象: {targets}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
