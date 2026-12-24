package main

import (
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// 파는 곳이 없으면 다나와는 null 을 준다. 읽기 실패가 아니므로 옛 가격을 남기면 안 된다. 진짜 실패면 남긴다.
func TestOpenMarketWithoutSellers(t *testing.T) {
	answers := map[string]string{
		"1": `null`,
		"2": `"broken"`,
		"3": `{"sections":[{"sectionType":"openMarket","items":[{"rawPrice":990,"companyCode":"A","shop":"가게","delivery":"무료배송"}]}]}`,
	}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fmt.Fprintf(w, "0:{\"a\":\"$@1\"}\n1:%s\n", answers[r.URL.Query().Get("pcode")])
	}))
	defer server.Close()
	oldBase := baseURL
	baseURL = server.URL
	actions["getPriceCompareTabAction"] = strings.Repeat("a", 40)
	defer func() { baseURL = oldBase; clear(actions) }()

	data, day := t.TempDir(), "2026-12-24"
	write := func(name string, header []string, rows ...[]string) {
		if err := writeTable(filepath.Join(data, name), header, rows); err != nil {
			t.Fatal(err)
		}
	}
	write("latest/gpu.csv", []string{"product_code", "product_name", day}, []string{"1", "가", "1000"}, []string{"2", "나", "1000"}, []string{"3", "다", "1000"})
	old := func(code string) []string { return []string{code, "", "777", "0", "옛가게", "1", "", "", "", ""} }
	write("latest/gpu_open.csv", openFields, old("1"), old("2"), old("3"))
	if err := newClient(5*time.Second, 1000).openMarket(data, day, 16, "gpu"); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(filepath.Join(data, "latest", "gpu_open.csv"))
	_, rows, _ := strings.Cut(string(got), "\r\n")
	if want := "2,나,777,0,옛가게,1,,,,\r\n3,다,990,0,가게,1,,,,\r\n"; rows != want {
		t.Errorf("got %q\nwant %q", rows, want)
	}
}
