package main

// 하루 가격 수집: 가격 CSV(최근 8일·60일), 신제품 목록, 부품 카탈로그. 규칙은 core.py·new_products.py·catalog.py 와 같다.

import (
	"cmp"
	"fmt"
	"maps"
	"path/filepath"
	"regexp"
	"slices"
	"strconv"
	"strings"
	"time"
)

const (
	latestDays  = 8
	historyDays = 60
)

func loadCategories(slugs []string) ([]listCategory, error) {
	rows, err := readCSV("config/categories.csv")
	if err != nil {
		return nil, err
	}
	var out []listCategory
	for _, r := range rows { // 순서는 설정 파일 순서
		if slices.Contains(slugs, r["slug"]) {
			_, cate, _ := strings.Cut(r["url"], "cate=")
			out = append(out, listCategory{slug: r["slug"], name: r["name"], cate: cate, attributes: strings.Fields(r["search_attributes"])})
		}
	}
	if len(out) != len(slugs) {
		return nil, fmt.Errorf("unknown category in %v", slugs)
	}
	return out, nil
}

// 날짜 칸은 오늘부터 거꾸로 days 개. 지난 값은 기존 파일에서 가져온다.
func writePrices(path string, items []product, day string, days int) error {
	old, err := readIfExists(path)
	if err != nil {
		return err
	}
	previous := map[string]fields{}
	for _, r := range old {
		previous[r["product_code"]] = r
	}
	end, err := time.Parse(time.DateOnly, day)
	if err != nil {
		return err
	}
	header := []string{"product_code", "product_name"}
	for i := range days {
		header = append(header, end.AddDate(0, 0, -i).Format(time.DateOnly))
	}
	rows := make([]fields, len(items))
	for i, p := range items {
		row := fields{}
		maps.Copy(row, previous[p.code])
		row["product_code"], row["product_name"], row[day] = p.code, p.name, ""
		if p.price > 0 {
			row[day] = strconv.Itoa(p.price)
		}
		rows[i] = row
	}
	return writeCSV(path, header, rows)
}

func savePrices(data, slug string, items []product, day string) error {
	if len(items) == 0 {
		return fmt.Errorf("no products collected for %s", slug)
	}
	if err := writePrices(filepath.Join(data, "latest", slug+".csv"), items, day, latestDays); err != nil {
		return err
	}
	if err := writePrices(filepath.Join(data, "history", slug+"_price_history.csv"), items, day, historyDays); err != nil {
		return err
	}
	fmt.Printf("saved %d %s prices\n", len(items), slug)
	return nil
}

// 여러 카테고리를 모두 받은 뒤에 저장한다 (하나라도 실패하면 아무 파일도 바꾸지 않는다).
func (c *client) prices(data string, slugs []string, addDelivery, newProducts bool) error {
	cats, err := loadCategories(slugs)
	if err != nil {
		return err
	}
	day := now().Format(time.DateOnly)
	found := make([][]product, len(cats))
	for i := range cats {
		if addDelivery {
			cats[i].slug += "_ship"
			cats[i].addDelivery = true
		}
		if found[i], err = c.crawlCategory(cats[i]); err != nil {
			return err
		}
		if len(found[i]) == 0 {
			return fmt.Errorf("no products collected for %s", cats[i].slug)
		}
	}
	for i, cat := range cats {
		if err := savePrices(data, cat.slug, found[i], day); err != nil {
			return err
		}
		if !addDelivery {
			if err := writeCatalog(data, cat.slug, found[i], day); err != nil {
				return err
			}
		}
	}
	if newProducts {
		return updateNewProducts(data, slugs)
	}
	return nil
}

func (c *client) laptopPrices(data string) error {
	items, err := c.crawlLaptops()
	if err != nil {
		return err
	}
	if err := savePrices(data, "laptop", items, now().Format(time.DateOnly)); err != nil {
		return err
	}
	return updateNewProducts(data, []string{"laptop"})
}

// ---- 신제품

const (
	minNewCode         = 122_000_000
	registrationMonths = 3
)

var (
	reMonth = rx(`^\d{4}/\d{2}$`)
	reDate  = rx(`^\d{4}-\d{2}-\d{2}$`)
)

func excludedName(name string) bool {
	name = strings.Join(strings.Fields(name), "")
	return strings.Contains(name, "중고") || strings.Contains(name, "해외구매")
}

func newCandidate(code, name string) bool {
	return isDigits(code) && number(code) >= minNewCode && !excludedName(name)
}

