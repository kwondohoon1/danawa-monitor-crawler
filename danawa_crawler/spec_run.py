"""스펙 수집(모니터·TV·키보드·노트북)이 함께 쓰는 병렬 실행. 다나와가 막은 날은 초반에 멈춘다.

2026-12-11 부터 막힌 날에도 상품 수천 개를 재시도까지 끝까지 요청했고(하루 수십 번 실행), 실패 시각만
바뀐 파일이 매번 커밋됐다 → 처음 STOP_AFTER 개가 전부 실패하면 나머지는 요청하지 않는다.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Callable

STOP_AFTER = 100


def fetch_specs(items: list, fetch: Callable[[object], dict[str, str]], workers: int, label: str) -> list[dict[str, str]] | None:
    """items 순서대로의 결과 행. 하나도 못 읽었으면 None (부르는 쪽은 기존 파일을 그대로 둔다)."""
    rows: list[dict[str, str]] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for batch in (items[:STOP_AFTER], items[STOP_AFTER:]):   # 앞 묶음이 전부 실패하면 뒤는 시작하지 않는다
            for row in executor.map(fetch, batch):
                rows.append(row)
                if len(rows) % 100 == 0 or len(rows) == len(items):
                    print(f"{label}: {len(rows)}/{len(items)}")
            if rows and all(row["fetch_status"] == "error" for row in rows):
                print(f"{label}: the first {len(rows)} products all failed ({rows[-1]['error']}) - keeping the previous file", flush=True)
                return None
    return rows
