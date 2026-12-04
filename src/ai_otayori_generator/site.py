"""GitHub Pages 用の住民ビューア（静的サイト）を生成する。

公開してよいのは住民プロフィール、生活ログ、放送回情報と、
すでに読まれたおたより（status: read）だけとする。
pending のおたよりは本文・ID・件数を含め、生成物へ一切出さない。
"""

from __future__ import annotations

import argparse
import html
import json
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import quote

from .data import Letter, load_data, load_letters, load_life_logs

STYLE_CSS = """\
:root {
  color-scheme: light;
  --ink: #243126;
  --muted: #687568;
  --line: #d9dfd5;
  --paper: #fffdf7;
  --wash: #f2f5ec;
  --accent: #b64f3d;
  --accent-dark: #813526;
}
* { box-sizing: border-box; }
body {
  margin: 0;
  background: var(--wash);
  color: var(--ink);
  font-family: "Hiragino Sans", "Yu Gothic", "Noto Sans JP", sans-serif;
  line-height: 1.75;
}
a { color: var(--accent-dark); }
a:hover { text-decoration-thickness: 2px; }
.site-header {
  background: #2f4633;
  color: #fffaf0;
  padding: 1rem 5vw 2.5rem;
}
.site-header a { color: inherit; text-decoration: none; }
.site-name { font-size: 1.15rem; font-weight: 700; letter-spacing: .08em; }
.hero { max-width: 960px; margin: 2.5rem auto 0; }
.hero h1 { font-size: clamp(2.2rem, 7vw, 4.5rem); line-height: 1.1; margin: 0 0 1rem; }
.hero p { max-width: 720px; }
nav { display: flex; flex-wrap: wrap; gap: .6rem; margin-top: 1.2rem; }
nav a {
  border: 1px solid rgb(255 250 240 / .55);
  border-radius: 999px;
  padding: .25rem .8rem;
}
main { width: min(1120px, 92vw); margin: 0 auto; padding: 2rem 0 4rem; }
section, .card, .letter {
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 18px;
  padding: 1.2rem;
}
section { margin: 1.2rem 0; }
.card-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(250px, 1fr));
  gap: 1rem;
}
.card h3, .letter h3 { margin-top: 0; }
.meta, .small { color: var(--muted); font-size: .92rem; }
.stats { display: flex; flex-wrap: wrap; gap: .7rem; }
.stat { background: var(--wash); border-radius: 999px; padding: .35rem .8rem; }
.timeline { display: grid; gap: .8rem; }
.event { border-left: 4px solid var(--accent); padding: .2rem 0 .2rem 1rem; }
.event p { margin: .25rem 0; }
dl { display: grid; grid-template-columns: 8rem 1fr; gap: .35rem 1rem; }
dt { font-weight: 700; color: var(--accent-dark); }
dd { margin: 0; }
.letter { margin: 1rem 0; }
.letter-body p:first-child { margin-top: 0; }
footer { width: min(1120px, 92vw); margin: 0 auto; padding: 0 0 2rem; color: var(--muted); }
@media (max-width: 640px) {
  dl { grid-template-columns: 1fr; gap: 0; }
  dd { margin-bottom: .6rem; }
}
"""


def _esc(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, list):
        text = "、".join(str(item) for item in value)
    else:
        text = str(value)
    return html.escape(text, quote=True)


def _path_segment(value: object) -> str:
    return quote(str(value), safe="-._")


def _display_date(value: object) -> str:
    return _esc(value) if value else "日付不明"


def _paragraphs(body: str) -> str:
    paragraphs = []
    for chunk in body.strip().split("\n\n"):
        lines = "<br>".join(_esc(line) for line in chunk.splitlines())
        if lines:
            paragraphs.append(f"<p>{lines}</p>")
    return "\n".join(paragraphs)


def _layout(*, title: str, town_name: str, prefix: str, content: str) -> str:
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(title)} | {_esc(town_name)}</title>
<link rel="stylesheet" href="{prefix}assets/style.css">
</head>
<body>
<header class="site-header">
  <a class="site-name" href="{prefix}index.html">{_esc(town_name)}</a>
  <nav aria-label="サイト内メニュー">
    <a href="{prefix}index.html">トップ</a>
    <a href="{prefix}residents.html">住民一覧</a>
    <a href="{prefix}episodes.html">放送回とおたより</a>
  </nav>
  <div class="hero">
    <h1>{_esc(title)}</h1>
  </div>
