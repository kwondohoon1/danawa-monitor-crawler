"""Lowest price without cash-only malls (with shipping fee) for every GPU/RAM/SSD product.

The list-page price is the lowest of *all* malls, including cash-only specialist shops
(일반 전문몰, 카드/현금 동일 전문몰 such as 컴오아시스) that we do not compete with. Danawa's product
page groups offers by mall type; its '오픈마켓' group (11번가, G마켓, 옥션, 네이버 스마트스토어 ...) and
'백화점/홈쇼핑/종합몰' group (SSG, 롯데ON, 하이마트 ...) are fetched per product here, and the
offer with the lowest price + shipping fee among believable offers is written to

    data/latest/<category>_open.csv
    data/hourly/<day>/<category>_open_<HH>.csv

Fake low prices are skipped in two ways:
  - brand-new G마켓·옥션 listings far below the believable price (see listings.py — the 2026-11 scam wave),
    and listings in data/blocked_listings.csv;
  - offers far below the all-mall price that price_outliers has already cleaned (an open-market offer
    far below it can only be the same fake listing) — unless the offer is an established G마켓·옥션 listing.
The next believable offer from another seller is written too (price2/ship2/mall2), so a lowest price
that stands alone can be seen at a glance.
"""

from __future__ import annotations

import csv
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from .core import BASE_URL, call_server_action, make_session, write_csv
from .session import per_thread
from .listings import ELEVEN, Listings, split
from .price_outliers import CONSENSUS_MALLS, OUTLIER_RATIO, _SKIP_NAME, _int


OPEN_FIELDS = ["product_code", "product_name", "price", "shipping", "mall", "offers", "removed", "price2", "ship2", "mall2"]
# 상품 페이지의 '쇼핑몰별 최저가' 판매 목록 (Next.js 서버 액션). 옛 info/ajax/getPartPriceCompareMallList.ajax.php 는
# 2026-11 부터 403. 인자: [상품코드, [분류1~4], 정렬·필터, {묶음: 받을 개수}] — 분류를 0 으로 줘도 같은 목록이 온다.
OFFER_ACTION = "getPriceCompareTabAction"
OFFER_SECTIONS = ("openMarket", "affiliate")   # 오픈마켓, 백화점/홈쇼핑/종합몰 (현금몰 cardCash·publicSell 은 안 씀)
OFFERS = 10              # 상품당 묶음별로 받는 판매 수 (가격순)
WORKERS = 8

_ITEM = re.compile(r'<div class="diff_item[^"]*"[^>]*>(.*?)(?=<div class="diff_item|\Z)', re.S)
_MALL = re.compile(r"cmpnyc=(\w+)")
_CODE = re.compile(r"link_pcode=(\w+)")
_NAME = re.compile(r'<img[^>]*alt="([^"]*)"|class="txt_logo">([^<]*)<')
_PRICE = re.compile(r'class="prc_c">([\d,]+)<')
_SHIP = re.compile(r'class="ship">\(([^)]*)\)')


def shipping_fee(text: str) -> int | None:
    """'무료배송' -> 0, '배송비 3,000원' -> 3000, 알 수 없음(유/무료 등) -> None."""
    if "무료" in text and "유/무료" not in text:
        return 0
    digits = re.sub(r"[^\d]", "", text)
    return int(digits) if digits else None


def offers_from_sections(result: dict) -> list[dict]:
    """서버 액션 판매 목록(sections) -> [{price, mall, name, shipping, code}] 가격순."""
    offers = []
    for section in result.get("sections") or []:
        if section.get("sectionType") not in OFFER_SECTIONS:
            continue
        for item in section.get("items") or []:
            price, mall = item.get("rawPrice"), item.get("companyCode")
            if not isinstance(price, int) or not mall:
                continue
            label = str(item.get("shop") or mall).strip()
            if item.get("hasNpay"):
                label += "(스마트스토어)"
            shipping = shipping_fee(item.get("delivery") or "") if item.get("delivery") else item.get("deliveryPrice")
            offers.append({"price": price, "mall": mall, "name": label, "shipping": shipping,
                           "code": str(item.get("linkProductCode") or "")})
    return sorted(offers, key=lambda o: o["price"])


def parse_offers(html: str) -> list[dict]:
    """오픈마켓·종합몰 판매 목록 -> [{price, mall, name, shipping, code}] 가격순 (code = 그 쇼핑몰의 상품번호).
    서버 액션 응답(JSON)과 옛 AJAX HTML 둘 다 읽는다."""
    if html.lstrip().startswith("{"):
        return offers_from_sections(json.loads(html))
    offers = []
    for item in _ITEM.findall(html):
        mall, price, name = _MALL.search(item), _PRICE.search(item), _NAME.search(item)
        if not (mall and price):
            continue
        ship, code = _SHIP.search(item), _CODE.search(item)
        label = (name.group(1) or name.group(2)).strip() if name else mall.group(1)
        if 'class="npay"' in item:
            label += "(스마트스토어)"
        offers.append({"price": int(price.group(1).replace(",", "")), "mall": mall.group(1), "name": label,
                       "shipping": shipping_fee(ship.group(1)) if ship else None, "code": code.group(1) if code else ""})
    return sorted(offers, key=lambda o: o["price"])


