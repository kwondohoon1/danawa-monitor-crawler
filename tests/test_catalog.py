"""부품 카탈로그 (2026-12-17): 목록 응답에 같이 오는 대표 사진 주소와 스펙 요약을 상품별로 모아 둔다.

배너 스튜디오 '재고구성' 플러그인이 이 파일을 브라우저에서 읽어 호환 판정(소켓·DDR·보드 규격·케이스 크기 …)과
부품 사진에 쓴다. 목록 응답에 이미 들어 있는 값이라 요청이 늘지 않는다.
"""

import csv
import tempfile
import unittest
from pathlib import Path

from danawa_crawler import catalog, core
from danawa_crawler.core import Category, ListPage

CASE = {
    "productCode": 102621416,
    "name": {"full": "DAVEN D7 Mesh 세븐팬"},
    "description": {"pc": {"raw": "ATX 케이스 / 지원보드규격: ATX, M-ATX, M-ITX / VGA 길이: 400mm"}},
    "image": {"url": "https://img.danuri.io/catalog-image/416/621/102/781df4.jpeg?shrink=130:130&_v=2026", "alt": "x"},
    "price": {"min": 49380, "total": 52250},
    "productBundleName": "블랙",
    "bundleProductList": [
        {"productCode": 102621416, "bundleName": "블랙", "price": {"min": 49380}, "image": {"url": ""}},
        {"productCode": 102621500, "bundleName": "화이트", "price": {"min": 51000}, "image": {"url": ""}},
    ],
    "link": {"product": "https://prod.danawa.com/info/?pcode=102621416&cate=112775"},
}
BOARD = {
    "productCode": 122697708,
    "name": {"full": "GIGABYTE B850M GAMING X WIFI6E 제이씨현"},
    "description": {"pc": {"raw": "AMD(소켓AM5) / AMD B850 / DDR5 / M-ATX (24.4x24.4cm)"}},
    "image": {"url": "https://img.danuri.io/catalog-image/197/697/122/7087.jpeg?shrink=130:130"},
    "price": {"min": 260000},
    "productBundleName": "",
    "bundleProductList": [],
}


class ListImageAndSpecTests(unittest.TestCase):
    category = Category(slug="case", name="케이스", url="https://prod.danawa.com/list/?cate=112775")

    def products(self, *items):
        return {p.product_code: p for p in core.parse_products(ListPage(items, 1, False, False), self.category, "t")}

    def test_plain_product_keeps_image_without_query_and_spec(self):
        p = self.products(BOARD)["122697708"]
        self.assertEqual(p.image_url, "https://img.danuri.io/catalog-image/197/697/122/7087.jpeg")
        self.assertEqual(p.spec, "AMD(소켓AM5) / AMD B850 / DDR5 / M-ATX (24.4x24.4cm)")
        self.assertFalse(p.image_from_parent)

    def test_default_option_uses_the_list_image_as_its_own(self):
        p = self.products(CASE)["102621416"]
        self.assertEqual(p.product_name, "DAVEN D7 Mesh 세븐팬 (블랙)")
        self.assertEqual(p.image_url, "https://img.danuri.io/catalog-image/416/621/102/781df4.jpeg")
        self.assertFalse(p.image_from_parent)
        self.assertIn("VGA 길이: 400mm", p.spec)

    def test_other_option_borrows_the_list_image_and_says_so(self):
        p = self.products(CASE)["102621500"]
        self.assertEqual(p.product_name, "DAVEN D7 Mesh 세븐팬 (화이트)")
        self.assertEqual(p.image_url, "https://img.danuri.io/catalog-image/416/621/102/781df4.jpeg")
        self.assertTrue(p.image_from_parent)
        self.assertIn("ATX 케이스", p.spec)

    def test_missing_description_and_image_are_empty(self):
        item = {"productCode": 9, "name": {"full": "무명 케이스"}, "price": {"min": 1000}, "bundleProductList": []}
        p = self.products(item)["9"]
        self.assertEqual((p.image_url, p.spec, p.image_from_parent), ("", "", False))

    def test_description_given_as_text_is_used_as_is(self):
        item = dict(BOARD, description="ATX 파워 / 850W")
        self.assertEqual(self.products(item)["122697708"].spec, "ATX 파워 / 850W")


