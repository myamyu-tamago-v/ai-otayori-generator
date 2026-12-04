"""build-site（GitHub Pages 用住民ビューア）のテスト。"""

from __future__ import annotations

import json
import re
from pathlib import Path

from ai_otayori_generator.site import build_site

PENDING_ID = "L-202612-999"
PENDING_BODY = "まだ放送されていない秘密のおたより本文"
READ_ID = "L-202612-001"
READ_BODY = "放送で読まれたおたより本文です。"


def _write_json(path: Path, value: dict) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _profile(listener_id: str, radio_name: str, district: str) -> dict:
    return {
        "id": listener_id,
        "radio_name": radio_name,
        "radio_name_history": [],
        "pending_radio_name": "秘密の改名予定",
        "radio_name_change_letter_id": PENDING_ID,
        "age": 42,
        "gender": "女性",
        "occupation": "本屋",
        "district": district,
        "personality": "好奇心旺盛 <script>alert('x')</script>",
        "quirk": "気になる看板は必ず読み上げる",
        "catchphrase": "へえ、そうなんだ",
        "family": ["父", "猫"],
        "first_episode": 1,
    }


def _letter(
    letter_id: str, listener_id: str, status: str, body: str, radio_name: str | None = None
) -> str:
    read_at = "2026-12-03" if status == "read" else "null"
    radio_name_line = f"radio_name: {radio_name}\n" if radio_name else ""
    return f"""---
id: {letter_id}
listener_id: {listener_id}
{radio_name_line}status: {status}
theme: 冬の味覚
created_episode: 1
target_episode: 1
read_at: {read_at}
based_on_log_ids:
  - LOG-0001
---

{body}
"""


def make_site_data(tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    (data_dir / "town").mkdir(parents=True)
    (data_dir / "letters").mkdir()
    (data_dir / "episodes").mkdir()
    _write_json(
        data_dir / "manifest.json",
        {
            "schema_version": 5,
            "town_name": "ティグレタウン",
            "next_episode": 2,
            "next_listener_id": 3,
            "letter_counter": {"month": "202612", "next": 1000},
        },
    )
    (data_dir / "town" / "town.yaml").write_text(
        "name: ティグレタウン\n"
        "districts:\n  - プルーニャ\n  - カーキ\n"
        "facilities:\n  - 中央公園\n"
        "shops:\n  - 本屋\n"
        "schools:\n  - ティグレタウン高校\n"
        "seasonal_events:\n  - 梅まつり\n"
        "weather_tendency: 温暖で雪はめったに降らない\n",
        encoding="utf-8",
    )

    residents = [
        ("LIS-0001", "あおい", "プルーニャ", "LIS-0002"),
        ("LIS-0002", "そら", "カーキ", "LIS-0001"),
    ]
    for listener_id, radio_name, district, related_id in residents:
        listener_dir = data_dir / "listeners" / listener_id
        listener_dir.mkdir(parents=True)
        _write_json(listener_dir / "profile.json", _profile(listener_id, radio_name, district))
        log = {
            "id": "LOG-0001",
            "date": "2026-12-02",
            "place": "中央公園",
            "event": f"{radio_name}が中央公園を散歩した",
            "feeling": "うれしい",
            "related_listener_ids": [related_id],
            "used_in_letter": True,
        }
        (listener_dir / "life_log.jsonl").write_text(
            json.dumps(log, ensure_ascii=False) + "\n", encoding="utf-8"
        )

    # 読まれたおたよりには、生成時点の名前（改名後の現在名とは違う）を付けておく。
    (data_dir / "letters" / f"{READ_ID}.md").write_text(
        _letter(READ_ID, "LIS-0001", "read", READ_BODY, radio_name="あおい（旧名）"),
        encoding="utf-8",
    )
    (data_dir / "letters" / f"{PENDING_ID}.md").write_text(
        _letter(PENDING_ID, "LIS-0002", "pending", PENDING_BODY), encoding="utf-8"
    )
    _write_json(
        data_dir / "episodes" / "1.json",
        {
            "episode": 1,
            "theme": "冬の味覚",
            "theme_description": "冬においしいものの話",
            "new_listener_ids": ["LIS-0001", "LIS-0002"],
            "writer_listener_ids": ["LIS-0001", "LIS-0002"],
            "logs_added": 2,
            "carryover_letter_ids": [],
            "new_letter_ids": [READ_ID, PENDING_ID],
            "read_letter_ids": [READ_ID],
        },
    )
    return data_dir


def test_build_site_publishes_only_read_letters(tmp_path: Path) -> None:
    data_dir = make_site_data(tmp_path)
    out_dir = tmp_path / "site"

    counts = build_site(data_dir, out_dir)

    assert counts == {"residents": 2, "life_logs": 2, "episodes": 1, "read_letters": 1}
    expected_files = {
        "index.html",
        "residents.html",
        "residents/LIS-0001.html",
        "residents/LIS-0002.html",
        "episodes.html",
        "episodes/1.html",
        "assets/style.css",
    }
    assert expected_files <= {
        str(path.relative_to(out_dir)) for path in out_dir.rglob("*") if path.is_file()
    }

    all_text = "\n".join(
        path.read_text(encoding="utf-8") for path in out_dir.rglob("*") if path.is_file()
    )
    assert "あおい" in all_text
    assert READ_ID in all_text
    assert READ_BODY in all_text
    # 著者名は profile の現在名でなく、Frontmatter の radio_name（当時の名前）が優先される。
    episode_page = (out_dir / "episodes" / "1.html").read_text(encoding="utf-8")
    assert "あおい（旧名）さんのおたより" in episode_page
    assert PENDING_ID not in all_text
    assert PENDING_BODY not in all_text
    assert "秘密の改名予定" not in all_text

    # AI 生成テキストは HTML として解釈されず、エスケープされて表示される。
    assert "<script>alert" not in all_text
    assert "&lt;script&gt;alert" in all_text

    # 内部リンクはすべて実在するファイルを指す。
    hrefs = re.findall(r'href="([^"]+)"', all_text)
    assert hrefs
    for html_path in out_dir.rglob("*.html"):
        text = html_path.read_text(encoding="utf-8")
        for href in re.findall(r'href="([^"]+)"', text):
            if href.startswith(("#", "http://", "https://", "mailto:")):
                continue
            target = (html_path.parent / href.split("#", 1)[0]).resolve()
            assert target.is_file(), f"{html_path}: {href}"
