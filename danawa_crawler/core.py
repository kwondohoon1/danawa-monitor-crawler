from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sys
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from html import unescape as html_unescape
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

from . import session as browser_session


BASE_URL = "https://prod.danawa.com"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36"
)
REQUEST_RETRIES = 6
REQUEST_BACKOFF = 1.0
RETRY_STATUS_CODES = (429, 500, 502, 503, 504)

PRICE_BASE_FIELDS = ["product_code", "product_name"]
PRICE_DATE_FIELD = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEFAULT_PRICE_HISTORY_DAYS = 8
DEFAULT_HISTORY_FILE_DAYS = 60
SUPPLEMENTAL_SORT_METHODS = ["NEW"]
KST = timezone(timedelta(hours=9))


def now_kst_iso() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Category:
    slug: str
    name: str
    url: str
    pages: int | None = None
    start_page: int = 1
    add_delivery: bool = False  # 목록 가격을 다나와 '배송비포함' 옵션으로 받음 (상품 페이지 최저가와 같은 기준)
    # 다나와 목록 필터(옵션 전체보기의 체크박스). 값 하나가 searchAttributeValue[] 하나:
    # '속성번호|값번호|값번호|OR' (예: 모니터 디스플레이 기술 Mini LED = 373925|1145746|1145746|OR)
    search_attributes: tuple[str, ...] = ()


@dataclass(frozen=True)
class DanawaListContext:
    category_code: str
    list_category_code: str
    physics_cate1: str
    physics_cate2: str
    physics_cate3: str
    physics_cate4: str
    group: str
    depth: str
    power_link_keyword: str
    current_category_code: str
    category_mapping_code: str
    package_type: str
    package_limit: str
    price_unit: str
    price_unit_value: str
    price_unit_class: str
    cm_recommend_sort: str
    cm_recommend_sort_default: str
    bundle_image_preview: str
    maker_display_yn: str
    discount_product_rate: str
    initial_price_display: str
    dpg_zone_category: str
    assembly_gallery_category: str
    quick_delivery_category_yn: str
    quick_delivery_display: str
    price_unit_sort: str
    price_unit_sort_order: str
    simple_description_display_yn: str
    simple_description_open: str
    mall_min_price_display_yn: str
    product_list_api: str
    dnw_switch_yn: str
    add_delivery: str
    coupang_member_sort: str
    coupang_member_sort_layer_type: str
    sort_method: str
    total_count: int | None
    search_attributes: tuple[str, ...] = ()


@dataclass(frozen=True)
class PriceRange:
    min_price: int
    max_price: int

    def label(self) -> str:
        return f"{self.min_price:,}-{self.max_price:,}"


@dataclass(frozen=True)
class SegmentResult:
    products: list[Product]
    total_count: int | None
    pages: int
    stopped_on_duplicate: bool
    # 목록에 실린 상품(대표 상품) 코드 -> 가격. 다나와 totalCount 는 이것을 센다(용량·색상 옵션은 안 셈).
    # 옵션까지 펼친 products 수로 비교하면 옵션이 많은 키보드에서 '다 받았다'고 잘못 판단했다(2026-12).
    listed: dict[str, int | None] = field(default_factory=dict)


@dataclass(frozen=True)
class Product:
    category: str
    product_code: str
    product_name: str
    price: int | None
    price_text: str
    product_url: str
    collected_at: str
    # 목록 응답에 같이 오는 대표 사진(쿼리 뺀 원본 주소)과 스펙 요약. 부품 카탈로그(catalog.py)에만 쓴다.
    image_url: str = ""
    spec: str = ""
    # 색상·용량 옵션은 자기 사진이 비어 와서 대표 상품 사진을 빌려 쓴다 — 색이 다를 수 있다는 표시
    image_from_parent: bool = False


@dataclass(frozen=True)
class ListPage:
    """새 목록(서버 액션 fetchProductList) 한 페이지. parse_products·total_count_from_html·has_next_page 가
    옛 AJAX 목록 HTML 대신 받는다."""

    products: tuple[dict, ...]
    total_count: int | None
    has_next: bool
    add_delivery: bool  # True 면 배송비 포함가(price.total)를 쓴다 — 옛 목록의 '배송비포함' 옵션과 같은 기준


class CrawlerError(RuntimeError):
    pass


class SeleniumFetcher:
    def __init__(self, timeout: int = 20) -> None:
        self.timeout = timeout
        self.driver = None

    def get(self, url: str) -> str:
        if self.driver is None:
            from selenium import webdriver
            from selenium.webdriver.chrome.options import Options

            options = Options()
            options.add_argument("--headless=new")
            options.add_argument("--window-size=1920,1080")
            options.add_argument("--disable-gpu")
            options.add_argument("--no-sandbox")
            options.add_argument("--disable-dev-shm-usage")
            options.add_argument("lang=ko-KR")
            options.add_argument(f"user-agent={DEFAULT_USER_AGENT}")
            self.driver = webdriver.Chrome(options=options)

        from selenium.webdriver.common.by import By
        from selenium.webdriver.support import expected_conditions as EC
        from selenium.webdriver.support.ui import WebDriverWait

        self.driver.get(url)
        WebDriverWait(self.driver, self.timeout).until(
            EC.presence_of_element_located((By.CSS_SELECTOR, "li[id^='productItem']"))
        )
        time.sleep(1)
        return self.driver.page_source

    def close(self) -> None:
        if self.driver is not None:
            self.driver.quit()
            self.driver = None


def normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def load_categories(config_path: Path) -> list[Category]:
    categories: list[Category] = []
    with config_path.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        for row in reader:
            slug = normalize_space(row.get("slug", ""))
            name = normalize_space(row.get("name", ""))
            url = normalize_space(row.get("url", ""))
            pages_text = normalize_space(row.get("pages", ""))
            # 없는 열은 DictReader 가 None 으로 채운다 (search_attributes 를 안 쓰는 줄)
            attributes = tuple(normalize_space(row.get("search_attributes") or "").split())
            if not slug or not name or not url:
                continue
            pages = max(1, int(pages_text)) if pages_text else None
            categories.append(Category(slug=slug, name=name, url=url, pages=pages, search_attributes=attributes))
    if not categories:
        raise CrawlerError(f"No categories found in {config_path}")
    return categories


def category_code_from_url(url: str) -> str | None:
    query = parse_qs(urlparse(url).query)
    for key in ("cate", "categoryCode", "listCategoryCode"):
        values = query.get(key)
        if values:
            return values[0]
    return None


def update_query(url: str, updates: dict[str, str | int]) -> str:
    parts = urlparse(url)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    for key, value in updates.items():
        query[key] = str(value)
    return urlunparse(parts._replace(query=urlencode(query)))


def category_page_url(category: Category, page: int, list_count: int) -> str:
    updates: dict[str, str | int] = {
        "page": page,
        "listCount": list_count,
        "viewMethod": "LIST",
    }
    code = category_code_from_url(category.url)
    if code:
        updates["categoryCode"] = code
        updates["listCategoryCode"] = code
    return update_query(category.url, updates)


