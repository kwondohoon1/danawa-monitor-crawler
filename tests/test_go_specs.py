"""Go 스펙 수집기(go/)가 파이썬 규칙과 같은 값을 내고, 이어받기·차단·CSV 모양을 지키는지. Go 가 없으면 건너뛴다."""

import csv
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from danawa_crawler import component_specs, keyboard_specs, laptop_specs, monitor_specs, tv_specs

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("run_local", ROOT / "scripts" / "run_local.py")
run_local = importlib.util.module_from_spec(spec)
sys.modules["run_local"] = run_local
spec.loader.exec_module(run_local)

SPECS = {
    "monitor": ("게이밍 모니터 화이트", "모니터 / 80.1cm(32인치) / 4K UHD(3840 X 2160) / 240Hz(OC 275Hz) / QHD ↔ FHD / Fast IPS / 와이드(16 : 9) / 커브드 / 1,000nits / "
                "[게임특화] / FreeSync / G-Sync 호환 / [단자정보] / HDMI 2.1 / 출시가 / : / 263,000 / 원"),
    "tv": ("삼성 TV", "QLED TV / 189cm(75인치) / 4K UHD(3840x2160) / 120Hz / [화질] / HDR10+ / HDR10+ / 돌비 비전 / [스마트] / 넷플릭스 / 음성인식 / [단자] / HDMI"),
    "keyboard": ("한성 GK 저소음 적축", "키보드(기계식) / 유선+무선 / 텐키리스 / 87키 / 기계식 / 키압: 45g / 1000Hz / 1ms 응답속도 / 동시입력: 무한 / PBT / "
                 "이중사출 키캡 / 멀티페어링 / 내장 배터리 / 4000mAh"),
    "laptop": ("LG전자 그램 16", "노트북 / 40.6cm(16인치) / 1.19kg / 윈도우11 홈 / [화면] / WQXGA(2560x1600) / 144Hz / OLED / [CPU] / 인텔 / 코어 울트라7 / 255H / 코어 / : / 16코어 / "
               "[NPU] / 13TOPS / [그래픽] / 외장그래픽 / RTX5060 / VRAM:8GB / [램] / LPDDR5x / 온보드 / [램] / 32GB / [저장장치] / M.2 / 용량: / 1TB / "
               "[네트워크] / Wi-Fi 7 / 블루투스 5.4 / [영상입출력] / HDMI / 썬더볼트4 / [배터리] / 77Wh"),
    "gpu": ("지포스 RTX 5070 D7 12GB", "RTX 5070 / PCIe5.0x16(at x8) / GDDR7 / 부스트클럭: / 2542MHz / 출력단자: / HDMI2.1, DP2.1 / 650W 이상 / 가로(길이): / 282mm / 3팬"),
    "ram": ("DDR5-6000 (32GB(16Gx2))", "데스크탑용 / DDR5 / 6000MHz (PC5-48000) / 램타이밍: / CL30-38 / 1.35V / XMP3.0 / EXPO / 온다이ECC / LED 라이트 / 높이: / 44mm"),
    "ssd": ("990 PRO M.2 NVMe (2TB)", "M.2 (2280) / PCIe4.0x4 (64GT/s) / TLC(토글) / TLC / DRAM 탑재 / [성능] 순차읽기: / 7,450MB/s / TBW: / 1200TB / 방열판 미포함"),
}


def page(specs: str, new_design: bool = False) -> str:
    parts = "".join(f"<span>{t.strip()}</span><i>/</i>" for t in specs.split(" / "))
    head = '<head><meta property="og:image" content="https://img.example/a.jpg?shrink=160:160"><script>var x="등록월: 2020.1.";</script></head>'
    body = f'<div data-testid="ProductHeader-specs">{parts}</div>' if new_design else f'<div class="spec_list">\n<div class="items"><!-- x -->{parts}</div></div>'
    return f"<html>{head}<body>{body}<p>등록월<!-- -->: 2026.<b>3</b>.</p></body></html>"


def python_specs(slug: str, html: str, name: str) -> dict:
    if slug == "monitor":
        specs = monitor_specs.parse_monitor_specs(html)
        return {**specs, "color": specs["color"] or monitor_specs.extract_color_from_text(name)}
    if slug in component_specs.COMPONENTS:
        return component_specs.extract_component_specs(component_specs.COMPONENTS[slug], html, name)
    return {"tv": lambda: tv_specs.parse_tv_specs(html), "keyboard": lambda: keyboard_specs.extract_keyboard_specs(html, name),
            "laptop": lambda: laptop_specs.parse_laptop_specs(html, name)}[slug]()


class Danawa(BaseHTTPRequestHandler):
    asked: list = []
    status = 200

    def do_GET(self):
        code = self.path.strip("/")
        Danawa.asked.append(code)
        body = {"none": '<div class="spec_list"></div>', "odd": "<p>점검 중</p>"}.get(code, page(SPECS["tv"][1])).encode()
        self.send_response(404 if code == "gone" else Danawa.status)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@unittest.skipUnless(run_local.find_go(), "Go is not installed")
class GoSpecsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert run_local.build_crawler()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Danawa)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        Danawa.asked, Danawa.status = [], 200
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.output = self.dir / "specs" / "tv_specs.csv"
        self.output.parent.mkdir()

    def crawl(self, codes, *options):
        source = self.dir / "latest" / "tv.csv"
        source.parent.mkdir(exist_ok=True)
        with source.open("w", encoding="utf-8-sig", newline="") as file:
            csv.writer(file).writerows([["product_code", "product_name", "product_url"],
                                        *[[c, f'새 "이름", {c}', f"https://prod.danawa.com/{c}"] for c in codes]])
        env = {**os.environ, "DANAWA_BASE": f"http://127.0.0.1:{self.server.server_port}"}
        return subprocess.run([str(run_local.CRAWLER), "specs", "-data", str(self.dir), *options, "tv"], env=env,
                              capture_output=True, timeout=60).returncode

    def rows(self):
        with self.output.open(encoding="utf-8-sig", newline="") as file:
            return {row["product_code"]: row for row in csv.DictReader(file)}

    def previous(self, *rows):
        tv_specs.write_csv(self.output, [{**dict.fromkeys(tv_specs.SPEC_FIELDS, ""), **row} for row in rows])

    def test_same_values_as_python(self):
        for slug, (name, specs) in SPECS.items():
            for new_design in (False, True):
                html = page(specs, new_design)
                path = self.dir / "page.html"
                path.write_text(html, encoding="utf-8")
                result = subprocess.run([str(run_local.CRAWLER), "parse-saved", slug], capture_output=True,
                                        input=json.dumps([{"name": name, "path": str(path)}]).encode(), check=True)
                want = python_specs(slug, html, name)
                # TV 만 HTML 에 처음 나오는 '등록월'을 읽는다 (여기서는 script 안의 글자)
                self.assertEqual("2020/01" if slug == "tv" else "2026/03", want["registration_month"])
                self.assertGreater(sum(bool(v) for v in want.values()), 6, slug)
                self.assertEqual(want, json.loads(result.stdout)[0], (slug, new_design))

    def test_columns_match_python(self):
        fields = {"monitor": monitor_specs, "tv": tv_specs, "keyboard": keyboard_specs, "laptop": laptop_specs}
        (self.dir / "latest").mkdir()
        env = {**os.environ, "DANAWA_BASE": "http://127.0.0.1:9"}
        for slug in SPECS:
            if slug == "monitor":   # 저장 전에 디스플레이 기술 목록을 받으러 가므로 아래 대조 시험에서 본다
                continue
            want = fields[slug].SPEC_FIELDS if slug in fields else component_specs.COMPONENTS[slug].spec_fields
            (self.dir / "latest" / f"{slug}.csv").write_text("product_code,product_name\n", encoding="utf-8")
            subprocess.run([str(run_local.CRAWLER), "specs", "-data", str(self.dir), slug], check=True, capture_output=True, env=env)
            self.assertEqual(b"\xef\xbb\xbf" + ",".join(want).encode() + b"\r\n", (self.dir / "specs" / f"{slug}_specs.csv").read_bytes(), slug)

    def test_file_is_byte_identical_to_python_csv(self):
        self.assertEqual(0, self.crawl(["1", "none"]))
        rows = self.rows()
        self.assertEqual(("ok", "no_spec"), (rows["1"]["fetch_status"], rows["none"]["fetch_status"]))
        self.assertRegex(rows["1"]["collected_at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+09:00$")
        written = self.output.read_bytes()
        tv_specs.write_csv(self.output, rows.values())
        self.assertEqual(self.output.read_bytes(), written)

    def test_only_missing_and_failed_products(self):
        self.previous({"product_code": "1", "product_name": "옛 이름", "resolution": "8K", "fetch_status": "ok"},
                      {"product_code": "2", "fetch_status": "error"})
        self.assertEqual(0, self.crawl(["1", "2", "3"], "-only-missing"))
        self.assertEqual(["2", "3"], sorted(Danawa.asked))
        self.assertEqual(('새 "이름", 1', "8K"), (self.rows()["1"]["product_name"], self.rows()["1"]["resolution"]))

    def test_failed_product_keeps_its_previous_specs(self):
        self.previous({"product_code": "gone", "resolution": "8K", "fetch_status": "ok"})
        self.assertEqual(1, self.crawl(["1", "gone", "odd"]))          # 5% 넘게 실패하면 실패로 알린다
        rows = self.rows()
        self.assertEqual(("8K", "ok"), (rows["gone"]["resolution"], rows["gone"]["fetch_status"]))
        self.assertEqual(("error", "spec_list not found"), (rows["odd"]["fetch_status"], rows["odd"]["error"]))

    def test_blocked_day_stops_early_and_keeps_the_file(self):
        Danawa.status = 403
        self.output.write_bytes(b"\xef\xbb\xbfproduct_code\r\n9\r\n")
        self.assertEqual(run_local.BLOCKED, self.crawl([str(i) for i in range(500)]))
        self.assertLess(len(Danawa.asked), 30)                         # 403 이 20번 이어지면 더 요청하지 않는다
        self.assertEqual(b"\xef\xbb\xbfproduct_code\r\n9\r\n", self.output.read_bytes())


if __name__ == "__main__":
    unittest.main()
