"""부품 카탈로그의 색상 옵션 사진 채우기 — 목록이 옵션 사진을 안 줘서 상품 페이지 og:image 를 한 번 받는다."""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from danawa_crawler.catalog import fill_variant_images  # noqa: E402
from danawa_crawler.core import make_session  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", default="data/catalog", help="카탈로그 폴더")
    parser.add_argument("--limit", type=int, default=200, help="한 번에 시도할 최대 상품 수")
    parser.add_argument("--delay", type=float, default=0.3)
    parser.add_argument("--category", action="append", help="이 카테고리 파일만 (여러 번 가능)")
    args = parser.parse_args()
    catalog_dir = ROOT / args.catalog
    if not catalog_dir.exists():
        print("no catalog yet", flush=True)
        return 0
    done = fill_variant_images(make_session(), catalog_dir, limit=args.limit, delay=args.delay,
                               slugs=args.category)
    print(f"variant images filled: {done}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