func readKeyed(path string) (*ordered[fields], error) {
	rows, err := readIfExists(path)
	out := newOrdered[fields]()
	for _, r := range rows {
		for k, v := range r {
			r[k] = strings.TrimSpace(v)
		}
		if r["product_code"] != "" {
			out.set(r["product_code"], r)
		}
	}
	return out, err
}

func updateNewProducts(data string, slugs []string) error {
	for _, slug := range slugs {
		added, total, err := updateNew(data, slug)
		if err != nil {
			return err
		}
		fmt.Printf("[%s] added %d new products, %d recorded\n", slug, added, total)
	}
	return nil
}

func updateNew(data, slug string) (added, total int, err error) {
	latestPath := filepath.Join(data, "latest", slug+".csv")
	registryPath := filepath.Join(data, "new_products", slug+".csv")
	knownPath := filepath.Join(data, "state", "known_products", slug+".csv")
	header, _, err := readTable(latestPath)
	if err != nil {
		return
	}
	day := ""
	for _, h := range header {
		if reDate.MatchString(h) {
			day = max(day, h)
		}
	}
	if day == "" {
		return 0, 0, fmt.Errorf("no collection date found in %s", latestPath)
	}
	current, err := readKeyed(latestPath)
	if err != nil {
		return
	}
	first := !exists(knownPath)
	known, err := readKeyed(knownPath)
	if err != nil {
		return
	}
	registry := newOrdered[fields]()
	if !first {
		if registry, err = readKeyed(registryPath); err != nil {
			return
		}
	}
	names := []string{"product_code", "product_name", "first_collected_date"}
	if slug == "monitor" { // 모니터만 등록년월(스펙)로 판정한다
		names = append(names, "registration_month")
		if registry, added, err = monitorRegistry(data, day, current, known, registry, first); err != nil {
			return
		}
	} else {
		for _, r := range registry.values() {
			if !newCandidate(r["product_code"], r["product_name"]) {
				registry.remove(r["product_code"])
			}
		}
		for _, p := range current.values() {
			code, name := p["product_code"], p["product_name"]
			ok := newCandidate(code, name)
			if known.m[code] == nil && !first && ok {
				registry.set(code, fields{"product_code": code, "product_name": name, "first_collected_date": day})
				added++
			}
			known.set(code, fields{"product_code": code, "product_name": name})
			if r := registry.m[code]; r != nil {
				if ok {
					r["product_name"] = name
				} else {
					registry.remove(code)
				}
			}
		}
	}
	if err = writeCSV(registryPath, names, registry.values()); err != nil {
		return
	}
	rows := known.values()
	slices.SortFunc(rows, func(a, b fields) int { return strings.Compare(a["product_code"], b["product_code"]) })
	return added, len(registry.keys), writeCSV(knownPath, names[:2], rows)
}

func monitorRegistry(data, day string, current, known, previous *ordered[fields], first bool) (*ordered[fields], int, error) {
	specsPath := filepath.Join(data, "specs", "monitor_specs.csv")
	if !exists(specsPath) {
		return nil, 0, fmt.Errorf("%s not found", specsPath)
	}
	specs, err := readKeyed(specsPath)
	if err != nil {
		return nil, 0, err
	}
	start, err := time.Parse(time.DateOnly, day[:8]+"01")
	if err != nil {
		return nil, 0, err
	}
	recent := map[string]bool{}
	for i := range registrationMonths {
		recent[start.AddDate(0, -i, 0).Format("2006/01")] = true
	}
	registry := newOrdered[fields]()
	for _, r := range previous.values() { // 등록년월이 3개월을 벗어나면 뺀다
		code := r["product_code"]
		spec, month := specs.m[code], ""
		if m := spec["registration_month"]; reMonth.MatchString(m) {
			month = m
		} else if m := r["registration_month"]; reMonth.MatchString(m) {
			month = m
		}
		name := cmp.Or(current.m[code]["product_name"], spec["product_name"], r["product_name"])
		if (month != "" && !recent[month]) || excludedName(name) {
			continue
		}
		registry.set(code, fields{"product_code": code, "product_name": name,
			"first_collected_date": cmp.Or(r["first_collected_date"], day), "registration_month": month})
	}
	added := 0
	for _, p := range current.values() {
		code, name := p["product_code"], p["product_name"]
		month := specs.m[code]["registration_month"]
		if known.m[code] == nil && !first && !reMonth.MatchString(month) {
			continue // 스펙(등록년월)이 확인된 뒤에만 known 에 올려, 스펙이 늦게 와도 신제품 판정을 놓치지 않는다
		}
		isNew := known.m[code] == nil && !first
		known.set(code, fields{"product_code": code, "product_name": name})
		if isNew && recent[month] && !excludedName(name) && registry.m[code] == nil {
			registry.set(code, fields{"product_code": code, "product_name": name, "first_collected_date": day, "registration_month": month})
			added++
		}
	}
	return registry, added, nil
}

