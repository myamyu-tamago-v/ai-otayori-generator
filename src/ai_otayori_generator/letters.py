"""おたより生成コマンド（generate-letters）。

未実装。おたより生成は次の PR で実装する（docs/spec-otayori.md 参照）。
エントリポイントだけ先に置いてある。
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    print("generate-letters は未実装です（次の PR で実装します）", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
