"""부품 카탈로그 — 상품별 대표 사진 주소와 스펙 요약 (2026-12-17).

목록(fetchProductList) 응답에 이미 들어 있는 image.url · description.pc.raw 를 `data/catalog/<slug>.csv` 로 모은다.
배너 스튜디오 '재고구성' 플러그인이 브라우저에서 이 파일을 읽어 부품 호환 판정과 사진에 쓴다.

- 병합 저장: 오늘 목록에 없는 상품도 지우지 않는다(목록에서 빠진 단종품이 창고에는 남아 있다).
- 색상 옵션은 목록이 자기 사진을 안 줘서 대표 상품 사진을 빌린다(image_from_parent=1).
  `fill_variant_images` 가 그런 행만 상품 페이지 og:image 를 한 번 받아 variant_image_url 에 둔다.
"""

from __future__ import annotations

import csv
import re
import time
from pathlib import Path
from typing import Iterable

CATALOG_FIELDS = [
    "product_code",
    "product_name",
    "image_url",
    "image_from_parent",
    "variant_image_url",
    "spec",
    "last_seen",
]

# 옵션 이름(끝 괄호)이 이 낱말을 담으면 색상 옵션으로 본다 — 사진 색이 달라지는 경우만 따로 받는다
COLOR_WORDS = (
    "블랙", "화이트", "실버", "그레이", "핑크", "블루", "레드", "그린", "퍼플", "옐로우", "오렌지", "베이지",
    "민트", "골드", "크림", "스노우", "BLACK", "WHITE", "SILVER", "GRAY", "GREY", "PINK", "BLUE", "RED",
    "GREEN", "PURPLE", "GOLD",
)
_LAST_PAREN = re.compile(r"\(([^()]*)\)\s*$")
_OG_IMAGE = re.compile(r'og:image"?\s*content="([^"]+)"')


def catalog_path(output_dir: Path, slug: str) -> Path:
    return output_dir / "catalog" / f"{slug}.csv"


def read_rows(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as file:
        return {row["product_code"]: {field: row.get(field, "") or "" for field in CATALOG_FIELDS}
                for row in csv.DictReader(file) if row.get("product_code")}


def write_rows(path: Path, rows: Iterable[dict[str, str]]) -> None:
    ordered = sorted(rows, key=lambda row: (len(row["product_code"]), row["product_code"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=CATALOG_FIELDS)
        writer.writeheader()
        writer.writerows({field: row.get(field, "") for field in CATALOG_FIELDS} for row in ordered)


def write_catalog(output_dir: Path, products_by_category: dict, collected_date: str) -> None:
    """products_by_category: {slug: [core.Product]} — 기존 파일에 합쳐 쓴다."""
    for slug, products in products_by_category.items():
        path = catalog_path(output_dir, slug)
        rows = read_rows(path)
        for product in products:
            row = rows.get(product.product_code) or {field: "" for field in CATALOG_FIELDS}
            row["product_code"] = product.product_code
            row["product_name"] = product.product_name or row["product_name"]
            if product.image_url:
                row["image_url"] = product.image_url
                row["image_from_parent"] = "1" if product.image_from_parent else "0"
            elif not row["image_from_parent"]:
                row["image_from_parent"] = "0"
            if product.spec:
                row["spec"] = product.spec
            row["last_seen"] = collected_date
            rows[product.product_code] = row
        write_rows(path, rows.values())


def is_color_option(name: str) -> bool:
    match = _LAST_PAREN.search(name or "")
    if not match:
        return False
    option = match.group(1).upper()
    return any(word in option for word in COLOR_WORDS)


def variant_targets(rows: Iterable[dict[str, str]]) -> list[dict[str, str]]:
    """대표 사진을 빌려 쓰는 색상 옵션 중 아직 자기 사진을 못 받은 행."""
    return [row for row in rows
            if row.get("image_from_parent") == "1" and not row.get("variant_image_url")
            and is_color_option(row.get("product_name", ""))]


def og_image(html: str) -> str:
    match = _OG_IMAGE.search(html or "")
    if not match:
        return ""
    url = match.group(1).replace("&amp;", "&").strip()
    if url.startswith("//"):
        url = "https:" + url
    return url.split("?", 1)[0]


def fill_variant_images(session, catalog_dir: Path, limit: int = 200, delay: float = 0.3, timeout: int = 20,
                        slugs: Iterable[str] | None = None) -> int:
    """색상 옵션 사진을 상품 페이지에서 받아 채운다. 받은 개수를 돌려준다(실패한 행은 다음 실행에 다시).
    limit 은 시도 횟수 — 막혔을 때 수천 건을 기다리며 돌지 않게."""
    done = tried = 0
    wanted = set(slugs) if slugs else None
    for path in sorted(catalog_dir.glob("*.csv")):
        if wanted is not None and path.stem not in wanted:
            continue
        if tried >= limit:
            break
        rows = read_rows(path)
        changed = False
        for row in variant_targets(rows.values()):
            if tried >= limit:
                break
            tried += 1
            url = f"https://prod.danawa.com/info/?pcode={row['product_code']}"
            try:
                response = session.get(url, timeout=timeout)
                response.raise_for_status()
                image = og_image(response.text)
            except Exception as error:  # noqa: BLE001 — 한 상품 실패로 전체를 멈추지 않는다
                print(f"variant image failed {row['product_code']}: {error}", flush=True)
                image = ""
            if image:
                row["variant_image_url"] = image
                changed = True
                done += 1
            if delay > 0:
                time.sleep(delay)
        if changed:
            write_rows(path, rows.values())
    return done