def fetch_with_requests(session: requests.Session, url: str, timeout: int) -> str:
    response = session.get(url, timeout=timeout)
    response.raise_for_status()
    if not response.encoding or response.encoding.lower() == "iso-8859-1":
        response.encoding = getattr(response, "apparent_encoding", None) or "utf-8"
    return response.text


def extract_js_object_body(html: str, variable_name: str) -> str:
    match = re.search(rf"var\s+{re.escape(variable_name)}\s*=\s*\{{(?P<body>.*?)\}};", html, re.S)
    if not match:
        raise CrawlerError(f"Could not find {variable_name} in Danawa list page")
    return match.group("body")


def js_object_value(body: str, key: str, default: str = "") -> str:
    pattern = rf"{re.escape(key)}\s*:\s*(?P<value>\"(?:\\.|[^\"])*\"|'(?:\\.|[^'])*'|[^,\n\r}}]+)"
    match = re.search(pattern, body)
    if not match:
        return default
    value = match.group("value").strip()
    if value.startswith(("'", '"')) and value.endswith(("'", '"')):
        value = value[1:-1]
    return value.strip()


def js_variable_value(html: str, variable_name: str, default: str = "") -> str:
    pattern = rf"(?:var|let|const)\s+{re.escape(variable_name)}\s*=\s*(?P<value>\"(?:\\.|[^\"])*\"|'(?:\\.|[^'])*'|[^;\n\r]+)"
    match = re.search(pattern, html)
    if not match:
        return default
    value = match.group("value").strip()
    if value.startswith(("'", '"')) and value.endswith(("'", '"')):
        value = value[1:-1]
    return value.strip()


def parse_int_text(value: str) -> int | None:
    digits = re.sub(r"\D", "", value)
    return int(digits) if digits else None


def selected_sort_method(soup: BeautifulSoup) -> str:
    selected = soup.select_one(".prod_list_opts .order_opt .order_list .selected")
    if selected and selected.get("data-sort-method"):
        return selected["data-sort-method"]
    selected_tab = soup.select_one(".tab_list > li.selected > a")
    if selected_tab and selected_tab.get("data-sort"):
        return selected_tab["data-sort"]
    return "BEST"


def total_count_from_html(html: str | ListPage) -> int | None:
    if isinstance(html, ListPage):
        return html.total_count
    soup = BeautifulSoup(html, "html.parser")
    total_count_input = soup.select_one("input#totalProductCount")
    if total_count_input:
        return parse_int_text(total_count_input.get("value", ""))
    return None


def parse_danawa_context(html: str) -> DanawaListContext:
    soup = BeautifulSoup(html, "html.parser")
    global_body = extract_js_object_body(html, "oGlobalSetting")
    expansion_body = extract_js_object_body(html, "oExpansionContent")
    total_count = total_count_from_html(html)

    return DanawaListContext(
        category_code=js_object_value(global_body, "nCategoryCode"),
        list_category_code=js_object_value(global_body, "nListCategoryCode"),
        physics_cate1=js_object_value(global_body, "sPhysicsCate1", "0"),
        physics_cate2=js_object_value(global_body, "sPhysicsCate2", "0"),
        physics_cate3=js_object_value(global_body, "sPhysicsCate3", "0"),
        physics_cate4=js_object_value(global_body, "sPhysicsCate4", "0"),
        group=js_object_value(global_body, "nListGroup", js_object_value(global_body, "nGroup", "0")),
        depth=js_object_value(global_body, "nListDepth", js_object_value(global_body, "nDepth", "0")),
        power_link_keyword=js_object_value(global_body, "sPowerLinkKeyword"),
        current_category_code=js_variable_value(html, "oCurrentCategoryCode"),
        category_mapping_code=js_object_value(global_body, "sCategoryMappingCode"),
        package_type=js_object_value(expansion_body, "nPriceCompareListPackageType", "1"),
        package_limit=js_object_value(expansion_body, "nPriceCompareListPackageLimit", "5"),
        price_unit=js_object_value(expansion_body, "nPriceUnit", "0"),
        price_unit_value=js_object_value(expansion_body, "nPriceUnitValue", "0"),
        price_unit_class=js_object_value(expansion_body, "sPriceUnitClass"),
        cm_recommend_sort=js_object_value(expansion_body, "sCmRecommendSort", "N"),
        cm_recommend_sort_default=js_object_value(expansion_body, "sCmRecommendSortDefault", "N"),
        bundle_image_preview=js_object_value(expansion_body, "sBundleImagePreview", "Y"),
        maker_display_yn=js_object_value(global_body, "bMakerDisplayYN", "Y"),
        discount_product_rate=js_object_value(expansion_body, "sDiscountProductRate", "0"),
        initial_price_display=js_object_value(expansion_body, "sInitialPriceDisplay", "N"),
        dpg_zone_category=js_object_value(global_body, "bDpgZoneCategory", "N"),
        assembly_gallery_category=js_object_value(global_body, "bAssemblyGalleryCategory", "N"),
        quick_delivery_category_yn=js_object_value(global_body, "sQuickDeliveryCategoryYN", "N"),
        quick_delivery_display=js_object_value(global_body, "sQuickDeliveryDisplay"),
        price_unit_sort=js_object_value(global_body, "sPriceUnitSort", "N"),
        price_unit_sort_order=js_object_value(global_body, "sPriceUnitSortOrder", "A"),
        simple_description_display_yn=js_object_value(global_body, "sSimpleDescriptionDisplayYN", "Y"),
        simple_description_open=js_variable_value(html, "simpleDescriptionOpen", "Y"),
        mall_min_price_display_yn=js_object_value(global_body, "sMallMinPriceDisplayYN"),
        product_list_api=js_variable_value(html, "sProductListApi", "search"),
        dnw_switch_yn=js_variable_value(html, "sDnwSwitchYN"),
        add_delivery=js_variable_value(html, "isAddDelivery", "N"),
        coupang_member_sort=js_variable_value(html, "coupangMemberSort"),
        coupang_member_sort_layer_type=js_variable_value(html, "coupangMemberSortLayerType"),
        sort_method=selected_sort_method(soup),
        total_count=total_count,
    )


NEXT_FLIGHT_CHUNK = re.compile(r'self\.__next_f\.push\(\[1,"((?:\\.|[^"\\])*)"\]\)')
CONTEXT_FETCH_ATTEMPTS = 5


def next_flight_text(html: str) -> str:
    return "".join(json.loads(f'"{chunk}"') for chunk in NEXT_FLIGHT_CHUNK.findall(html))


def json_object_after(text: str, key: str) -> dict | None:
    decoder = json.JSONDecoder()
    marker = f'"{key}":'
    start = 0
    while True:
        index = text.find(marker, start)
        if index < 0:
            return None
        try:
            value, _ = decoder.raw_decode(text, index + len(marker))
        except ValueError:
            value = None
        if isinstance(value, dict):
            return value
        start = index + len(marker)