def default_fetch() -> Callable[[str], str]:
    session = per_thread(make_session)   # 스레드 풀에서 부른다 — curl_cffi 세션은 스레드마다 따로
    options = {"sortType": "minPrice", "postPriceYN": False, "cardSaleYN": False, "openMarketMallCodes": [],
               "affiliateMallCodes": [], "deliveryLeftRight": False, "warrantyYN": False}

    def fetch(code: str) -> str:
        # 오픈마켓 + 백화점/홈쇼핑/종합몰 (현금몰인 '카드/현금 동일 전문몰'·'일반 전문몰'은 받지 않음)
        args = [int(code), [0, 0, 0, 0], options, {section: OFFERS for section in OFFER_SECTIONS}]
        result = call_server_action(session(), f"{BASE_URL}/info/?pcode={code}", "info", OFFER_ACTION, args, 15)
        return json.dumps(result, ensure_ascii=False)

    return fetch


def _read_rows(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def _products(output_dir: Path, day: str, category: str) -> list[tuple[str, str, int]]:
    """(코드, 이름, 오늘 전체 쇼핑몰 최저가) — 오늘 가격이 있는 상품만, 중고·해외구매·리퍼·벌크 제외."""
    rows = _read_rows(output_dir / "latest" / f"{category}.csv")
    return [(row["product_code"], row["product_name"], _int(row.get(day))) for row in rows
            if _int(row.get(day)) and not _SKIP_NAME.search(row["product_name"])]


def pick(offers: list[dict], floor: float) -> tuple[dict | None, list[dict]]:
    """믿을 만한 판매(floor 이상이거나 여러 판매처가 같은 값, 10% 이내, 또는 오래된 G마켓·옥션 판매) 중
    상품가+배송비가 가장 싼 판매 -> (offer, 믿을 수 없어 뺀 판매들)."""
    for i, offer in enumerate(offers):
        near = {o["name"] for o in offers[i:] if o["price"] <= offer["price"] * 1.1}
        if offer["price"] >= floor or len(near) >= CONSENSUS_MALLS or offer.get("trusted"):
            return min(offers[i:], key=lambda o: (o["price"] + (o["shipping"] or 0), o["price"])), offers[:i]
    return None, offers


def runner_up(offers: list[dict], chosen: dict) -> dict | None:
    """고른 판매 말고 다른 판매처의 가장 싼 판매(상품가+배송비) — 최저가가 혼자 튀는지 보는 용도."""
    others = [o for o in offers if o is not chosen and o["name"] != chosen["name"]]
    return min(others, key=lambda o: (o["price"] + (o["shipping"] or 0), o["price"])) if others else None


def collect_category(output_dir: Path, day: str, hour: int, category: str, fetch: Callable[[str], str] | None = None) -> list[dict[str, str]]:
    products = _products(output_dir, day, category)
    if not products:
        return []
    latest = output_dir / "latest" / f"{category}_open.csv"
    previous = {row["product_code"]: row for row in _read_rows(latest)}
    fetch = fetch or default_fetch()
    listings = Listings(output_dir)

    def get(item):
        code, name, _ = item
        try:
            return parse_offers(fetch(code))
        except Exception as error:  # 못 읽은 상품은 직전 값을 쓴다
            print(f"  {category} {code}: open-market list failed ({error})", flush=True)
            return None

    started = time.time()
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        fetched = list(pool.map(get, products))
    # 가장 싼 판매가 11번가면 스토어를 미리 병렬로 읽어 둔다 (막아 둔 스토어 확인용, 한 번 읽은 상품은 기록돼 다시 안 읽음)
    if listings.block_stores:
        codes = {offers[0]["code"] for offers in fetched if offers and offers[0].get("mall") in ELEVEN and offers[0].get("code")}
        with ThreadPoolExecutor(max_workers=WORKERS) as pool:
            list(pool.map(listings.store_of, codes))

    rows, failed, skipped = [], 0, 0
    for (code, name, all_mall), offers in zip(products, fetched):
        if offers is None:
            failed += 1
            if code in previous:
                rows.append({**previous[code], "product_name": name})
            continue
        if code in listings.block_products:
            continue                                           # 수동 제외 상품
        # 새 G마켓·옥션 상품의 사기 가격·수동 제외 상품번호를 먼저 뺀다
        total = len(offers)
        offers, scam = split(offers, day, listings)
        # 전체 쇼핑몰 최저가는 price_outliers 가 사기 가격을 이미 걸러낸 값.
        # 오픈마켓 가격은 그보다 싸게 나올 수 없으므로, 크게 싸면 같은 사기 판매로 보고 건너뛴다.
        offer, removed = pick(offers, all_mall * OUTLIER_RATIO)
        if offer is None:
            continue                                           # 믿을 만한 오픈마켓 판매 없음
        skipped += bool(removed or scam)
        second = runner_up([o for o in offers if o not in removed], offer)
        rows.append({
            "product_code": code, "product_name": name, "price": str(offer["price"]),
            "shipping": "" if offer["shipping"] is None else str(offer["shipping"]), "mall": offer["name"],
            "offers": str(total),
            "removed": " ".join([f"{o['name']}:{o['price']}({why})" for o, why in scam] + [f"{o['name']}:{o['price']}" for o in removed]),
            "price2": str(second["price"]) if second else "",
            "ship2": "" if second is None or second["shipping"] is None else str(second["shipping"]),
            "mall2": second["name"] if second else "",
        })

    listings.save()
    write_csv(latest, OPEN_FIELDS, rows)
    write_csv(output_dir / "hourly" / day / f"{category}_open_{hour:02d}.csv", OPEN_FIELDS, rows)
    print(f"{category}: open-market prices for {len(rows)}/{len(products)} products in {time.time() - started:.0f}s"
          f" (skipped fake low {skipped}, failed {failed})", flush=True)
    return rows


def collect_open_market(output_dir: Path, day: str, hour: int, categories, fetch_factory=None) -> dict[str, list[dict[str, str]]]:
    return {category: collect_category(output_dir, day, hour, category, fetch_factory(category) if fetch_factory else None)
            for category in categories}
