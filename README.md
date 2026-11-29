# ai-otayori-generator

同じ街に住み続けるリスナーたちが、生活ログの積み重ねからおたよりを出す――
そんなラジオ投稿を生成するプログラムです。

## これは何か

- リスナーは「同じ街の住民」として先に作り置きし、生活ログを溜めていく
- おたよりは、そのログの経験を活かして書く
- 1回の実行で「新規リスナー生成 → 生活ログ更新 → 候補選出 → おたより生成」までを行う
- 生成結果はデータリポジトリへの **PR** として出し、放送後にそのPRの中で既読マークを付けてマージする
- 生成AIは Gemini。MCP サーバーなどで拡張できるよう、ツール提供側の抽象（`ToolProvider`）を置く

## リポジトリ構成（2リポ）

| リポ | 公開範囲 | 役割 |
| --- | --- | --- |
| `ai-otayori-generator`（このリポ） | Public | 生成プログラム、プロンプト、GitHub Actions |
| `ai-otayori-generator-data` | Private | 街・リスナー・生活ログ・おたより・既読記録 |

データの繋ぎ方は git submodule ではなく、Actions で2リポを横並び checkout し、
`--data-dir` でデータ側だけを触る。詳しくは [docs/spec-otayori.md](docs/spec-otayori.md) を参照。

## セットアップ

Python と uv は mise で入れる。

```sh
mise install
uv sync
```

- Python: 3.15（2026-11-29 時点の最新安定版 3.15.2）
  - 依存パッケージに 3.15 対応の wheel が無い場合は 3.14 へ落とすこと（`mise.toml` / `pyproject.toml` の両方を直す）
- パッケージ管理: uv
- linter / formatter: ruff

## 使い方

```sh
# リスナー生成（初回・追加・単独実行、すべて同じ振る舞い）
uv run generate-listeners --count 20 --data-dir ../ai-otayori-generator-data

# おたより生成（新規リスナー生成・ログ更新・候補選出・生成まで一括）
uv run generate-letters --new-listeners 3 --letters 5 --data-dir ../ai-otayori-generator-data
```

引数の既定値は未定（`docs/spec-otayori.md` の「未決」参照）。
`--count` / `--new-listeners` / `--letters` はすべて引数で指定でき、固定のペースは設計に埋め込まない。

## 仕様

- [docs/spec-listener.md](docs/spec-listener.md) — リスナー生成・生活ログ・候補選出
- [docs/spec-otayori.md](docs/spec-otayori.md) — おたより生成・テーマ・PR運用・既読・持ち越し
- データ形式（各JSONのスキーマ）の正本は、データリポ `ai-otayori-generator-data` の `docs/spec.md`

## 守ること（公開リポとして）

- Actions のログには **件数・episode 番号・テーマだけ** を出す。プロンプト全文・リスナーのプロフィール・おたより本文は標準出力しない（理由は量の制限ではなく、公開リポのログは誰でも読めるため）
- 生成物を Artifact に上げない（公開リポの Artifact は外から落とせる）。成果物の出口はデータリポへのコミット（PR）だけ
- 生成 Workflow の起動は `workflow_dispatch` / `schedule` のみ。外部からの PR で Secrets 付き Workflow が動く形（`pull_request_target` 等）は使わない
- PR 向けのテスト Workflow は別に分け、Secrets なし・読み取り権限のみにする
- APIキーやデータリポ書き込み用トークンは Secrets に入れる。コードや設定ファイルに直書きしない

## ライセンス

0BSD（BSD Zero Clause License）。詳細は `LICENSE` を参照。
使用・改変・再配布・商用利用は自由で、著作権表示を残す義務はない。
データリポ（`ai-otayori-generator-data`、Private）にはライセンスを付けない。