def context_from_next_page(html: str) -> DanawaListContext:
    """Build the legacy Ajax context from Danawa's Next.js list page."""
    text = next_flight_text(html)
    origin = json_object_after(text, "originCategory")
    physics = json_object_after(text, "physicsCategory") or {}
    current = json_object_after(text, "currentCategory") or {}
    if not origin or not str(origin.get("code", "")).isdigit():
        raise CrawlerError("Could not find originCategory in Danawa Next.js list page")

    origin_code = str(origin["code"])
    category_code = origin_code[3:]
    hierarchy_match = re.search(r'"uiCategoryHierarchyCodes":\[([^\]]*)\]', text)
    hierarchy = re.findall(r"\d+", hierarchy_match.group(1)) if hierarchy_match else []
    list_category_code = hierarchy[-1] if hierarchy else category_code
    total_match = re.search(r'"totalCount":(\d+),"currentPage"', text)
    mapping_match = re.search(r'"categoryMappingCode":"(\d*)"', text)
    keyword_match = re.search(r'"powerLinkKeyword":"((?:\\.|[^"\\])*)"', text)

    def physics_value(key: str) -> str:
        return str(physics.get(key) or "0")

    return DanawaListContext(
        category_code=category_code,
        list_category_code=list_category_code,
        physics_cate1=physics_value("physicsCate1"),
        physics_cate2=physics_value("physicsCate2"),
        physics_cate3=physics_value("physicsCate3"),
        physics_cate4=physics_value("physicsCate4"),
        group=str(current.get("group") or origin.get("group") or origin_code[:2]),
        depth=str(current.get("depth") or origin.get("depth") or origin_code[2]),
        power_link_keyword=json.loads(f'"{keyword_match.group(1)}"') if keyword_match else "",
        current_category_code="",
        category_mapping_code=mapping_match.group(1) if mapping_match else "",
        package_type="1",
        package_limit="5",
        price_unit="0",
        price_unit_value="0",
        price_unit_class="",
        cm_recommend_sort="N",
        cm_recommend_sort_default="N",
        bundle_image_preview="Y",
        maker_display_yn="Y",
        discount_product_rate="0",
        initial_price_display="N",
        dpg_zone_category="N",
        assembly_gallery_category="N",
        quick_delivery_category_yn="N",
        quick_delivery_display="",
        price_unit_sort="N",
        price_unit_sort_order="A",
        simple_description_display_yn="Y",
        simple_description_open="Y",
        mall_min_price_display_yn="",
        product_list_api="search",
        dnw_switch_yn="",
        add_delivery="N",
        coupang_member_sort="",
        coupang_member_sort_layer_type="",
        sort_method="BEST",
        total_count=int(total_match.group(1)) if total_match else None,
    )


def parse_list_context(html: str) -> DanawaListContext:
    if "oGlobalSetting" in html:
        return parse_danawa_context(html)
    if "self.__next_f" in html:
        return context_from_next_page(html)
    raise CrawlerError("Danawa list page has neither legacy oGlobalSetting nor Next.js data")


def fetch_list_context(category: Category, list_count: int, timeout: int) -> DanawaListContext:
    # /list/index.php(옛 목록)는 2026-11 부터 404 — Next.js 목록 페이지만 남았다
    url = category_page_url(category, 1, list_count)
    last_error: Exception | None = None
    for attempt in range(CONTEXT_FETCH_ATTEMPTS):
        # Danawa pins the frontend variant to the TCP connection, so every attempt uses a fresh session.
        session = make_session()
        try:
            context = parse_list_context(fetch_with_requests(session, url, timeout))
            if category.search_attributes:
                context = replace(context, search_attributes=category.search_attributes)
            return replace(context, add_delivery="Y") if category.add_delivery else context
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            print(f"[{category.slug}] list context attempt {attempt + 1} failed ({url}): {exc}")
        finally:
            session.close()
        time.sleep(min(5.0, 1.0 + attempt))
    raise CrawlerError(f"Could not load Danawa list context for {category.name}: {last_error}")


LIST_ACTION = "fetchProductList"
UNDEFINED = "$undefined"  # 서버 액션 인자에서 '값 없음' (React 가 undefined 를 이렇게 보낸다)
SERVER_ACTION_REF = re.compile(r'createServerReference\)\("([0-9a-f]{40,})",[^)]*?"(\w+)"\)')
NEXT_CHUNK = re.compile(r'/_next/static/chunks/[^"\'\s]+?\.js')
_server_actions: dict[str, str] = {}
_server_actions_lock = threading.Lock()


def router_state_tree(segment: str) -> str:
    """next-router-state-tree 헤더 (목록은 'list', 상품 페이지는 'info')."""
    tree = ["", {"children": ["(catalog)", {"children": [segment, {"children": ["__PAGE__", {}, None, None, 0]},
                                                         None, None, 0]}, None, None, 0]}, None, None, 16]
    return quote(json.dumps(tree, separators=(",", ":")))


def server_action_ids(js: str) -> dict[str, str]:
    """{액션 이름: id} — 페이지 JS 의 createServerReference("<id>", ..., "<이름>")."""
    return {name: action_id for action_id, name in SERVER_ACTION_REF.findall(js)}


def forget_server_actions() -> None:
    with _server_actions_lock:
        _server_actions.clear()


def find_server_action(session, page_url: str, name: str, timeout: int) -> str:
    """서버 액션 id. 다나와가 새로 배포할 때마다 바뀌므로 페이지의 JS 조각에서 이름으로 찾는다(실행 중엔 기억).
    찾는 동안 잠가 둔다 — 스레드 여러 개가 한꺼번에 페이지·JS 수십 개를 받으러 가지 않게."""
    with _server_actions_lock:
        if name in _server_actions:
            return _server_actions[name]
        html = fetch_with_requests(session, page_url, timeout)
        found: dict[str, str] = {}
        for chunk in dict.fromkeys(NEXT_CHUNK.findall(html)):
            try:
                found.update(server_action_ids(fetch_with_requests(session, urljoin(BASE_URL, chunk), timeout)))
            except Exception as exc:  # noqa: BLE001
                print(f"server action lookup: {chunk} failed ({exc})")
            if name in found:
                break
        _server_actions.update(found)
    if name not in found:
        raise CrawlerError(f"Could not find Danawa server action {name} on {page_url}")
    return found[name]


def parse_rsc_result(text: str):
    """서버 액션 응답(RSC 줄 형식 '0:{"a":"$@1",...}' / '1:{...}')에서 돌려준 값."""
    rows: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.partition(":")
        if sep and key.isalnum():
            rows[key] = value
    try:
        answer = json.loads(rows["0"])["a"]
        if isinstance(answer, str) and answer.startswith("$@"):
            return json.loads(rows[answer[2:]])
        return answer
    except (KeyError, ValueError, TypeError) as exc:
        raise CrawlerError(f"Unexpected Danawa server action answer: {text[:200]!r}") from exc


