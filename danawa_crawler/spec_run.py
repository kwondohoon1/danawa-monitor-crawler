"""스펙 수집(모니터·TV·키보드·노트북)이 함께 쓰는 병렬 실행. 다나와가 막은 날은 초반에 멈춘다.

2026-12-11 부터 막힌 날에도 상품 수천 개를 재시도까지 끝까지 요청했고(하루 수십 번 실행), 실패 시각만
바뀐 파일이 매번 커밋됐다 → 처음 STOP_AFTER 개가 전부 실패하면 나머지는 요청하지 않는다.
"""

from __future__ import annotations

import csv
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

STOP_AFTER = 100


def known_specs(output_path: Path) -> dict[str, dict[str, str]]:
    """이미 스펙을 받아 둔 상품(다나와에 스펙이 없는 상품 포함). --only-missing 이 다시 요청하지 않을 상품들."""
    if not output_path.exists():
        return {}
    with output_path.open("r", encoding="utf-8-sig", newline="") as file:
        return {row["product_code"]: row for row in csv.DictReader(file) if row.get("fetch_status") in ("ok", "no_spec")}


def fetch_specs(items: list, fetch: Callable[[object], dict[str, str]], workers: int, label: str,
                known: dict[str, dict[str, str]] | None = None) -> list[dict[str, str]] | None:
    """items 순서대로의 결과 행. known 에 있는 상품은 요청하지 않고 그 행을 쓴다.
    막힌 것으로 보이면 None (부르는 쪽은 기존 파일을 그대로 둔다)."""
    known = known or {}
    todo = [item for item in items if item.product_code not in known]
    if known:
        print(f"{label}: {len(items) - len(todo)} already known, fetching {len(todo)}", flush=True)
    rows: list[dict[str, str]] = []
    with ThreadPoolExecutor(max_workers=workers) as executor:
        for batch in (todo[:STOP_AFTER], todo[STOP_AFTER:]):   # 앞 묶음이 전부 실패하면 뒤는 시작하지 않는다
            for row in executor.map(fetch, batch):
                rows.append(row)
                if len(rows) % 100 == 0 or len(rows) == len(todo):
                    print(f"{label}: {len(rows)}/{len(todo)}")
            # 새 상품 몇 개만 받다가 다 실패한 것은 막힌 게 아니라 그 상품들 문제일 수 있다 (known 이 있을 때)
            if rows and all(row["fetch_status"] == "error" for row in rows) and (not known or len(rows) >= STOP_AFTER):
                print(f"{label}: the first {len(rows)} products all failed ({rows[-1]['error']}) - keeping the previous file", flush=True)
                return None
    fetched = {row["product_code"]: row for row in rows}
    return [fetched.get(item.product_code) or {**known[item.product_code], "product_name": item.product_name} for item in items]
