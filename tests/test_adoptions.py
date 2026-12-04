"""apply-adoptions のテスト。GitHub API は使わず、コメント JSON を直接渡す。"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from ai_otayori_generator.adoptions import (
    adoption_letter_id,
    apply_adoptions,
    load_comments,
    main,
)
from ai_otayori_generator.data import load_data, load_letters, render_letter

LETTER_BODY = "みゃみゅ玉子さん、こんにちは。先日の出来事をお伝えします。"


def letter_meta(letter_id: str, status: str = "pending") -> dict:
    return {
        "id": letter_id,
        "listener_id": "LIS-0001",
        "radio_name": "テストさん",
        "status": status,
        "theme": "フリーテーマ",
        "created_episode": 2,
        "target_episode": 2,
        "read_at": "2026-12-01" if status == "read" else None,
        "based_on_log_ids": ["LOG-0001"],
    }


def make_data_dir(tmp_path: Path) -> Path:
    """住民1人＋おたより3通（pending 2通・read 1通）があるデータを作る。"""
    data_dir = tmp_path / "data"
    (data_dir / "town").mkdir(parents=True)
    (data_dir / "listeners" / "LIS-0001").mkdir(parents=True)
    (data_dir / "letters").mkdir()
    (data_dir / "episodes").mkdir()
    manifest = {
        "schema_version": 6,
        "town_name": "ティグレタウン",
        "next_episode": 3,
        "next_listener_id": 2,
        "letter_counter": {"month": "202612", "next": 4},
    }
    (data_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    (data_dir / "town" / "town.yaml").write_text(
        "name: ティグレタウン\ndistricts:\n  - プルーニャ\n", encoding="utf-8"
    )
    profile = {"id": "LIS-0001", "radio_name": "テストさん"}
    (data_dir / "listeners" / "LIS-0001" / "profile.json").write_text(
        json.dumps(profile, ensure_ascii=False), encoding="utf-8"
    )
    for letter_id, status in [
        ("L-202612-001", "pending"),
        ("L-202612-002", "pending"),
        ("L-202612-003", "read"),
    ]:
        (data_dir / "letters" / f"{letter_id}.md").write_text(
            render_letter(letter_meta(letter_id, status), LETTER_BODY), encoding="utf-8"
        )
    record = {
        "episode": 2,
        "theme": "フリーテーマ",
        "theme_description": "",
        "new_listener_ids": [],
        "writer_listener_ids": ["LIS-0001"],
        "logs_added": 0,
        "carryover_letter_ids": [],
        "new_letter_ids": ["L-202612-001", "L-202612-002", "L-202612-003"],
        "read_letter_ids": ["L-202612-003"],
    }
    (data_dir / "episodes" / "2.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return data_dir


def comment(
    path: str,
    body: str,
    *,
    login: str = "myamyu",
    created_at: str = "2026-12-05T02:38:00Z",
) -> dict:
    return {
        "path": path,
        "body": body,
        "user": {"login": login},
        "created_at": created_at,
    }


def letters_by_id(data_dir: Path) -> dict:
    store = load_data(data_dir)
    return {letter.meta["id"]: letter for letter in load_letters(store)}


def test_adopts_matching_comment(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    adopted = apply_adoptions(data_dir, [comment("letters/L-202612-001.md", "採用する")])
    assert adopted == ["L-202612-001"]
    letter = letters_by_id(data_dir)["L-202612-001"]
    assert letter.meta["status"] == "read"
    # 2026-12-05T02:38:00Z は JST では同日 11:38。
    assert str(letter.meta["read_at"]) == "2026-12-05"
    # episodes の read_letter_ids にも足される。
    record = json.loads((data_dir / "episodes" / "2.json").read_text(encoding="utf-8"))
    assert record["read_letter_ids"] == ["L-202612-003", "L-202612-001"]


def test_read_at_uses_jst_date(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    # UTC では 12/4 16:30 だが、JST では 12/5 01:30。
    adopted = apply_adoptions(
        data_dir,
        [comment("letters/L-202612-001.md", "採用", created_at="2026-12-04T16:30:00Z")],
    )
    assert adopted == ["L-202612-001"]
    letter = letters_by_id(data_dir)["L-202612-001"]
    assert str(letter.meta["read_at"]) == "2026-12-05"


def test_body_variants_are_accepted() -> None:
    for body in ("採用", "採用する", "  採用します", "採用でお願いします"):
        found = adoption_letter_id(comment("letters/L-202612-001.md", body), "myamyu")
        assert found == "L-202612-001", body


def test_negative_bodies_are_rejected() -> None:
    for body in (
        "採用しない",
        "採用はしないでください",
        "採用しません",
        "今回は採用見送りで",
        "採用は見送ります",
        "採用できませんでした",
        "不採用",
        "不採用にします",
    ):
        found = adoption_letter_id(comment("letters/L-202612-001.md", body), "myamyu")
        assert found is None, body


def test_other_author_is_ignored(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    adopted = apply_adoptions(
        data_dir,
        [comment("letters/L-202612-001.md", "採用", login="someone-else")],
    )
    assert adopted == []
    assert letters_by_id(data_dir)["L-202612-001"].meta["status"] == "pending"


def test_non_letter_paths_are_ignored() -> None:
    for path in (
        "listeners/LIS-0001/profile.json",
        "letters_index.json",
        "letters/L-202612-001.txt",
        "docs/letters/L-202612-001.md",
    ):
        found = adoption_letter_id(comment(path, "採用"), "myamyu")
        assert found is None, path


def test_already_read_is_skipped_and_idempotent(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    comments = [
        comment("letters/L-202612-003.md", "採用"),
        comment("letters/L-202612-001.md", "採用"),
    ]
    assert apply_adoptions(data_dir, comments) == ["L-202612-001"]
    # 2回目は何も変わらない（既読の read_at も最初のまま）。
    assert apply_adoptions(data_dir, comments) == []
    letters = letters_by_id(data_dir)
    assert str(letters["L-202612-003"].meta["read_at"]) == "2026-12-01"
    assert str(letters["L-202612-001"].meta["read_at"]) == "2026-12-05"


def test_first_comment_date_wins(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    comments = [
        comment("letters/L-202612-001.md", "採用", created_at="2026-12-06T00:00:00Z"),
        comment("letters/L-202612-001.md", "採用する", created_at="2026-12-05T00:00:00Z"),
    ]
    assert apply_adoptions(data_dir, comments) == ["L-202612-001"]
    letter = letters_by_id(data_dir)["L-202612-001"]
    assert str(letter.meta["read_at"]) == "2026-12-05"


def test_date_override_wins_over_comment_date(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    adopted = apply_adoptions(
        data_dir,
        [comment("letters/L-202612-002.md", "採用")],
        read_date=date(2026, 12, 25),
    )
    assert adopted == ["L-202612-002"]
    letter = letters_by_id(data_dir)["L-202612-002"]
    assert str(letter.meta["read_at"]) == "2026-12-25"


def test_unknown_letter_is_ignored(tmp_path: Path) -> None:
    data_dir = make_data_dir(tmp_path)
    adopted = apply_adoptions(data_dir, [comment("letters/L-202612-099.md", "採用")])
    assert adopted == []


def test_load_comments_accepts_paginated_output(tmp_path: Path) -> None:
    path = tmp_path / "comments.json"
    first = [comment("letters/L-202612-001.md", "採用")]
    second = [comment("letters/L-202612-002.md", "採用")]
    path.write_text(
        json.dumps(first, ensure_ascii=False) + json.dumps(second, ensure_ascii=False),
        encoding="utf-8",
    )
    loaded = load_comments(path)
    assert [c["path"] for c in loaded] == [
        "letters/L-202612-001.md",
        "letters/L-202612-002.md",
    ]


def test_main_end_to_end(tmp_path: Path, capsys) -> None:  # noqa: ANN001
    data_dir = make_data_dir(tmp_path)
    comments_path = tmp_path / "comments.json"
    comments_path.write_text(
        json.dumps(
            [
                comment("letters/L-202612-001.md", "採用する"),
                comment("letters/L-202612-002.md", "採用しない"),
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    result = main(
        [
            "--data-dir",
            str(data_dir),
            "--comments-json",
            str(comments_path),
        ]
    )
    assert result == 0
    out = capsys.readouterr().out
    assert "1 件" in out
    assert "L-202612-001" in out
    # コメント本文やおたより本文はログに出さない。
    assert LETTER_BODY not in out
    letters = letters_by_id(data_dir)
    assert letters["L-202612-001"].meta["status"] == "read"
    assert letters["L-202612-002"].meta["status"] == "pending"