def call_server_action(session, page_url: str, segment: str, name: str, args: list, timeout: int):
    """다나와 Next.js 서버 액션 호출 (브라우저와 같은 형식). 배포가 바뀌어 id 가 안 맞으면 한 번 다시 찾는다."""
    body = json.dumps(args, ensure_ascii=False).encode("utf-8")
    for attempt in range(2):
        action = find_server_action(session, page_url, name, timeout)
        response = session.post(
            page_url,
            data=body,
            headers={
                "Accept": "text/x-component",
                "Content-Type": "text/plain;charset=UTF-8",
                "next-action": action,
                "next-router-state-tree": router_state_tree(segment),
                "Origin": BASE_URL,
                "Referer": page_url,
            },
            timeout=timeout,
        )
        if attempt == 0 and (response.status_code == 404 or not response.text.startswith("0:")):
            print(f"server action {name}: answer {response.status_code}, looking up the action again")
            forget_server_actions()
            continue
        response.raise_for_status()
        return parse_rsc_result(response.text)
    raise CrawlerError(f"Danawa server action {name} did not answer")


def search_attribute_value(values: Iterable[str]) -> str:
    """옛 목록 필터 '속성|값|값|OR'(설정 파일 형식) -> 새 목록 '속성|값|OR', 여러 개면 쉼표로 잇는다."""
    parts = []
    for value in values:
        fields = value.split("|")
        if len(fields) == 4 and fields[1] == fields[2]:
            fields = [fields[0], fields[1], fields[3]]
        parts.append("|".join(fields))
    return ",".join(parts)


def action_payload(
    context: DanawaListContext,
    page: int,
    list_count: int,
    sort_method: str | None = None,
    price_min: int | None = None,
    price_max: int | None = None,
    search_maker: str | None = None,
) -> dict[str, str | int]:
    """fetchProductList 인자 — 브라우저가 보내는 것과 같은 모양 (tests/test_server_action_list.py)."""

    def cate(value: str) -> str:
        return "" if value in ("", "0") else value

    def optional(value):
        return UNDEFINED if value is None or value == "" else value

    return {
        "categoryCode": context.category_code,
        "page": page,
        "listCount": list_count,
        "sortMethod": sort_method or context.sort_method or "BEST",
        "viewMethod": "LIST",
        "searchMaker": optional(search_maker),
        "searchBrand": UNDEFINED,
        "searchAttributeValue": optional(search_attribute_value(context.search_attributes)),
        "priceRangeMinPrice": optional(price_min),
        "priceRangeMaxPrice": optional(price_max),
        "innerSearchKeyword": UNDEFINED,
        "innerDetailSearchKeyword": UNDEFINED,
        "registerDateRange": UNDEFINED,
        "sDiscountProductRate": UNDEFINED,
        "zeroPriceYN": "Y",
        "addDelivery": context.add_delivery or "N",
        "physicsCate1": cate(context.physics_cate1),
        "physicsCate2": cate(context.physics_cate2),
        "physicsCate3": cate(context.physics_cate3),
        "physicsCate4": cate(context.physics_cate4),
        "group": int(context.group),
        "depth": int(context.depth),
        "bSearchOptionMultiCategoryYN": "N",
        "finderAttributeValue": UNDEFINED,
        "bGamingNotebookFinderCategory": UNDEFINED,
        "sCompanyCategoryYN": "N",
    }


def list_page_from_result(result, add_delivery: bool) -> ListPage:
    data = result.get("data") if isinstance(result, dict) else None
    if not isinstance(data, dict) or not result.get("success"):
        raise CrawlerError(f"Danawa product list failed: {str(result)[:200]}")
    pagination = data.get("pagination") or {}
    total = data.get("totalCount", pagination.get("totalCount"))
    return ListPage(
        products=tuple(data.get("products") or ()),
        total_count=int(total) if total is not None else None,
        has_next=bool(pagination.get("hasNextPage")),
        add_delivery=add_delivery,
    )


def list_page_url(referer: str) -> str:
    """서버 액션을 보내는 주소 = 브라우저 주소창의 목록 주소(/list/?cate=..)."""
    cate = parse_qs(urlparse(referer).query).get("cate", [""])[0]
    return f"{BASE_URL}/list/?cate={cate}"


def fetch_ajax_product_list(
    session: requests.Session,
    context: DanawaListContext,
    page: int,
    list_count: int,
    referer: str,
    timeout: int,
    price_min: int | None = None,
    price_max: int | None = None,
    sort_method: str | None = None,
    search_maker: str | None = None,
) -> ListPage:
    """목록 한 페이지. (이름은 옛 getProductList.ajax.php 시절 그대로 — 그 주소는 2026-11 부터 404 라
    지금은 Next.js 서버 액션 fetchProductList 를 부른다.)"""
    payload = action_payload(context, page, list_count, sort_method, price_min, price_max, search_maker)
    result = call_server_action(session, list_page_url(referer), "list", LIST_ACTION, [payload], timeout)
    return list_page_from_result(result, context.add_delivery == "Y")


def product_code_from_node(node) -> str | None:
    node_id = node.get("id", "")
    if node_id.startswith("productItem"):
        code = re.sub(r"\D", "", node_id[len("productItem") :])
        if code:
            return code

    for attr in ("data-pcode", "data-product-code", "data-prod-code"):
        value = node.get(attr)
        if value and str(value).isdigit():
            return str(value)

    for link in node.select("a[href*='pcode=']"):
        href = link.get("href", "")
        values = parse_qs(urlparse(href).query).get("pcode")
        if values and values[0].isdigit():
            return values[0]
    return None


def product_url_from_node(node, product_code: str) -> str:
    for link in node.select("a[href*='pcode=']"):
        href = link.get("href")
        if href:
            return urljoin(BASE_URL, href)
    return f"{BASE_URL}/info/?pcode={product_code}"


def product_name_from_node(node) -> str | None:
    selectors = [
        ".prod_name a",
        "p.prod_name a",
        ".prod_info a[href*='pcode=']",
        "a[href*='pcode=']",
    ]
    ignored = {"이미지보기", "가격정보 더보기", "최저가 구매하기", "자세히보기"}
    for selector in selectors:
        for element in node.select(selector):
            text = normalize_space(element.get_text(" ", strip=True))
            if text and text not in ignored and "가격정보" not in text:
                return text

    image = node.select_one("img[alt]")
    if image:
        text = normalize_space(image.get("alt", ""))
        if text:
            return text
    return None


def exact_name_with_option(base_name: str, option_name: str) -> str:
    option_name = normalize_space(option_name)
    if not option_name:
        return base_name
    if f"({option_name})" in base_name or base_name.endswith(option_name):
        return base_name
    return f"{base_name} ({option_name})"


def product_code_from_detail_node(node) -> str | None:
    node_id = node.get("id", "")
    if node_id.startswith("productInfoDetail_"):
        code = re.sub(r"\D", "", node_id[len("productInfoDetail_") :])
        if code:
            return code
    return product_code_from_node(node)


def product_option_from_detail_node(node) -> str:
    for selector in [".memory_sect .text", ".memory_sect"]:
        for element in node.select(selector):
            text = normalize_space(element.get_text(" ", strip=True))
            if text:
                return text
    return ""


