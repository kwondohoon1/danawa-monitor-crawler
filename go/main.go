// 다나와 수집기. scripts/run_local.py 가 빌드해서 부른다.
//
//	danawa hourly                              GPU·RAM·SSD 가격과 시간대별 기록
//	danawa prices [-ship] monitor              목록 가격 (여러 개 가능)
//	danawa laptop-prices                       제조사별 노트북 가격
//	danawa specs [-only-missing] tv            상품 스펙
//	danawa variant-images cpu case             부품 색상 옵션 사진
//
// 끝나는 값: 0 성공, 1 실패, 3 다나와가 막음(403).
package main

import (
	"errors"
	"flag"
	"fmt"
	"os"
	"time"
)

const (
	exitFailed  = 1
	exitBlocked = 3
)

func run(c *client, command string, args []string) error {
	fs := flag.NewFlagSet(command, flag.ExitOnError)
	data := fs.String("data", "data", "data folder")
	ship := fs.Bool("ship", false, "prices: include the shipping fee, saved as <slug>_ship")
	onlyMissing := fs.Bool("only-missing", false, "specs: only products without specs yet")
	limit := fs.Int("limit", 0, "specs: only the first N products")
	if err := fs.Parse(args); err != nil {
		return err
	}
	slugs := fs.Args()
	switch command {
	case "hourly":
		return c.hourly(*data, "README.md")
	case "laptop-prices":
		return c.laptopPrices(*data)
	case "prices", "variant-images":
		if len(slugs) == 0 {
			return errors.New("no category given")
		}
		if command == "prices" {
			return c.prices(*data, slugs, *ship, !*ship && slugs[0] != "monitor_miniled")
		}
		return c.variantImages(*data, slugs, 200)
	case "specs", "parse-saved":
		if len(slugs) != 1 || categories[slugs[0]].parse == nil {
			return errors.New("give one of: monitor tv keyboard laptop gpu ram ssd")
		}
		if command == "parse-saved" {
			return parseSaved(categories[slugs[0]])
		}
		return c.specs(*data, slugs[0], 6, *limit, *onlyMissing)
	}
	return fmt.Errorf("unknown command %q", command)
}

func main() {
	if len(os.Args) < 2 {
		fmt.Fprintln(os.Stderr, "usage: danawa hourly | prices | laptop-prices | specs | variant-images [options] [category ...]")
		os.Exit(2)
	}
	// 초당 요청 수: 스펙·사진은 상품 페이지를 수천 개 여므로 천천히, 시간대별 수집은 파이썬이 하던 속도(초당 25개쯤)보다 낮게
	rate := 8.0
	if os.Args[1] == "hourly" {
		rate = 15
	}
	if os.Getenv("DANAWA_BASE") != "" { // 시험용 서버
		rate = 2000
	}
	c := newClient(20*time.Second, rate)
	if err := run(c, os.Args[1], os.Args[2:]); err != nil {
		fmt.Fprintln(os.Stderr, os.Args[1]+":", err)
		if errors.Is(err, errBlocked) || c.sawRefusal() {
			os.Exit(exitBlocked)
		}
		os.Exit(exitFailed)
	}
}