def read_rows(path: Path) -> dict[str, dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as file:
        return {row["product_code"]: row for row in csv.DictReader(file)}


def product(code, name, image="", spec="", from_parent=False):
    return core.Product(category="case", product_code=code, product_name=name, price=1, price_text="1원",
                        product_url="", collected_at="t", image_url=image, spec=spec, image_from_parent=from_parent)


class WriteCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_writes_one_file_per_category_with_fixed_columns(self):
        catalog.write_catalog(self.out, {"case": [product("1", "A 케이스", "https://i/1.jpg", "ATX 케이스")]}, "2026-12-17")
        path = self.out / "catalog" / "case.csv"
        with path.open(encoding="utf-8-sig", newline="") as file:
            self.assertEqual(next(csv.reader(file)), catalog.CATALOG_FIELDS)
        row = read_rows(path)["1"]
        self.assertEqual((row["image_url"], row["spec"], row["image_from_parent"], row["last_seen"]),
                         ("https://i/1.jpg", "ATX 케이스", "0", "2026-12-17"))

    def test_merge_keeps_unseen_rows_updates_seen_rows_and_keeps_variant_images(self):
        catalog.write_catalog(self.out, {"case": [product("1", "A", "https://i/1.jpg", "old", True),
                                                  product("2", "B", "https://i/2.jpg", "B spec")]}, "2026-12-16")
        path = self.out / "catalog" / "case.csv"
        rows = read_rows(path)
        rows["1"]["variant_image_url"] = "https://i/1-white.jpg"
        catalog.write_rows(path, rows.values())

        catalog.write_catalog(self.out, {"case": [product("1", "A (화이트)", "https://i/1b.jpg", "new", True),
                                                  product("3", "C", "", "")]}, "2026-12-17")
        rows = read_rows(path)
        self.assertEqual(set(rows), {"1", "2", "3"})
        self.assertEqual((rows["1"]["product_name"], rows["1"]["image_url"], rows["1"]["spec"]),
                         ("A (화이트)", "https://i/1b.jpg", "new"))
        self.assertEqual(rows["1"]["variant_image_url"], "https://i/1-white.jpg")
        self.assertEqual(rows["1"]["last_seen"], "2026-12-17")
        self.assertEqual(rows["2"]["last_seen"], "2026-12-16")  # 오늘 목록에 없어도 지우지 않는다(단종 재고용)

    def test_empty_new_values_do_not_wipe_known_ones(self):
        catalog.write_catalog(self.out, {"case": [product("1", "A", "https://i/1.jpg", "spec")]}, "2026-12-16")
        catalog.write_catalog(self.out, {"case": [product("1", "A", "", "")]}, "2026-12-17")
        row = read_rows(self.out / "catalog" / "case.csv")["1"]
        self.assertEqual((row["image_url"], row["spec"]), ("https://i/1.jpg", "spec"))


class VariantTargetTests(unittest.TestCase):
    def rows(self, *items):
        fields = {name: "" for name in catalog.CATALOG_FIELDS}
        return [dict(fields, **item) for item in items]

    def test_only_color_options_that_borrow_the_parent_image(self):
        rows = self.rows(
            {"product_code": "1", "product_name": "DAVEN D7 Mesh 세븐팬 (화이트)", "image_from_parent": "1"},
            {"product_code": "2", "product_name": "ESSENCORE KLEVV DDR5-5600 (32GB)", "image_from_parent": "1"},
            {"product_code": "3", "product_name": "DAVEN D7 Mesh 세븐팬 (블랙)", "image_from_parent": "0"},
            {"product_code": "4", "product_name": "NZXT H200 (WHITE)", "image_from_parent": "1",
             "variant_image_url": "https://i/4.jpg"},
            {"product_code": "5", "product_name": "3RSYS RC1900 ARGB (BLACK)", "image_from_parent": "1"},
        )
        self.assertEqual([row["product_code"] for row in catalog.variant_targets(rows)], ["1", "5"])

    def test_og_image_drops_the_query(self):
        html = '<meta property="og:image" content="https://img.danuri.io/catalog-image/1/2/3/abc.jpeg?shrink=160:160">'
        self.assertEqual(catalog.og_image(html), "https://img.danuri.io/catalog-image/1/2/3/abc.jpeg")
        self.assertEqual(catalog.og_image("<html></html>"), "")


if __name__ == "__main__":
    unittest.main()