def variant_products_from_node(
    node,
    category: Category,
    base_name: str,
    collected_at: str,
) -> list[Product]:
    products: list[Product] = []
    for detail_node in node.select(".prod_pricelist li[id^='productInfoDetail_']"):
        product_code = product_code_from_detail_node(detail_node)
        if not product_code:
            continue
        price, price_text = extract_price(detail_node)
        products.append(
            Product(
                category=category.slug,
                product_code=product_code,
                product_name=exact_name_with_option(base_name, product_option_from_detail_node(detail_node)),
                price=price,
                price_text=price_text,
                product_url=product_url_from_node(detail_node, product_code),
                collected_at=collected_at,
            )
        )
    return products


def parse_price_value(text: str) -> int | None:
    cleaned = re.sub(r"[^\d,]", "", text)
    if not cleaned:
        return None
    value = int(cleaned.replace(",", ""))
    return value if value > 100 else None


def price_candidates_from_node(node) -> list[tuple[int, str]]:
    selectors = [
        ".price_sect strong",
        "p.price_sect strong",
        ".prod_pricelist .price_sect strong",
        ".prod_pricelist strong",
        ".lowest_price strong",
        ".price_info strong",
        ".prod_price strong",
    ]
    candidates: list[tuple[int, str]] = []
    seen: set[tuple[int, str]] = set()

    for selector in selectors:
        for element in node.select(selector):
            text = normalize_space(element.get_text(" ", strip=True))
            value = parse_price_value(text)
            if value is None:
                continue
            price_text = f"{value:,}원"
            key = (value, price_text)
            if key not in seen:
                candidates.append(key)
                seen.add(key)

    if candidates:
        return candidates

    product_text = normalize_space(node.get_text(" ", strip=True))
    for match in re.finditer(r"(\d{1,3}(?:,\d{3})+|\d{4,})\s*원", product_text):
        value = parse_price_value(match.group(1))
        if value is None:
            continue
        price_text = f"{value:,}원"
        key = (value, price_text)
        if key not in seen:
            candidates.append(key)
            seen.add(key)
    return candidates


def extract_price(node) -> tuple[int | None, str]:
    candidates = price_candidates_from_node(node)
    if not candidates:
        product_text = normalize_space(node.get_text(" ", strip=True))
        if any(token in product_text for token in ("가격비교예정", "일시품절", "판매중지")):
            return None, "가격없음"
        return None, ""
    return min(candidates, key=lambda item: item[0])


def price_from_list_api(price: dict | None, add_delivery: bool) -> tuple[int | None, str]:
    value = (price or {}).get("total" if add_delivery else "min")
    if not isinstance(value, int) or value <= 100:
        return None, "가격없음"
    return value, f"{value:,}원"


def option_name(value) -> str:
    return html_unescape(str(value or ""))


def products_from_list_page(page: ListPage, category: Category, collected_at: str) -> list[Product]:
    """새 목록 상품 -> Product. 용량·색상별 묶음(bundleProductList)은 옛 목록처럼 옵션마다 한 줄,
    이름은 '기본 이름 (옵션)' (예: ESSENCORE KLEVV DDR5-5600 CL46 파인인포 (32GB))."""
    products: dict[str, Product] = {}

    def add(code, name: str, price: dict | None, link: dict | None,
            image: str = "", spec: str = "", from_parent: bool = False) -> None:
        code = str(code or "")
        if not code.isdigit() or not name:
            return
        value, price_text = price_from_list_api(price, page.add_delivery)
        url = (link or {}).get("product") or f"{BASE_URL}/info/?pcode={code}"
        product = Product(category=category.slug, product_code=code, product_name=name, price=value,
                          price_text=price_text, product_url=url, collected_at=collected_at,
                          image_url=image, spec=spec, image_from_parent=from_parent and bool(image))
        existing = products.get(code)
        if existing is None or (value is not None and (existing.price is None or value < existing.price)):
            products[code] = product

    for item in page.products:
        # 이름은 HTML 기호로 온다(&amp; 등). 옛 목록은 화면 글자를 읽어서 '&' 였다
        base_name = normalize_space(html_unescape(str((item.get("name") or {}).get("full") or "")))
        image = list_image_url(item.get("image"))
        spec = list_spec_text(item.get("description"))
        bundles = item.get("bundleProductList") or []
        if not bundles:
            # 옵션이 하나뿐인 상품도 옛 목록처럼 옵션을 이름에 붙인다 (예: TeamGroup DDR4-2666 Elite (8GB))
            add(item.get("productCode"), exact_name_with_option(base_name, option_name(item.get("productBundleName"))),
                item.get("price"), item.get("link"), image, spec)
            continue
        for bundle in bundles:
            # 옵션은 사진이 비어 온다 → 목록에 보이는 옵션(대표 상품)만 그 사진이 자기 사진이다
            own = list_image_url(bundle.get("image"))
            is_listed = str(bundle.get("productCode")) == str(item.get("productCode"))
            add(bundle.get("productCode"), exact_name_with_option(base_name, option_name(bundle.get("bundleName"))),
                bundle.get("price"), bundle.get("link"), own or image, spec, not own and not is_listed)
        if str(item.get("productCode")) not in {str(bundle.get("productCode")) for bundle in bundles}:
            add(item.get("productCode"), exact_name_with_option(base_name, option_name(item.get("productBundleName"))),
                item.get("price"), item.get("link"), image, spec)
    return list(products.values())


def list_image_url(image) -> str:
    """목록 응답의 image.url 에서 크기 조절 쿼리(?shrink=130:130&_v=…)를 뗀 원본 주소."""
    url = str((image or {}).get("url") or "") if isinstance(image, dict) else ""
    return url.split("?", 1)[0].strip()


def list_spec_text(description) -> str:
    """목록 응답의 description.pc.raw (스펙 요약 한 줄). 글자로 오면 그대로."""
    if isinstance(description, dict):
        pc = description.get("pc")
        raw = pc.get("raw") if isinstance(pc, dict) else ""
        return normalize_space(html_unescape(str(raw or "")))
    return normalize_space(html_unescape(str(description or "")))


def parse_products(html: str | ListPage, category: Category, collected_at: str) -> list[Product]:
    if isinstance(html, ListPage):
        return products_from_list_page(html, category, collected_at)
    soup = BeautifulSoup(html, "html.parser")
    nodes = soup.select("li[id^='productItem']")
    products: dict[str, Product] = {}

    for node in nodes:
        classes = set(node.get("class", []))
        node_id = node.get("id", "")
        if "prod_ad_item" in classes or node_id.startswith("ad"):
            continue

        product_code = product_code_from_node(node)
        product_name = product_name_from_node(node)
        if not product_code or not product_name:
            continue

        item_products = variant_products_from_node(node, category, product_name, collected_at)
        if not item_products:
            price, price_text = extract_price(node)
            item_products = [
                Product(
                    category=category.slug,
                    product_code=product_code,
                    product_name=product_name,
                    price=price,
                    price_text=price_text,
                    product_url=product_url_from_node(node, product_code),
                    collected_at=collected_at,
                )
            ]

        for product in item_products:
            existing = products.get(product.product_code)
            if existing is None:
                products[product.product_code] = product
            elif product.price is not None and (existing.price is None or product.price < existing.price):
                products[product.product_code] = product

    return list(products.values())