// ---- 부품 카탈로그 (사진 주소·스펙 요약)

var (
	catalogFields = []string{"product_code", "product_name", "image_url", "image_from_parent", "variant_image_url", "spec", "last_seen"}
	colorOptions  = regexp.MustCompile(`블랙|화이트|실버|그레이|핑크|블루|레드|그린|퍼플|옐로우|오렌지|베이지|민트|골드|크림|스노우|BLACK|WHITE|SILVER|GRAY|GREY|PINK|BLUE|RED|GREEN|PURPLE|GOLD`)
	reLastParen   = rx(`\(([^()]*)\)\s*$`)
	reOgImage     = rx(`og:image"?\s*content="([^"]+)"`)
)

func catalogPath(data, slug string) string { return filepath.Join(data, "catalog", slug+".csv") }

func saveCatalog(path string, rows []fields) error {
	slices.SortStableFunc(rows, func(a, b fields) int {
		return cmp.Or(cmp.Compare(len(a["product_code"]), len(b["product_code"])), strings.Compare(a["product_code"], b["product_code"]))
	})
	return writeCSV(path, catalogFields, rows)
}

// 오늘 목록에 없는 상품도 지우지 않는다 (목록에서 빠진 단종품이 창고에는 남아 있다).
func writeCatalog(data, slug string, items []product, day string) error {
	path := catalogPath(data, slug)
	old, err := readIfExists(path)
	if err != nil {
		return err
	}
	rows := newOrdered[fields]()
	for _, r := range old {
		rows.set(r["product_code"], r)
	}
	for _, p := range items {
		row := rows.m[p.code]
		if row == nil {
			row = fields{"product_code": p.code}
		}
		row["product_name"], row["last_seen"] = p.name, day
		if p.image != "" {
			row["image_url"], row["image_from_parent"] = p.image, "0"
			if p.borrowedImage {
				row["image_from_parent"] = "1"
			}
		} else if row["image_from_parent"] == "" {
			row["image_from_parent"] = "0"
		}
		if p.spec != "" {
			row["spec"] = p.spec
		}
		rows.set(p.code, row)
	}
	return saveCatalog(path, rows.values())
}

func needsOwnImage(r fields) bool {
	m := reLastParen.FindStringSubmatch(r["product_name"])
	return r["image_from_parent"] == "1" && r["variant_image_url"] == "" && m != nil && colorOptions.MatchString(strings.ToUpper(m[1]))
}

func ogImage(src string) string {
	m := reOgImage.FindStringSubmatch(src)
	if m == nil {
		return ""
	}
	url := strings.TrimSpace(strings.ReplaceAll(m[1], "&amp;", "&"))
	if strings.HasPrefix(url, "//") {
		url = "https:" + url
	}
	url, _, _ = strings.Cut(url, "?")
	return url
}

// 대표 사진을 빌려 쓰는 색상 옵션의 자기 사진. 한 번에 limit 개까지만 시도한다.
func (c *client) variantImages(data string, slugs []string, limit int) error {
	slugs = slices.Sorted(slices.Values(slugs))
	filled := 0
	for _, slug := range slugs {
		rows, err := readIfExists(catalogPath(data, slug))
		if err != nil {
			return err
		}
		changed := false
		for _, r := range rows {
			if limit == 0 || !needsOwnImage(r) {
				continue
			}
			limit--
			src, err := c.get(baseURL + "/info/?pcode=" + r["product_code"])
			if c.blocked() {
				return errBlocked
			}
			if err != nil {
				fmt.Printf("variant image failed %s: %v\n", r["product_code"], err)
			} else if image := ogImage(src); image != "" {
				r["variant_image_url"] = image
				changed = true
				filled++
			}
		}
		if changed {
			if err := saveCatalog(catalogPath(data, slug), rows); err != nil {
				return err
			}
		}
	}
	fmt.Printf("variant images filled: %d\n", filled)
	return nil
}