</header>
<main>
{content}
</main>
<footer>このページは、公開可能な住民情報・生活ログ・放送済みのおたよりから自動生成されています。</footer>
</body>
</html>
"""


def _resident_card(profile: dict, prefix: str) -> str:
    listener_id = _path_segment(profile.get("id", ""))
    family = _esc(profile.get("family")) or "—"
    return f"""<article class="card">
  <p class="meta">{_esc(profile.get("district"))} / {_esc(profile.get("occupation"))}</p>
  <h3><a href="{prefix}residents/{listener_id}.html">{_esc(profile.get("radio_name"))}</a></h3>
  <p>{_esc(profile.get("personality"))}</p>
  <p class="small">年齢：{_esc(profile.get("age"))}歳 / 性別：{_esc(profile.get("gender"))}<br>
  家族：{family}</p>
  <p>「{_esc(profile.get("catchphrase"))}」</p>
</article>"""


def _load_episode_records(data_dir: Path) -> list[dict]:
    episodes_dir = data_dir / "episodes"
    if not episodes_dir.exists():
        return []
    records = []
    for path in sorted(episodes_dir.glob("*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(record, dict) and "episode" in record:
            records.append(record)
    return sorted(records, key=lambda item: int(item["episode"]))


def _episode_read_letters(
    records: list[dict], read_letters: list[Letter]
) -> dict[int, list[Letter]]:
    by_id = {str(letter.meta.get("id")): letter for letter in read_letters}
    result: dict[int, list[Letter]] = {}

    known_numbers = {int(record["episode"]) for record in records}
    for record in records:
        number = int(record["episode"])
        letters: list[Letter] = []
        seen: set[str] = set()
        for letter_id in record.get("read_letter_ids") or []:
            letter = by_id.get(str(letter_id))
            if letter is not None and str(letter_id) not in seen:
                letters.append(letter)
                seen.add(str(letter_id))
        for letter in read_letters:
            letter_id = str(letter.meta.get("id"))
            if int(letter.meta.get("target_episode") or 0) == number and letter_id not in seen:
                letters.append(letter)
                seen.add(letter_id)
        result[number] = letters

    # 生成記録が欠けている回でも、公開済みのおたよりを取りこぼさない。
    for letter in read_letters:
        raw_number = letter.meta.get("target_episode")
        if raw_number is None:
            continue
        number = int(raw_number)
        if number not in known_numbers:
            result.setdefault(number, []).append(letter)
    return result


def _synthetic_episode_records(
    records: list[dict], letters_by_episode: dict[int, list[Letter]]
) -> list[dict]:
    result = list(records)
    known = {int(record["episode"]) for record in result}
    for number, letters in sorted(letters_by_episode.items()):
        if number in known or not letters:
            continue
        themes = {str(letter.meta.get("theme") or "フリーテーマ") for letter in letters}
        result.append(
            {
                "episode": number,
                "theme": next(iter(themes)) if len(themes) == 1 else "フリーテーマ",
                "theme_description": "",
            }
        )
    return sorted(result, key=lambda item: int(item["episode"]))


def _letter_article(letter: Letter, profiles_by_id: dict[str, dict]) -> str:
    meta = letter.meta
    author = profiles_by_id.get(str(meta.get("listener_id")), {})
    # 著者名は Frontmatter の radio_name（生成時点の名前）を優先し、
    # 無ければ profile の現在のラジオネームで補う。
    author_name = (
        meta.get("radio_name") or author.get("radio_name") or meta.get("listener_id") or "不明"
    )
    letter_id = _path_segment(meta.get("id", ""))
    return f"""<article class="letter" id="letter-{_esc(letter_id)}">
  <p class="meta">おたより {_esc(meta.get("id"))} /
  読まれた日：{_display_date(meta.get("read_at"))}</p>
  <h3>{_esc(author_name)}さんのおたより</h3>
  <p class="small">テーマ：{_esc(meta.get("theme") or "フリーテーマ")}</p>
  <div class="letter-body">{_paragraphs(letter.body)}</div>