def move_page_numbers(html: str) -> list[int]:
    numbers = {int(value) for value in re.findall(r"movePage\((\d+)\)", html)}
    return sorted(numbers)


def has_next_page(html: str | ListPage, current_page: int) -> bool:
    if isinstance(html, ListPage):
        return html.has_next
    return any(page > current_page for page in move_page_numbers(html))


def make_session() -> browser_session.Session:
    # 다나와(Akamai)가 requests 의 TLS 지문을 403 으로 막아서 크롬을 흉내 내는 curl_cffi 세션 (session.py)
    return browser_session.make_session(
        retries=REQUEST_RETRIES,
        backoff=REQUEST_BACKOFF,
        headers={
            "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
            "Referer": "https://www.danawa.com/",
        },
    )


def first_price_for_sort(
    session: requests.Session,
    context: DanawaListContext,
    category: Category,
    referer_url: str,
    sort_method: str,
    timeout: int,
) -> int | None:
    html = fetch_ajax_product_list(
        session=session,
        context=context,
        page=1,
        list_count=30,
        referer=referer_url,
        timeout=timeout,
        sort_method=sort_method,
    )
    products = parse_products(html, category, now_kst_iso())
    for product in products:
        if product.price is not None:
            return product.price
    return None


def listed_prices(html: str | ListPage, products: list[Product]) -> dict[str, int | None]:
    """목록 한 페이지에 실린 상품(대표 상품) 코드 -> 가격."""
    if isinstance(html, ListPage):
        return {
            str(item.get("productCode")): price_from_list_api(item.get("price"), html.add_delivery)[0]
            for item in html.products
            if str(item.get("productCode") or "").isdigit()
        }
    return {product.product_code: product.price for product in products}


def merge_products(target: dict[str, Product], products: Iterable[Product]) -> int:
    before = len(target)
    for product in products:
        existing = target.get(product.product_code)
        if existing is None:
            target[product.product_code] = product
        elif product.price is not None and (existing.price is None or product.price < existing.price):
            target[product.product_code] = product
    return len(target) - before


def crawl_price_segment(
    category: Category,
    session: requests.Session,
    context: DanawaListContext,
    price_range: PriceRange,
    collected_at: str,
    referer_url: str,
    list_count: int,
    max_pages: int,
    delay: float,
    timeout: int,
) -> SegmentResult:
    segment_products: dict[str, Product] = {}
    segment_listed: dict[str, int | None] = {}
    page = category.start_page
    total_count: int | None = None
    stopped_on_duplicate = False

    while page <= max_pages:
        html = fetch_ajax_product_list(
            session=session,
            context=context,
            page=page,
            list_count=list_count,
            referer=referer_url,
            timeout=timeout,
            price_min=price_range.min_price,
            price_max=price_range.max_price,
            sort_method="MinPrice",
        )
        if total_count is None:
            total_count = total_count_from_html(html)

        products = parse_products(html, category, collected_at)
        new_count = merge_products(segment_products, products)
        segment_listed.update(listed_prices(html, products))
        print(
            f"[{category.slug}] price {price_range.label()} page {page}: "
            f"{len(products)} products, {new_count} new, {len(segment_products)} segment total"
        )

        if not products:
            break
        if page > 1 and new_count == 0:
            stopped_on_duplicate = True
            break
        if not has_next_page(html, page):
            break

        page += 1
        if delay > 0:
            time.sleep(delay)

    return SegmentResult(
        products=sorted(segment_products.values(), key=lambda product: product.product_name),
        total_count=total_count,
        pages=page,
        stopped_on_duplicate=stopped_on_duplicate,
        listed=segment_listed,
    )


def crawl_sorted_supplement(
    category: Category,
    session: requests.Session,
    context: DanawaListContext,
    collected_at: str,
    referer_url: str,
    list_count: int,
    max_pages: int,
    delay: float,
    timeout: int,
    sort_method: str,
) -> list[Product]:
    products_by_code: dict[str, Product] = {}

    for page in range(1, max_pages + 1):
        html = fetch_ajax_product_list(
            session=session,
            context=context,
            page=page,
            list_count=list_count,
            referer=referer_url,
            timeout=timeout,
            sort_method=sort_method,
        )
        products = parse_products(html, category, collected_at)
        new_count = merge_products(products_by_code, products)
        print(
            f"[{category.slug}] supplement {sort_method} page {page}: "
            f"{len(products)} products, {new_count} new, {len(products_by_code)} supplement total"
        )

        if not products:
            break
        if page > 1 and new_count == 0:
            break
        if not has_next_page(html, page):
            break
        if delay > 0:
            time.sleep(delay)

    return sorted(products_by_code.values(), key=lambda product: product.product_name)


def count_price_range(
    session: requests.Session,
    context: DanawaListContext,
    price_range: PriceRange,
    referer_url: str,
    timeout: int,
) -> int | None:
    html = fetch_ajax_product_list(
        session=session,
        context=context,
        page=1,
        list_count=30,
        referer=referer_url,
        timeout=timeout,
        price_min=price_range.min_price,
        price_max=price_range.max_price,
        sort_method="MinPrice",
    )
    return total_count_from_html(html)


def split_price_range(price_range: PriceRange, listed_prices: Iterable[int | None]) -> tuple[PriceRange, PriceRange] | None:
    prices = [price for price in listed_prices if price is not None]
    if not prices or price_range.min_price >= price_range.max_price:
        return None

    split_at = max(prices)
    if split_at >= price_range.max_price:
        split_at = (price_range.min_price + price_range.max_price) // 2
    if split_at < price_range.min_price or split_at >= price_range.max_price:
        return None

    return (
        PriceRange(price_range.min_price, split_at),
        PriceRange(split_at + 1, price_range.max_price),
    )


