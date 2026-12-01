"""다나와 새 목록(Next.js 서버 액션 fetchProductList)으로 상품을 읽는 부분 (2026-12).

2026-11-24 무렵 /list/index.php 와 list/ajax/getProductList.ajax.php 가 없어지고(404) 목록은 Next.js 서버 액션만
남았다. 아래 요청 본문은 브라우저에서 목록 2·3페이지와 Mini LED 필터를 눌러 잡은 실제 값이다.
"""

import json
import unittest
from unittest import mock

from danawa_crawler import core
from danawa_crawler.core import Category, ListPage


def make_context(**overrides) -> core.DanawaListContext:
    fields = {name: "" for name in core.DanawaListContext.__dataclass_fields__}
    fields.update(category_code="757", physics_cate1="860", physics_cate2="13735", physics_cate3="0",
                  physics_cate4="0", group="11", depth="2", add_delivery="N", sort_method="BEST",
                  search_attributes=())
    fields.update(overrides)
    return core.DanawaListContext(**fields)


# 2026-12-01 브라우저가 보낸 모니터 목록 3페이지 요청 본문 (listCount 30)
BROWSER_BODY = {
    "categoryCode": "757", "page": 3, "listCount": 30, "sortMethod": "BEST", "viewMethod": "LIST",
    "searchMaker": "$undefined", "searchBrand": "$undefined", "searchAttributeValue": "$undefined",
    "priceRangeMinPrice": "$undefined", "priceRangeMaxPrice": "$undefined", "innerSearchKeyword": "$undefined",
    "innerDetailSearchKeyword": "$undefined", "registerDateRange": "$undefined", "sDiscountProductRate": "$undefined",
    "zeroPriceYN": "Y", "addDelivery": "N", "physicsCate1": "860", "physicsCate2": "13735", "physicsCate3": "",
    "physicsCate4": "", "group": 11, "depth": 2, "bSearchOptionMultiCategoryYN": "N",
    "finderAttributeValue": "$undefined", "bGamingNotebookFinderCategory": "$undefined", "sCompanyCategoryYN": "N",
}

GPU = {
    "productCode": 89732453,
    "name": {"maker": "PALIT", "brand": "", "product": "지포스 RTX 5060 Ti DUAL D7 8GB 이엠텍",
             "full": "PALIT 지포스 RTX 5060 Ti DUAL D7 8GB 이엠텍", "model": ""},
    "price": {"min": 782320, "total": 786320, "member": 782320, "memberTotal": 786320},
    "productStatus": 1, "productStatusName": "", "bundleProductList": [], "productBundleName": "",
    "link": {"product": "https://prod.danawa.com/info/?pcode=89732453&cate=112753"},
}
# 용량별 옵션 상품: 대표 상품(16GB)도 bundleProductList 안에 다시 나온다
RAM = {
    "productCode": 18965774,
    "name": {"full": "ESSENCORE KLEVV DDR5-5600 CL46 파인인포"},
    "price": {"min": 369780, "total": 372280},
    "productBundleName": "16GB",
    "bundleProductList": [
        {"productCode": 27913391, "bundleName": "32GB", "price": {"min": 755000, "total": 757500},
         "link": {"product": "https://prod.danawa.com/info/?pcode=27913391&cate=112752"}},
        {"productCode": 124719983, "bundleName": "24GB", "price": {"min": 493040, "total": 495540},
         "link": {"product": "https://prod.danawa.com/info/?pcode=124719983&cate=112752"}},
        {"productCode": 18965774, "bundleName": "16GB", "price": {"min": 369780, "total": 372280},
         "link": {"product": "https://prod.danawa.com/info/?pcode=18965774&cate=112752"}},
    ],
    "link": {"product": "https://prod.danawa.com/info/?pcode=18965774&cate=112752"},
}
NO_PRICE = {"productCode": 5, "name": {"full": "가격비교 예정 상품"}, "price": {"min": 0, "total": 0},
            "bundleProductList": []}


def rsc(products, total=852, has_next=True) -> str:
    data = {"success": True, "data": {"products": products, "totalCount": total,
                                      "pagination": {"currentPage": 1, "totalCount": total, "hasNextPage": has_next}}}
    return '0:{"a":"$@1","q":"?cate=112753","i":false}\n1:' + json.dumps(data, ensure_ascii=False) + "\n"


class ActionPayloadTests(unittest.TestCase):
    def test_payload_matches_what_the_browser_sends(self):
        self.assertEqual(core.action_payload(make_context(), 3, 30), BROWSER_BODY)

    def test_price_range_sort_and_maker(self):
        body = core.action_payload(make_context(), 1, 90, sort_method="MinPrice", price_min=500000,
                                   price_max=600000, search_maker="2109")
        self.assertEqual((body["sortMethod"], body["priceRangeMinPrice"], body["priceRangeMaxPrice"], body["searchMaker"]),
                         ("MinPrice", 500000, 600000, "2109"))

    def test_filter_uses_the_new_three_part_value(self):
        # 설정 파일은 옛 형식(속성|값|값|OR). 새 목록은 '속성|값|OR' 이고 여러 개면 쉼표로 잇는다
        context = make_context(search_attributes=("373925|1145746|1145746|OR", "373925|1145745|1145745|OR"))
        self.assertEqual(core.action_payload(context, 1, 30)["searchAttributeValue"],
                         "373925|1145746|OR,373925|1145745|OR")

    def test_add_delivery(self):
        self.assertEqual(core.action_payload(make_context(add_delivery="Y"), 1, 30)["addDelivery"], "Y")