</article>"""


def build_site(data_dir: Path, out_dir: Path) -> dict[str, int]:
    """データリポから公開用静的サイトを生成し、生成件数を返す。"""
    store = load_data(data_dir)
    profiles = sorted(store.profiles, key=lambda item: str(item.get("id", "")))
    profiles_by_id = {str(profile.get("id")): profile for profile in profiles}
    logs_by_listener = {
        str(profile.get("id")): sorted(
            load_life_logs(data_dir, str(profile.get("id"))),
            key=lambda log: (str(log.get("date", "")), str(log.get("id", ""))),
            reverse=True,
        )
        for profile in profiles
    }

    # ここで read だけに絞る。以後の描画処理には pending を渡さない。
    read_letters = [
        letter for letter in load_letters(store) if str(letter.meta.get("status")) == "read"
    ]
    read_letters.sort(
        key=lambda letter: (
            int(letter.meta.get("target_episode") or 0),
            str(letter.meta.get("read_at") or ""),
            str(letter.meta.get("id") or ""),
        )
    )
    letters_by_listener: dict[str, list[Letter]] = defaultdict(list)
    for letter in read_letters:
        letters_by_listener[str(letter.meta.get("listener_id"))].append(letter)

    records = _load_episode_records(data_dir)
    letters_by_episode = _episode_read_letters(records, read_letters)
    records = _synthetic_episode_records(records, letters_by_episode)

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "assets").mkdir(exist_ok=True)
    (out_dir / "residents").mkdir(exist_ok=True)
    (out_dir / "episodes").mkdir(exist_ok=True)
    (out_dir / "assets" / "style.css").write_text(STYLE_CSS, encoding="utf-8")

    district_counts = Counter(str(profile.get("district") or "地区不明") for profile in profiles)
    district_order = list(store.town.districts)
    for district in sorted(district_counts):
        if district not in district_order:
            district_order.append(district)

    all_events = []
    for profile in profiles:
        listener_id = str(profile.get("id"))
        for log in logs_by_listener[listener_id]:
            all_events.append((profile, log))
    all_events.sort(
        key=lambda item: (
            str(item[1].get("date", "")),
            str(item[0].get("id", "")),
            str(item[1].get("id", "")),
        ),
        reverse=True,
    )

    district_stats = "".join(
        f'<span class="stat">{_esc(district)}：{district_counts.get(district, 0)}人</span>'
        for district in district_order
    )
    places = "".join(f"<li>{_esc(place)}</li>" for place in store.town.places)
    seasonal = "".join(f"<li>{_esc(event)}</li>" for event in store.town.seasonal_events)
    timeline = "".join(
        f"""<article class="event">
  <p class="meta">{_display_date(log.get("date"))} / {_esc(log.get("place"))}</p>
  <p><a href="residents/{_path_segment(profile.get("id"))}.html">
  {_esc(profile.get("radio_name"))}</a>：{_esc(log.get("event"))}</p>
  <p class="small">{_esc(log.get("feeling"))}</p>
</article>"""
        for profile, log in all_events[:30]
    )
    index_content = f"""<section>
  <h2>この街について</h2>
  <p>{_esc(store.town.name)}は、住民一人ひとりの暮らしの積み重ねが見える街です。</p>
  <p>天気の傾向：{_esc(store.town.weather_tendency) or "—"}</p>
  <div class="stats">
    <span class="stat">住民：{len(profiles)}人</span>{district_stats}
  </div>
</section>
<section>
  <h2>街の施設・店・学校</h2>
  <ul>{places or "<li>まだ登録がありません</li>"}</ul>
</section>
<section>
  <h2>季節の行事</h2>
  <ul>{seasonal or "<li>まだ登録がありません</li>"}</ul>
</section>
<section>
  <h2>最近の出来事</h2>
  <div class="timeline">{timeline or "<p>まだ生活ログがありません。</p>"}</div>
</section>"""
    (out_dir / "index.html").write_text(
        _layout(
            title=f"{store.town.name}の暮らし",
            town_name=store.town.name,
            prefix="",
            content=index_content,
        ),
        encoding="utf-8",
    )

    grouped = []
    for district in district_order:
        members = [
            profile
            for profile in profiles
            if str(profile.get("district") or "地区不明") == district
        ]
        if not members:
            continue
        cards = "".join(_resident_card(profile, "") for profile in members)
        grouped.append(
            f"<section><h2>{_esc(district)}（{len(members)}人）</h2>"
            f'<div class="card-grid">{cards}</div></section>'
        )
    residents_content = "".join(grouped) or "<section><p>まだ住民がいません。</p></section>"
    (out_dir / "residents.html").write_text(
        _layout(title="住民一覧", town_name=store.town.name, prefix="", content=residents_content),
        encoding="utf-8",
    )

    for profile in profiles:
        listener_id = str(profile.get("id"))
        logs = logs_by_listener[listener_id]
        related_ids: list[str] = []
        for log in logs:
            for related_id in log.get("related_listener_ids") or []:
                related = str(related_id)
                if (
                    related in profiles_by_id
                    and related != listener_id
                    and related not in related_ids
                ):
                    related_ids.append(related)
        related_links = "".join(
            f'<li><a href="{_path_segment(related_id)}.html">'
            f"{_esc(profiles_by_id[related_id].get('radio_name'))}</a></li>"
            for related_id in related_ids
        )
        log_html = "".join(
            f"""<article class="event">
  <p class="meta">{_display_date(log.get("date"))} / {_esc(log.get("place"))}</p>
  <p>{_esc(log.get("event"))}</p>
  <p class="small">{_esc(log.get("feeling"))}</p>