def crawl_category_by_price(
    category: Category,
    session: requests.Session,
    collected_at: str,
    list_count: int,
    max_pages: int,
    delay: float,
    timeout: int,
) -> list[Product]:
    referer_url = category_page_url(category, 1, list_count)
    context = fetch_list_context(category, list_count, timeout)
    if context.total_count and not category.search_attributes:  # 필터를 건 목록이면 페이지 숫자는 필터 전 전체 개수
        print(f"[{category.slug}] Danawa reports {context.total_count:,} products before price splitting")

    min_price = first_price_for_sort(session, context, category, referer_url, "MinPrice", timeout)
    max_price = first_price_for_sort(session, context, category, referer_url, "MaxPrice", timeout)
    if min_price is None or max_price is None:
        raise CrawlerError(f"Could not determine price bounds for {category.name}")
    if min_price > max_price:
        min_price, max_price = max_price, min_price

    print(f"[{category.slug}] price bounds: {min_price:,} - {max_price:,}")
    pending: list[PriceRange] = [PriceRange(min_price, max_price)]
    completed: set[PriceRange] = set()
    category_products: dict[str, Product] = {}

    while pending:
        price_range = pending.pop(0)
        if price_range in completed:
            continue
        completed.add(price_range)

        result = crawl_price_segment(
            category=category,
            session=session,
            context=context,
            price_range=price_range,
            collected_at=collected_at,
            referer_url=referer_url,
            list_count=list_count,
            max_pages=max_pages,
            delay=delay,
            timeout=timeout,
        )
        merge_products(category_products, result.products)

        expected = result.total_count
        collected = len(result.listed)
        if expected is not None and collected < expected:
            split = split_price_range(price_range, result.listed.values())
            if split is None:
                print(
                    f"[{category.slug}] warning: price {price_range.label()} returned "
                    f"{collected:,}/{expected:,} products but cannot be split further"
                )
                continue
            left, right = split
            print(
                f"[{category.slug}] splitting price {price_range.label()} "
                f"because collected {collected:,}/{expected:,}: "
                f"{left.label()} and {right.label()}"
            )
            left_expected = count_price_range(session, context, left, referer_url, timeout)
            left_collected = sum(
                1 for price in result.listed.values() if price is not None and left.min_price <= price <= left.max_price
            )
            if left_expected is None or left_collected < left_expected:
                pending.insert(0, left)
            else:
                print(
                    f"[{category.slug}] price {left.label()} already covered "
                    f"({left_collected:,}/{left_expected:,})"
                )
            pending.insert(0, right)

    for sort_method in SUPPLEMENTAL_SORT_METHODS:
        before = len(category_products)
        supplemental_products = crawl_sorted_supplement(
            category=category,
            session=session,
            context=context,
            collected_at=collected_at,
            referer_url=referer_url,
            list_count=list_count,
            max_pages=max_pages,
            delay=delay,
            timeout=timeout,
            sort_method=sort_method,
        )
        added = merge_products(category_products, supplemental_products)
        print(
            f"[{category.slug}] supplement {sort_method} added "
            f"{added:,} products ({before:,} -> {len(category_products):,})"
        )

    print(f"[{category.slug}] collected {len(category_products):,} unique products after supplements")
    return sorted(category_products.values(), key=lambda product: product.product_name)


def crawl_category(
    category: Category,
    session: requests.Session,
    collected_at: str,
    fetcher: str,
    list_count: int,
    max_pages: int,
    delay: float,
    timeout: int,
    selenium_fetcher: SeleniumFetcher | None,
) -> list[Product]:
    if category.pages is None:
        if fetcher not in {"auto", "requests"}:
            raise CrawlerError("Full category crawling uses Danawa Ajax and requires --fetcher auto or requests")
        return crawl_category_by_price(
            category=category,
            session=session,
            collected_at=collected_at,
            list_count=list_count,
            max_pages=max_pages,
            delay=delay,
            timeout=timeout,
        )

    category_products: dict[str, Product] = {}
    page = category.start_page
    context: DanawaListContext | None = None
    expected_pages: int | None = None
    referer_url = category_page_url(category, 1, list_count)

    while True:
        if category.pages is not None and page > category.pages:
            break
        if category.pages is None and page > max_pages:
            raise CrawlerError(
                f"{category.name} reached --max-pages={max_pages}. "
                "Increase the limit if Danawa has more pages."
            )

        source_url = category_page_url(category, page, list_count)
        print(f"[{category.slug}] page {page}: {source_url}")

        products: list[Product] = []
        html = ""
        request_error: Exception | None = None

        if fetcher in {"auto", "requests"}:
            try:
                if page == 1 or context is None:
                    context = fetch_list_context(category, list_count, timeout)
                    if context.total_count:
                        expected_pages = max(1, math.ceil(context.total_count / list_count))
                        print(
                            f"[{category.slug}] Danawa reports "
                            f"{context.total_count:,} products across about {expected_pages} pages"
                        )
                    html = fetch_ajax_product_list(
                        session=session,
                        context=context,
                        page=page,
                        list_count=list_count,
                        referer=referer_url,
                        timeout=timeout,
                    )
                else:
                    html = fetch_ajax_product_list(
                        session=session,
                        context=context,
                        page=page,
                        list_count=list_count,
                        referer=referer_url,
                        timeout=timeout,
                    )
                products = parse_products(html, category, collected_at)
            except Exception as exc:  # noqa: BLE001
                request_error = exc
                if fetcher == "requests":
                    raise

        if fetcher == "selenium" or (fetcher == "auto" and not products):
            if selenium_fetcher is None:
                raise CrawlerError("Selenium fetcher is not available")
            if request_error is not None:
                print(f"[{category.slug}] requests failed, falling back to Selenium: {request_error}")
            elif fetcher == "auto":
                print(f"[{category.slug}] no products parsed from requests, falling back to Selenium")
            html = selenium_fetcher.get(source_url)
            products = parse_products(html, category, collected_at)

        previous_count = len(category_products)
        for product in products:
            existing = category_products.get(product.product_code)
            if existing is None:
                category_products[product.product_code] = product
            elif product.price is not None and (existing.price is None or product.price < existing.price):
                category_products[product.product_code] = product

        new_count = len(category_products) - previous_count
        print(
            f"[{category.slug}] page {page}: "
            f"{len(products)} products, {new_count} new, {len(category_products)} total"
        )

        if not products:
            print(f"[{category.slug}] stopping: no products on page {page}")
            break

        if category.pages is not None:
            if page >= category.pages:
                break
        elif not has_next_page(html, page):
            print(f"[{category.slug}] stopping: no next page after page {page}")
            break

        if page > 1 and new_count == 0:
            raise CrawlerError(
                f"{category.name} page {page} returned no new product codes while Danawa still advertised a next page. "
                "Stopping to avoid silently looping over duplicated pages."
            )

        page += 1
        if delay > 0:
            time.sleep(delay)

    return sorted(category_products.values(), key=lambda product: product.product_name)


def ensure_output_dirs(output_dir: Path) -> tuple[Path, Path]:
    latest_dir = output_dir / "latest"
    history_dir = output_dir / "history"
    latest_dir.mkdir(parents=True, exist_ok=True)
    history_dir.mkdir(parents=True, exist_ok=True)
    return latest_dir, history_dir


