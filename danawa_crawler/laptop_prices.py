from __future__ import annotations

import argparse
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from danawa_crawler.core import (
    BASE_URL,
    Category,
    CrawlerError,
    Product,
    category_page_url,
    fetch_ajax_product_list,
    fetch_list_context,
    has_next_page,
    make_session,
    merge_products,
    now_kst_iso,
    parse_products,
    write_history,
    write_latest,
)


LAPTOP_CATEGORY = Category(
    slug="laptop",
    name="노트북",
    url="https://prod.danawa.com/list/?cate=112758",
)


@dataclass(frozen=True)
class LaptopMaker:
    label: str
    maker_name: str


LAPTOP_MAKERS = [
    LaptopMaker("ACER", "에이서"),
    LaptopMaker("ASUS", "ASUS"),
    LaptopMaker("DELL", "DELL"),
    LaptopMaker("GIGABYTE", "GIGABYTE"),
    LaptopMaker("MSI", "MSI"),
    LaptopMaker("LENOVO", "레노버"),
    LaptopMaker("HP", "HP"),
    LaptopMaker("삼성", "삼성전자"),
    LaptopMaker("LG", "LG전자"),
]


def laptop_maker_codes(session, context, timeout: int) -> dict[str, str]:
    """제조사 이름 -> 다나와 제조사 코드. 새 목록(서버 액션)은 이름이 아니라 코드로 거른다(예: 에이서 2109)."""
    response = session.get(
        f"{BASE_URL}/api/list/search-option/",
        params={"categoryCode": context.list_category_code, "mode": "extend"},
        timeout=timeout,
    )
    response.raise_for_status()
    for group in response.json().get("filterGroups") or []:
        if group.get("type") == "maker":
            # baseOptions 는 처음 보이는 10곳뿐 — GIGABYTE 같은 나머지는 sortableOptions('더보기')에 있다
            options = list(group.get("allOptions") or group.get("baseOptions") or [])
            for more in (group.get("sortableOptions") or {}).values():
                options += more if isinstance(more, list) else []
            return {str(option.get("label")): str(option.get("value")) for option in options if option.get("value")}
    raise CrawlerError("Danawa laptop list has no maker filter")


def fetch_laptop_maker_page(
    session,
    context,
    referer_url: str,
    maker_code: str,
    page: int,
    list_count: int,
    timeout: int,
):
    return fetch_ajax_product_list(
        session=session,
        context=context,
        page=page,
        list_count=list_count,
        referer=referer_url,
        timeout=timeout,
        search_maker=maker_code,
    )


def crawl_laptop_prices(
    output_dir: Path,
    history_days: int,
    history_file_days: int,
    list_count: int,
    max_pages_per_maker: int,
    delay: float,
    timeout: int,
    workers: int,
) -> int:
    collected_at = now_kst_iso()
    collected_date = collected_at[:10]
    referer_url = category_page_url(LAPTOP_CATEGORY, 1, list_count)
    context = fetch_list_context(LAPTOP_CATEGORY, list_count, timeout)
    codes = laptop_maker_codes(make_session(), context, timeout)
    makers = []
    for maker in LAPTOP_MAKERS:
        if maker.maker_name in codes:
            makers.append((maker, codes[maker.maker_name]))
        else:
            print(f"[laptop] {maker.label}: Danawa has no maker filter '{maker.maker_name}' now, skipped")
    if not makers:
        raise CrawlerError("None of the laptop makers is in Danawa's maker filter")

    products_by_code: dict[str, Product] = {}

    def fetch_maker_page(maker: LaptopMaker, code: str, page: int) -> tuple[LaptopMaker, int, list[Product], bool]:
        page_session = make_session()
        html = fetch_laptop_maker_page(
            session=page_session,
            context=context,
            referer_url=referer_url,
            maker_code=code,
            page=page,
            list_count=list_count,
            timeout=timeout,
        )
        return maker, page, parse_products(html, LAPTOP_CATEGORY, collected_at), has_next_page(html, page)

    with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
        futures = {
            executor.submit(fetch_maker_page, maker, code, page): (maker, page)
            for maker, code in makers
            for page in range(1, max_pages_per_maker + 1)
        }
        for future in as_completed(futures):
            maker, page, products, next_page = future.result()
            added = merge_products(products_by_code, products)
            print(
                f"[laptop] {maker.label} page {page}: "
                f"{len(products)} products, {added} new, {len(products_by_code)} total"
            )
            if not next_page and page < max_pages_per_maker:
                print(f"[laptop] {maker.label} page {page}: no next page advertised")
            if delay > 0:
                time.sleep(delay)

    products = sorted(products_by_code.values(), key=lambda product: product.product_name)
    write_latest(output_dir, {"laptop": products}, collected_date, history_days, write_combined=False)
    write_history(output_dir, {"laptop": products}, collected_date, history_file_days)
    return len(products)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Collect laptop prices for selected Danawa makers.")
    parser.add_argument("--output", default="data", help="Output data directory.")
    parser.add_argument("--history-days", type=int, default=8, help="Date columns for latest CSV.")
    parser.add_argument("--history-file-days", type=int, default=60, help="Date columns for history CSV.")
    parser.add_argument("--list-count", type=int, default=90, help="Danawa list count per page.")
    parser.add_argument("--max-pages-per-maker", type=int, default=2, help="Safety page limit per maker.")
    parser.add_argument("--workers", type=int, default=24, help="Parallel maker page fetches.")
    parser.add_argument("--delay", type=float, default=0.05, help="Delay between maker pages.")
    parser.add_argument("--timeout", type=int, default=20, help="HTTP timeout in seconds.")
    parser.add_argument("--fail-on-empty", action="store_true", help="Exit with error if no laptop products are saved.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    total = crawl_laptop_prices(
        output_dir=Path(args.output),
        history_days=args.history_days,
        history_file_days=args.history_file_days,
        list_count=args.list_count,
        max_pages_per_maker=args.max_pages_per_maker,
        delay=args.delay,
        timeout=args.timeout,
        workers=args.workers,
    )
    print(f"Saved {total} laptop products to {args.output}")
    if args.fail_on_empty and total == 0:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