</article>"""
            for log in logs
        )
        letter_links = "".join(
            f'<li><a href="../episodes/{int(letter.meta.get("target_episode") or 0)}.html'
            f'#letter-{_path_segment(letter.meta.get("id"))}">第{_esc(letter.meta.get("target_episode"))}回：'
            f"{_esc(letter.meta.get('id'))}</a></li>"
            for letter in letters_by_listener.get(listener_id, [])
            if letter.meta.get("target_episode") is not None
        )
        content = f"""<section>
  <h2>プロフィール</h2>
  <dl>
    <dt>ラジオネーム</dt><dd>{_esc(profile.get("radio_name"))}</dd>
    <dt>年齢</dt><dd>{_esc(profile.get("age"))}歳</dd>
    <dt>性別</dt><dd>{_esc(profile.get("gender"))}</dd>
    <dt>地区</dt><dd>{_esc(profile.get("district"))}</dd>
    <dt>職業</dt><dd>{_esc(profile.get("occupation"))}</dd>
    <dt>性格</dt><dd>{_esc(profile.get("personality"))}</dd>
    <dt>キャッチフレーズ</dt><dd>{_esc(profile.get("catchphrase"))}</dd>
    <dt>こだわり・習慣</dt><dd>{_esc(profile.get("quirk"))}</dd>
    <dt>家族</dt><dd>{_esc(profile.get("family")) or "—"}</dd>
    <dt>初登場</dt><dd>第{_esc(profile.get("first_episode"))}回</dd>
  </dl>
</section>
<section>
  <h2>生活ログ</h2>
  <div class="timeline">{log_html or "<p>まだ生活ログがありません。</p>"}</div>
</section>
<section>
  <h2>関係する住民</h2>
  <ul>{related_links or "<li>まだ記録がありません</li>"}</ul>
</section>
<section>
  <h2>読まれたおたより</h2>
  <ul>{letter_links or "<li>まだ読まれたおたよりがありません</li>"}</ul>
</section>"""
        filename = f"{_path_segment(listener_id)}.html"
        (out_dir / "residents" / filename).write_text(
            _layout(
                title=str(profile.get("radio_name") or listener_id),
                town_name=store.town.name,
                prefix="../",
                content=content,
            ),
            encoding="utf-8",
        )

    episode_cards = []
    for record in records:
        number = int(record["episode"])
        letters = letters_by_episode.get(number, [])
        episode_cards.append(
            f"""<article class="card">
  <p class="meta">第{number}回</p>
  <h3><a href="episodes/{number}.html">{_esc(record.get("theme") or "フリーテーマ")}</a></h3>
  <p>{_esc(record.get("theme_description"))}</p>
  <p class="small">読まれたおたより：{len(letters)}通</p>
</article>"""
        )
        letter_html = "".join(_letter_article(letter, profiles_by_id) for letter in letters)
        detail = f"""<section>
  <h2>テーマ</h2>
  <p>{_esc(record.get("theme") or "フリーテーマ")}</p>
  <p>{_esc(record.get("theme_description"))}</p>
</section>
<section>
  <h2>読まれたおたより</h2>
  {letter_html or "<p>この回で読まれたおたよりはまだ公開されていません。</p>"}
</section>"""
        (out_dir / "episodes" / f"{number}.html").write_text(
            _layout(
                title=f"第{number}回",
                town_name=store.town.name,
                prefix="../",
                content=detail,
            ),
            encoding="utf-8",
        )

    episodes_content = (
        f'<section><div class="card-grid">{"".join(episode_cards)}</div></section>'
        if episode_cards
        else "<section><p>まだ放送回がありません。</p></section>"
    )
    (out_dir / "episodes.html").write_text(
        _layout(
            title="放送回とおたより", town_name=store.town.name, prefix="", content=episodes_content
        ),
        encoding="utf-8",
    )

    return {
        "residents": len(profiles),
        "life_logs": len(all_events),
        "episodes": len(records),
        "read_letters": len(read_letters),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="GitHub Pages 用の住民ビューアを生成する")
    parser.add_argument("--data-dir", type=Path, required=True, help="データリポのパス")
    parser.add_argument("--out", type=Path, required=True, help="生成先ディレクトリ")
    args = parser.parse_args(argv)
    counts = build_site(args.data_dir, args.out)
    print(
        "サイトを生成しました: "
        f"住民{counts['residents']}人 / 生活ログ{counts['life_logs']}件 / "
        f"放送回{counts['episodes']}回 / 読まれたおたより{counts['read_letters']}通"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