def write_csv(path: Path, fields: list[str], rows: Iterable[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def price_value(product: Product) -> str:
    return "" if product.price is None else str(product.price)


def read_existing_price_csv(path: Path) -> tuple[list[str], dict[str, dict[str, str]]]:
    if not path.exists():
        return [], {}

    with path.open("r", encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None:
            return [], {}

        date_fields = [field for field in reader.fieldnames if PRICE_DATE_FIELD.match(field)]
        rows_by_code = {
            row.get("product_code", ""): {field: row.get(field, "") for field in date_fields}
            for row in reader
            if row.get("product_code")
        }
        return date_fields, rows_by_code


def recent_date_fields(collected_date: str, history_days: int) -> list[str]:
    end_date = date.fromisoformat(collected_date)
    return [(end_date - timedelta(days=offset)).isoformat() for offset in range(history_days)]


def write_price_csv(path: Path, products: list[Product], collected_date: str, history_days: int) -> None:
    _, existing_rows = read_existing_price_csv(path)
    date_fields = recent_date_fields(collected_date, history_days)

    rows: list[dict[str, str]] = []
    for product in products:
        previous_prices = existing_rows.get(product.product_code, {})
        row = {
            "product_code": product.product_code,
            "product_name": product.product_name,
        }
        for date_field in date_fields:
            row[date_field] = previous_prices.get(date_field, "")
        row[collected_date] = price_value(product)
        rows.append(row)

    write_csv(path, [*PRICE_BASE_FIELDS, *date_fields], rows)


def write_latest(
    output_dir: Path,
    products_by_category: dict[str, list[Product]],
    collected_date: str,
    history_days: int = DEFAULT_PRICE_HISTORY_DAYS,
    write_combined: bool = True,
) -> None:
    latest_dir, _ = ensure_output_dirs(output_dir)
    all_products: list[Product] = []
    for slug, products in products_by_category.items():
        all_products.extend(products)
        write_price_csv(latest_dir / f"{slug}.csv", products, collected_date, history_days)

    if not write_combined:
        return

    all_products.sort(key=lambda product: (product.category, product.product_name))
    write_price_csv(latest_dir / "danawa_products.csv", all_products, collected_date, history_days)


def write_history(
    output_dir: Path,
    products_by_category: dict[str, list[Product]],
    collected_date: str,
    history_file_days: int = DEFAULT_HISTORY_FILE_DAYS,
) -> None:
    _, history_dir = ensure_output_dirs(output_dir)
    for slug, products in products_by_category.items():
        write_price_csv(history_dir / f"{slug}_price_history.csv", products, collected_date, history_file_days)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Collect Danawa product codes, names, and prices.")
    parser.add_argument("--config", default="config/categories.csv", help="Category CSV path.")
    parser.add_argument("--output", default="data", help="Output directory.")
    parser.add_argument(
        "--category",
        action="append",
        dest="categories",
        help="Category slug to crawl. Can be passed multiple times.",
    )
    parser.add_argument(
        "--pages",
        type=int,
        help="Limit page count for all selected categories. By default, categories crawl until the last page.",
    )
    parser.add_argument("--page-start", type=int, default=1, help="First page to crawl when using page ranges.")
    parser.add_argument("--page-end", type=int, help="Last page to crawl when using page ranges.")
    parser.add_argument(
        "--max-pages",
        type=int,
        default=500,
        help="Safety limit used only when crawling until the last page.",
    )
    parser.add_argument("--list-count", type=int, default=90, help="Danawa list count per page.")
    parser.add_argument(
        "--fetcher",
        choices=["auto", "requests", "selenium"],
        default="auto",
        help="Fetch method. auto tries requests first and uses Selenium as a fallback.",
    )
    parser.add_argument("--delay", type=float, default=0.05, help="Delay between category pages.")
    parser.add_argument("--timeout", type=int, default=20, help="HTTP and browser wait timeout in seconds.")
    parser.add_argument(
        "--fail-on-empty",
        action="store_true",
        help="Exit without writing CSV files if any selected category returns zero products.",
    )
    parser.add_argument(
        "--history-days",
        type=int,
        default=DEFAULT_PRICE_HISTORY_DAYS,
        help="Number of daily price columns to keep in each CSV.",
    )
    parser.add_argument(
        "--history-file-days",
        type=int,
        default=DEFAULT_HISTORY_FILE_DAYS,
        help="Number of daily price columns to keep in data/history CSV files.",
    )
    parser.add_argument(
        "--skip-combined",
        action="store_true",
        help="Skip data/latest/danawa_products.csv update.",
    )
    parser.add_argument(
        "--add-delivery",
        action="store_true",
        help="Collect list prices including the shipping fee (Danawa '배송비포함') into <slug>_ship.csv files.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    config_path = Path(args.config)
    output_dir = Path(args.output)
    categories = load_categories(config_path)

    if args.categories:
        selected = set(args.categories)
        categories = [category for category in categories if category.slug in selected]
        missing = selected - {category.slug for category in categories}
        if missing:
            raise CrawlerError(f"Unknown categories: {', '.join(sorted(missing))}")

    if args.page_start < 1:
        raise CrawlerError("--page-start must be at least 1")
    page_end = args.page_end if args.page_end is not None else args.pages
    if page_end is not None and page_end < args.page_start:
        raise CrawlerError("--page-end/--pages must be greater than or equal to --page-start")
    if args.page_start != 1 and page_end is None:
        raise CrawlerError("--page-start requires --pages or --page-end")

    if page_end is not None:
        categories = [
            replace(category, pages=max(1, page_end), start_page=args.page_start)  # 필터(search_attributes)는 그대로
            for category in categories
        ]
    if args.add_delivery:
        # 배송비 포함 가격은 기존 가격 CSV를 바꾸지 않고 <slug>_ship.csv 에 따로 쓴다
        categories = [replace(category, slug=f"{category.slug}_ship", add_delivery=True) for category in categories]
    if args.max_pages < 1:
        raise CrawlerError("--max-pages must be at least 1")
    if args.history_days < 1:
        raise CrawlerError("--history-days must be at least 1")
    if args.history_file_days < 1:
        raise CrawlerError("--history-file-days must be at least 1")

    collected_at = now_kst_iso()
    collected_date = collected_at[:10]
    session = make_session()
    selenium_fetcher = SeleniumFetcher(timeout=args.timeout) if args.fetcher in {"auto", "selenium"} else None
    products_by_category: dict[str, list[Product]] = {}

    try:
        for index, category in enumerate(categories):
            products_by_category[category.slug] = crawl_category(
                category=category,
                session=session,
                collected_at=collected_at,
                fetcher=args.fetcher,
                list_count=args.list_count,
                max_pages=args.max_pages,
                delay=args.delay,
                timeout=args.timeout,
                selenium_fetcher=selenium_fetcher,
            )
            if args.delay > 0 and index < len(categories) - 1:
                time.sleep(args.delay)
    finally:
        if selenium_fetcher is not None:
            selenium_fetcher.close()

    empty_categories = [category.name for category in categories if not products_by_category.get(category.slug)]
    if args.fail_on_empty and empty_categories:
        print(f"No products collected for: {', '.join(empty_categories)}", file=sys.stderr)
        return 2

    write_combined = not args.skip_combined and not args.add_delivery
    write_latest(output_dir, products_by_category, collected_date, args.history_days, write_combined)
    write_history(output_dir, products_by_category, collected_date, args.history_file_days)
    if not args.add_delivery:
        # 부품 카탈로그(사진 주소·스펙 요약). 배송비 포함 목록(_ship)은 같은 상품이라 건너뛴다.
        # 가격 수집이 본업이라 여기서 무엇이 터져도 가격 파일은 그대로 저장되게 둔다.
        try:
            from danawa_crawler.catalog import write_catalog

            write_catalog(output_dir, products_by_category, collected_date)
        except Exception as error:  # noqa: BLE001
            print(f"catalog write failed: {error}", file=sys.stderr)

    total = sum(len(products) for products in products_by_category.values())
    print(f"Saved {total} products to {output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
