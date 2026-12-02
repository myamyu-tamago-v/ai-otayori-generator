# AGENTS.md — ai-otayori-generator

このリポは「同じ街に住み続けるリスナーの生活からおたよりを生成する」プログラム側（Public）です。
データ（街・住民・おたより本文）は置かない。データはすべて Private の `ai-otayori-generator-data` 側。

## 決定済みの設計（変えない）

- リスナーは同じ街の住民として先に作り置きし、生活ログを溜める。おたよりはそのログの経験から書く
- リピーター判定は保存しない。投稿回数・既読回数・在住 episode 数から毎回導出する
- 転出はなし。住民は増えるだけで減らない
- リスナー生成は単一の共通の振る舞い（`generate-listeners --count N`）に統一する
  - 初回実行も、おたより生成時の追加も、単独での大量追加も、同じコマンド
  - 生成時は既存住民の分布（年代・職業・地区・ラジオネーム傾向）を読み、偏りをならす
  - 新規が既存住民の家族・同僚・ご近所として関係を持つ場合もある
  - 採番はデータ側 `manifest.json` の次の ID から連番
- おたより生成時は新規リスナーを必ず何人か迎える（引数 `new_listeners`）
- 生成結果はデータリポへの **PR** として出す。PR はその回の台本兼・確定待ちの回
  - 放送後、その PR の中で既読マークを付ける（`status: pending → read`、`read_at` を記入し、PR ブランチへ追加コミット）
  - マージ ＝ その回の確定。未読（pending）のおたよりは次回候補に持ち越す
  - 前回の生成 PR が未マージなら、次の生成 Workflow は冒頭で検知して止まる
- プロンプトはこのリポ（Public）に置く
- ライセンスは 0BSD（BSD Zero Clause License）。著作権表示の保持義務なし。データリポにはライセンスを付けない
- 生成 AI は Gemini。`src/ai/` に `ToolProvider` という抽象を置き、MCP サーバーは設定ファイル追加で足せる形にする
- 既定モデルは Flash Lite 系の現行最新 `gemini-3.5-flash-lite`（2026-12-02 決定）。環境変数 `GEMINI_MODEL` で差し替え可能

## 技術スタック

- Python 3.15（2026-11-29 時点の最新安定版 3.15.2）。依存に wheel が無い場合は 3.14 へ落とす
- uv（パッケージ管理）、ruff（linter / formatter）
- Python と uv は mise でインストールする前提（`mise.toml` 参照）

## 仕様索引（この仕様はこれを見てね）

- リスナーの作り方・生活ログ・候補選出 → `docs/spec-listener.md`
- おたより生成・テーマ・PR運用・既読マーク・持ち越し → `docs/spec-otayori.md`
- データ形式（manifest / profile / life_log / おたより Frontmatter / episodes の各JSONスキーマ） → データリポ `ai-otayori-generator-data` の `docs/spec.md` が正本。こちらに二重に書かない

## 開発コマンド

```sh
uv run ruff check .        # lint
uv run ruff format .       # format
uv run pytest              # テスト
```

プログラムの実行コマンド（`generate-listeners` / `generate-letters`）は各 spec を参照。

## 開発ルール

- データ側の形式を変えるときは、データ側 `manifest.json` の `schema_version` を上げ、コード側は起動時にバージョンを確認して合わなければ生成せずエラーで止まること。形式変更は `migrations/` ＋専用 Workflow で一括変換する
- 公開リポの Actions ログにプロンプト全文・プロフィール・おたより本文を出さない。ログに出してよいのは件数・episode 番号・テーマまで
  - 理由はログの量の制限ではない（ステップログのサイズ上限は公式に無く、保存期間は既定90日）。公開リポのログは誰でも読めるため、Private なデータの中身をそこに出すと非公開にした意味が無くなる、という理由
  - データ側（Private）の Workflow ログの中ではこの限りではない
- 生成物を Artifact に上げない
- 生成 Workflow は `workflow_dispatch` / `schedule` のみ
- 秘密情報（Gemini APIキー、データリポ書き込み用トークン）は Secrets のみ。直書き禁止
- データリポへの書き込みは Fine-grained PAT（対象はデータリポのみ、`Contents` / `Pull requests`: Read and write）。発行名義はマシンアカウント `sakuramochi-kinako` が望ましい
- 1つの生成実行は 1つの取引として扱う。新規リスナー生成・ログ更新・候補選出・おたより生成の途中で失敗したら、データ側に半端な変更を残さないこと

## 未決（ここを勝手に決めない）

- 街の設定（名前、規模、施設、地区）— データ側 `town/town.yaml` で決める
- Workflow 引数の既定値（1回のおたより本数、生活ログ更新人数など）
- MCP 連携の具体化（土台の抽象だけ先に用意する）