class ServerActionTests(unittest.TestCase):
    def test_action_ids_are_read_from_the_chunk(self):
        js = ('let ab=(0,aM.createServerReference)("406e5b56dce9953eba334531fecf5f6918b99a5304",aM.callServer,'
              'void 0,aM.findSourceMapURL,"fetchProductList"),a_=(0,aM.createServerReference)'
              '("4065509b60ca2a219801a1aa00000000000000000",aM.callServer,void 0,aM.findSourceMapURL,"other")')
        self.assertEqual(core.server_action_ids(js)["fetchProductList"], "406e5b56dce9953eba334531fecf5f6918b99a5304")

    def test_rsc_result_follows_the_answer_reference(self):
        self.assertEqual(core.parse_rsc_result('0:{"a":"$@2"}\n1:{"x":1}\n2:{"y":2}\n'), {"y": 2})

    def test_list_page_from_answer(self):
        page = core.list_page_from_result(json.loads(rsc([GPU], total=852, has_next=True).split("\n")[1][2:]), False)
        self.assertEqual((page.total_count, page.has_next, len(page.products)), (852, True, 1))

    def test_failed_answer_is_an_error(self):
        with self.assertRaises(core.CrawlerError):
            core.list_page_from_result({"success": False, "message": "x"}, False)

    def test_fetch_posts_to_the_list_page_and_retries_after_a_new_deployment(self):
        core.forget_server_actions()
        session = mock.Mock()
        stale = mock.Mock(status_code=404, text="not found")
        fresh = mock.Mock(status_code=200, text=rsc([GPU], total=1, has_next=False))
        session.post.side_effect = [stale, fresh]
        with mock.patch.object(core, "find_server_action", side_effect=["old", "new"]) as find:
            page = core.fetch_ajax_product_list(session, make_context(), 1, 90,
                                                "https://prod.danawa.com/list/?cate=112753&page=1", 5)
        self.assertEqual(find.call_count, 2)
        self.assertEqual(session.post.call_args.kwargs["headers"]["next-action"], "new")
        self.assertEqual(session.post.call_args.args[0], "https://prod.danawa.com/list/?cate=112753")
        self.assertEqual(json.loads(session.post.call_args.kwargs["data"])[0]["page"], 1)
        self.assertEqual(len(page.products), 1)


class ListPageProductTests(unittest.TestCase):
    category = Category(slug="ram", name="RAM", url="https://prod.danawa.com/list/?cate=112752")

    def test_plain_product(self):
        [product] = core.parse_products(ListPage((GPU,), 1, False, False), self.category, "t")
        self.assertEqual((product.product_code, product.product_name, product.price, product.price_text),
                         ("89732453", "PALIT 지포스 RTX 5060 Ti DUAL D7 8GB 이엠텍", 782320, "782,320원"))
        self.assertEqual(product.product_url, "https://prod.danawa.com/info/?pcode=89732453&cate=112753")

    def test_bundle_products_get_the_option_in_their_name(self):
        products = {p.product_code: p for p in core.parse_products(ListPage((RAM,), 1, False, False), self.category, "t")}
        self.assertEqual(products["27913391"].product_name, "ESSENCORE KLEVV DDR5-5600 CL46 파인인포 (32GB)")
        self.assertEqual(products["18965774"].product_name, "ESSENCORE KLEVV DDR5-5600 CL46 파인인포 (16GB)")
        self.assertEqual(products["124719983"].price, 493040)
        self.assertEqual(len(products), 3)

    def test_single_option_product_keeps_the_option_in_its_name(self):
        single = {"productCode": 7, "name": {"full": "TeamGroup DDR4-2666 Elite"}, "price": {"min": 30000},
                  "productBundleName": "8GB", "bundleProductList": []}
        [product] = core.parse_products(ListPage((single,), 1, False, False), self.category, "t")
        self.assertEqual(product.product_name, "TeamGroup DDR4-2666 Elite (8GB)")

    def test_html_entities_in_names_are_decoded(self):
        item = {"productCode": 13077605, "name": {"full": "라이트컴 COMS PCI슬롯형 2.5&amp;3.5 철재 하드 가이드"},
                "price": {"min": 5000}, "productBundleName": "", "bundleProductList": []}
        [product] = core.parse_products(ListPage((item,), 1, False, False), self.category, "t")
        self.assertEqual(product.product_name, "라이트컴 COMS PCI슬롯형 2.5&3.5 철재 하드 가이드")

    def test_price_with_shipping_when_the_list_asks_for_it(self):
        [product] = core.parse_products(ListPage((GPU,), 1, False, True), self.category, "t")
        self.assertEqual(product.price, 786320)

    def test_product_without_price(self):
        [product] = core.parse_products(ListPage((NO_PRICE,), 1, False, False), self.category, "t")
        self.assertEqual((product.price, product.price_text), (None, "가격없음"))

    def test_count_and_next_page(self):
        page = ListPage((GPU,), 852, True, False)
        self.assertEqual(core.total_count_from_html(page), 852)
        self.assertTrue(core.has_next_page(page, 1))
        self.assertFalse(core.has_next_page(ListPage((GPU,), 1, False, False), 1))


class ListContextUrlTests(unittest.TestCase):
    def test_context_comes_from_the_next_list_page(self):
        # /list/index.php 는 2026-11 부터 404
        category = Category(slug="monitor", name="모니터", url="https://prod.danawa.com/list/?cate=112757")
        with mock.patch.object(core, "fetch_with_requests", return_value="<html></html>") as fetch, \
                mock.patch.object(core, "parse_list_context", return_value=make_context()):
            core.fetch_list_context(category, 90, 5)
        url = fetch.call_args.args[1]
        self.assertTrue(url.startswith("https://prod.danawa.com/list/?"), url)
        self.assertNotIn("index.php", url)


if __name__ == "__main__":
    unittest.main()
