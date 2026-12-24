package main

// 상품 스펙 수집 (모니터·TV·키보드·노트북·GPU·RAM·SSD)

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

const stopAfter = 100

type category struct {
	cate   string
	fields []string
	parse  func(*page, string) fields
}

func columns(names string) []string {
	return append([]string{"collected_at", "product_code", "product_name", "product_url"}, strings.Fields(names)...)
}

const tail = " full_spec registration_month fetch_status error"

var categories = map[string]category{
	"monitor": {"112757", columns("inch resolution refresh_rate panel aspect_ratio shape brightness color special_features" + tail + " image_url display_tech"), parseMonitor},
	"tv":      {"10248425", columns("screen_size display_type resolution refresh_rate hdr smart_features" + tail), parseTv},
	"keyboard": {"112782", columns("size key_layout connection_type battery battery_capacity switch_contact_type switch_type actuation_force key_switch " +
		"polling_rate response_time rollover keycap_material keycap_printing extra_features" + tail), parseKeyboard},
	"laptop": {"112758", columns("brand graphics cpu ram ssd operating_system inch weight resolution refresh_rate panel cpu_brand cpu_model cpu_cores npu " +
		"graphics_type graphics_model graphics_memory ram_type ram_slots storage_slot wireless battery ports" + tail), parseLaptop},
	"gpu": {"112753", columns("chipset interface memory_type memory_size base_clock boost_clock stream_processors memory_bandwidth outputs power_consumption " +
		"recommended_psu power_connector length thickness fans" + tail), component(gpuFields)},
	"ram": {"112752", columns("usage generation capacity speed timing voltage module_count heatsink led_color height features" + tail), component(ramFields)},
	"ssd": {"11229608", columns("form_factor interface capacity nand dram controller seq_read seq_write read_iops write_iops tbw mtbf warranty heatsink" + tail), component(ssdFields)},
}

// ---- 수집

var errNoSpecs = errors.New("spec_list not found")

type specCrawler struct {
	*client
	category
	retries     int
	collectedAt string
}

func (c *specCrawler) specs(url, name string, fresh bool) (fields, string, error) {
	src, _, err := c.once("GET", url, nil, nil, fresh)
	if err != nil {
		return nil, "", err
	}
	p := newPage(src)
	f := c.parse(p, name)
	switch {
	case f["full_spec"] != "":
		return f, "ok", nil
	case p.container != nil: // 페이지는 열렸는데 다나와에 스펙이 없는 상품
		return f, "no_spec", nil
	}
	return nil, "", errNoSpecs
}

func (c *specCrawler) fetch(item fields) fields {
	row := fields{"collected_at": c.collectedAt, "product_code": item["product_code"], "product_name": item["product_name"], "product_url": item["product_url"]}
	var err error
	for attempt := 1; attempt <= c.retries+1; attempt++ {
		var f fields
		var status string
		if f, status, err = c.specs(item["product_url"], item["product_name"], attempt > 1); err == nil {
			for k, v := range f {
				row[k] = v
			}
			row["fetch_status"] = status
			return row
		}
		if errors.Is(err, errBlocked) {
			break // 막힌 것이니 같은 상품을 다시 두드리지 않는다
		}
		if attempt > c.retries {
			break
		}
		time.Sleep(min(2*time.Second, time.Duration(attempt)*250*time.Millisecond))
	}
	row["fetch_status"], row["error"] = "error", normalizeSpace(err.Error())
	return row
}

// known 에 있는 상품은 요청하지 않는다. 막힌 것으로 보이면 ok=false.
func (c *specCrawler) fetchAll(list []fields, known map[string]fields, workers int, name string) (rows []fields, ok bool) {
	var todo []fields
	for _, item := range list {
		if known[item["product_code"]] == nil {
			todo = append(todo, item)
		}
	}
	if len(known) > 0 {
		fmt.Printf("%s specs: %d already known, fetching %d\n", name, len(list)-len(todo), len(todo))
	}
	fetched := map[string]fields{}
	failed, lastError := 0, ""
	var mu sync.Mutex
	run := func(batch []fields) {
		parallel(len(batch), workers, func(i int) {
			row := c.fetch(batch[i])
			mu.Lock()
			defer mu.Unlock()
			fetched[row["product_code"]] = row
			if row["fetch_status"] == "error" {
				failed++
				lastError = row["error"]
			}
			if n := len(fetched); n%500 == 0 || n == len(todo) {
				fmt.Printf("%s specs: %d/%d\n", name, n, len(todo))
			}
		})
	}
	head := min(stopAfter, len(todo))
	run(todo[:head])
	// 새 상품 몇 개만 받다가 다 실패한 것은 막힌 게 아니라 그 상품들 문제일 수 있다 (known 이 있을 때)
	if head > 0 && failed == len(fetched) && (len(known) == 0 || head == stopAfter) {
		fmt.Printf("%s specs: the first %d products all failed (%s) - keeping the previous file\n", name, head, lastError)
		return nil, false
	}
	run(todo[head:])
	for _, item := range list {
		row := fetched[item["product_code"]]
		if row == nil {
			row = known[item["product_code"]]
			row["product_name"] = item["product_name"]
		}
		rows = append(rows, row)
	}
	return rows, true
}

func loadItems(path, cate string, limit int) ([]fields, error) {
	rows, err := readCSV(path)
	if err != nil {
		return nil, err
	}
	var out []fields
	for _, r := range rows {
		code, url := normalizeSpace(r["product_code"]), normalizeSpace(r["product_url"])
		if code == "" {
			continue
		}
		if url == "" {
			url = danawaURL + "/info/?pcode=" + code + "&cate=" + cate
		}
		out = append(out, fields{"product_code": code, "product_name": normalizeSpace(r["product_name"]), "product_url": url})
		if limit > 0 && len(out) == limit {
			break
		}
	}
	return out, nil
}

const (
	specRetries   = 2
	maxErrorShare = 0.05 // 이보다 많이 실패하면 실패로 끝낸다
)

func (c *client) specs(data, name string, workers, limit int, onlyMissing bool) error {
	input, output := filepath.Join(data, "latest", name+".csv"), filepath.Join(data, "specs", name+"_specs.csv")
	cat := categories[name]
	list, err := loadItems(input, cat.cate, limit)
	if err != nil {
		return err
	}
	previous, err := readIfExists(output)
	if err != nil {
		return err
	}
	old, known := map[string]fields{}, map[string]fields{}
	for _, row := range previous {
		old[row["product_code"]] = row
		if s := row["fetch_status"]; onlyMissing && (s == "ok" || s == "no_spec") {
			known[row["product_code"]] = row
		}
	}
	crawler := &specCrawler{c, cat, specRetries, stamp(now())}
	rows, ok := crawler.fetchAll(list, known, workers, name)
	if c.blocked() { // 도중에 막혔으면 반쪽 결과를 저장하지 않는다
		return errBlocked
	}
	if !ok {
		return errors.New("Danawa may be blocking")
	}
	failed, kept := 0, 0
	for i, row := range rows {
		code := row["product_code"]
		before := old[code]
		if row["fetch_status"] == "error" {
			failed++
			if before["fetch_status"] == "ok" { // 이번에 실패한 상품은 지난번에 받은 스펙을 그대로 쓴다
				before["product_name"] = row["product_name"]
				rows[i] = before
				kept++
			}
		}
		if name == "monitor" {
			rows[i]["display_tech"] = before["display_tech"]
		}
	}
	if failed > 0 {
		fmt.Printf("%s specs: %d/%d failed, %d kept from the previous file\n", name, failed, len(rows), kept)
	}
	if name == "monitor" {
		if tech, err := c.displayTech(); err != nil { // 목록 필터를 못 받으면 이전 값을 그대로 둔다
			fmt.Println("monitor specs: display_tech list failed, kept the previous values:", err)
		} else {
			for _, row := range rows {
				row["display_tech"] = tech[row["product_code"]]
			}
		}
	}
	if err := writeCSV(output, cat.fields, rows); err != nil {
		return err
	}
	fmt.Printf("saved %d %s specs to %s (%d errors)\n", len(rows), name, output, failed)
	if float64(failed) > float64(len(rows))*maxErrorShare {
		return fmt.Errorf("%d of %d products failed", failed, len(rows))
	}
	return nil
}

// 오늘 새로 올라와 아직 스펙이 없는 부품. 하루 한 번 쓰는 <slug>_specs.csv 와 부딪치지 않게 <slug>_specs_new.csv 에 둔다.
func (c *client) missingSpecs(data, slug string) error {
	cat := categories[slug]
	path := filepath.Join(data, "specs", slug+"_specs_new.csv")
	full, err := readKeyed(filepath.Join(data, "specs", slug+"_specs.csv"))
	if err != nil {
		return err
	}
	extra, err := readKeyed(path)
	if err != nil {
		return err
	}
	items, err := loadItems(filepath.Join(data, "latest", slug+".csv"), cat.cate, 0)
	if err != nil {
		return err
	}
	var missing, todo []fields
	for _, item := range items {
		if code := item["product_code"]; full.m[code] == nil {
			missing = append(missing, item)
			if extra.m[code]["fetch_status"] != "ok" {
				todo = append(todo, item)
			}
		}
	}
	crawler := &specCrawler{c, cat, 1, stamp(now())}
	rows := make([]fields, len(todo))
	parallel(len(todo), 8, func(i int) { rows[i] = crawler.fetch(todo[i]) })
	if c.blocked() {
		return errBlocked
	}
	for _, r := range rows {
		extra.set(r["product_code"], r)
	}
	var out []fields
	for _, item := range missing {
		if r := extra.m[item["product_code"]]; r != nil {
			out = append(out, r)
		}
	}
	if len(todo) > 0 {
		fmt.Printf("%s: fetched specs for %d new products\n", slug, len(todo))
	}
	if len(out) == 0 && !exists(path) {
		return nil
	}
	return writeCSV(path, cat.fields, out)
}

// 저장해 둔 페이지를 해석해 JSON 으로 (파이썬과 비교하는 시험용): 표준 입력 [{"name","path"}] → [{필드}]
func parseSaved(cat category) error {
	var list []struct{ Name, Path string }
	if err := json.NewDecoder(os.Stdin).Decode(&list); err != nil {
		return err
	}
	out := []fields{}
	for _, item := range list {
		data, err := os.ReadFile(item.Path)
		if err != nil {
			return err
		}
		out = append(out, cat.parse(newPage(string(data)), item.Name))
	}
	return json.NewEncoder(os.Stdout).Encode(out)
}
