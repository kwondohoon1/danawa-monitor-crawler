package main

// GPU·RAM·SSD 시간대별 수집: 가격 → 새 상품 스펙 → 사기 의심 가격 바로잡기 → 오픈마켓 최저가 → 시간별 기록·README.
// 규칙과 그 이유는 price_outliers.py·listings.py·open_market.py·hourly_prices.py 에 적혀 있다.

import (
	"errors"
	"fmt"
	"io"
	"maps"
	"math"
	"net/http"
	"os"
	"path/filepath"
	"slices"
	"strconv"
	"strings"
	"sync"
	"time"
)

const (
	firstHour, lastHour = 7, 18
	keepDays            = 7
	dropRatio           = 0.85 // 직전 가격보다 15% 넘게 떨어지면 쇼핑몰 목록 확인
	outlierRatio        = 0.85 // 기준보다 15% 넘게 싸면 혼자 튀는 가격
	newRatio            = 0.9  // 새 G마켓·옥션 상품은 10%
	consensusMalls      = 3
	suspectMin          = 5
	maxChecks           = 600
	newDays             = 14
	storeFailLimit      = 5
	oldDay              = "2026-09-01"
)

var (
	hourlySlugs  = []string{"gpu", "ram", "ssd"}
	hourlyLabels = map[string]string{"gpu": "그래픽카드", "ram": "RAM", "ssd": "SSD"}
	esmNames     = map[string]string{"EE128": "G마켓", "EE715": "옥션"}
	knownOld     = map[string]int{"EE128": 4890000000, "EE715": 690000000} // 상품번호가 이보다 작으면 오래된 상품
	reSkipName   = rx(`중고|해외구매|리퍼|벌크`)
	reStore      = rx(`storeNo:\s*(\d+),\s*storeName:\s*"([^"]*)"`)
	reNonDigit   = rx(`[^0-9]`)
)

func isEleven(mall string) bool { return mall == "TH201" || mall == "TY618D" }

func digitsOf(s string) int { return number(reNonDigit.ReplaceAllString(s, "")) }

func positive(s string) int { return max(0, number(strings.TrimSpace(s))) }

// ---- 판매 하나

type offer struct {
	price            int
	mall, name, code string
	shipping         int  // 모르면 -1
	trusted          bool // 오래된 G마켓·옥션 판매 — 혼자 싸도 빼지 않는다
}

func (o offer) total() int { return o.price + max(0, o.shipping) }

type rejected struct {
	offer
	why string
}

func byPrice(a, b offer) int { return a.price - b.price }

// ---- 처음 본 날 기록 + 수동 제외 목록

type pair struct{ mall, code string }

type listings struct {
	data          string
	seen          map[pair]string
	stores        map[string][2]string // 11번가 상품번호 → 스토어 번호, 이름
	blockListings map[pair]bool
	blockProducts map[string]bool
	blockMalls    map[string]bool
	blockStores   map[string]bool
	mu            sync.Mutex
	storeFailed   map[string]bool
	dirty         bool
}

func loadListings(data string) (*listings, error) {
	l := &listings{data: data, seen: map[pair]string{}, stores: map[string][2]string{}, blockListings: map[pair]bool{},
		blockProducts: map[string]bool{}, blockMalls: map[string]bool{}, blockStores: map[string]bool{}, storeFailed: map[string]bool{}}
	rows, err := readIfExists(filepath.Join(data, "state", "listings_seen.csv"))
	if err != nil {
		return nil, err
	}
	for _, r := range rows {
		l.seen[pair{r["mall"], r["link_pcode"]}] = r["first_seen"]
	}
	if rows, err = readIfExists(filepath.Join(data, "state", "eleven_stores.csv")); err != nil {
		return nil, err
	}
	for _, r := range rows {
		l.stores[r["link_pcode"]] = [2]string{r["store_no"], r["store_name"]}
	}
	if rows, err = readIfExists(filepath.Join(data, "blocked_listings.csv")); err != nil {
		return nil, err
	}
	for _, r := range rows {
		get := func(k string) string { return strings.TrimSpace(r[k]) }
		switch {
		case get("store") != "":
			l.blockStores[get("store")] = true
		case get("link_pcode") != "":
			l.blockListings[pair{get("mall"), get("link_pcode")}] = true
		case get("product_code") != "":
			l.blockProducts[get("product_code")] = true
		case get("mall") != "":
			l.blockMalls[get("mall")] = true
		}
	}
	return l, nil
}

func (l *listings) isNew(o offer, day string) bool {
	if esmNames[o.mall] == "" || o.code == "" {
		return false
	}
	l.mu.Lock()
	key := pair{o.mall, o.code}
	if l.seen[key] == "" {
		l.seen[key] = day
		if n := digitsOf(o.code); n > 0 && n < knownOld[o.mall] {
			l.seen[key] = oldDay
		}
		l.dirty = true
	}
	first := l.seen[key]
	l.mu.Unlock()
	a, err1 := time.Parse(time.DateOnly, first)
	b, err2 := time.Parse(time.DateOnly, day)
	return err1 != nil || err2 != nil || b.Sub(a) < newDays*24*time.Hour
}

func (l *listings) blocked(o offer) bool {
	return l.blockMalls[o.mall] || l.blockListings[pair{o.mall, o.code}] || l.blockListings[pair{"", o.code}]
}

var elevenClient = &http.Client{Timeout: 10 * time.Second}

func fetchStore(code string) (store [2]string, err error) {
	resp, err := elevenClient.Get(elevenURL + "/products/" + code)
	if err != nil {
		return store, err
	}
	defer resp.Body.Close()
	body, err := io.ReadAll(resp.Body)
	if err != nil {
		return store, err
	}
	if resp.StatusCode != http.StatusOK {
		return store, statusError(resp.StatusCode)
	}
	if m := reStore.FindSubmatch(body); m != nil {
		store = [2]string{string(m[1]), string(m[2])}
	}
	return store, nil
}

// 11번가 상품의 스토어. 처음 보는 상품만 읽고 기록하며, 몇 번 실패하면 이번에는 더 묻지 않는다.
func (l *listings) storeOf(code string) [2]string {
	l.mu.Lock()
	store, ok := l.stores[code]
	skip := l.storeFailed[code] || len(l.storeFailed) >= storeFailLimit
	l.mu.Unlock()
	if ok || skip {
		return store
	}
	store, err := fetchStore(code)
	l.mu.Lock()
	defer l.mu.Unlock()
	if err != nil {
		l.storeFailed[code] = true
		fmt.Printf("  11st store lookup failed %s: %v\n", code, err)
		return store
	}
	l.stores[code] = store
	l.dirty = true
	return store
}

func (l *listings) blockedStore(o offer) string {
	if !isEleven(o.mall) || o.code == "" || len(l.blockStores) == 0 {
		return ""
	}
	s := l.storeOf(o.code)
	if !l.blockStores[s[0]] && !l.blockStores[s[1]] {
		return ""
	}
	if s[1] != "" {
		return s[1]
	}
	return s[0]
}

func (l *listings) save() error {
	if !l.dirty {
		return nil
	}
	var seen, stores [][]string
	for k, day := range l.seen {
		seen = append(seen, []string{k.mall, k.code, day})
	}
	for code, s := range l.stores {
		stores = append(stores, []string{code, s[0], s[1]})
	}
	slices.SortFunc(seen, slices.Compare)
	slices.SortFunc(stores, slices.Compare)
	if err := writeTable(filepath.Join(l.data, "state", "listings_seen.csv"), []string{"mall", "link_pcode", "first_seen"}, seen); err != nil {
		return err
	}
	l.dirty = false
	return writeTable(filepath.Join(l.data, "state", "eleven_stores.csv"), []string{"link_pcode", "store_no", "store_name"}, stores)
}

// 새 G마켓·옥션 상품의 사기 가격과 수동 제외 판매를 뺀다 (offers 는 가격순, market 은 같은 스펙 시세 또는 0)
func (l *listings) split(offers []offer, day string, market int) (kept []offer, removed []rejected) {
	var fresh []offer
	for _, o := range offers {
		switch {
		case l.blocked(o):
			removed = append(removed, rejected{o, "수동 제외"})
		case l.isNew(o, day):
			fresh = append(fresh, o)
		default:
			o.trusted = esmNames[o.mall] != "" && o.code != ""
			kept = append(kept, o)
		}
	}
	for len(kept) > 0 && isEleven(kept[0].mall) { // 스토어는 페이지를 읽어야 알 수 있어 가장 싼 것만 본다
		store := l.blockedStore(kept[0])
		if store == "" {
			break
		}
		removed = append(removed, rejected{kept[0], "막아 둔 11번가 스토어 " + store})
		kept = kept[1:]
	}
	ref := market
	for _, o := range kept {
		if ref == 0 || o.price < ref {
			ref = o.price
		}
	}
	for _, o := range fresh {
		if ref > 0 && float64(o.price) < float64(ref)*newRatio {
			removed = append(removed, rejected{o, fmt.Sprintf("새 %s 상품 %s, 믿을 만한 가격 %s", esmNames[o.mall], o.code, comma(ref))})
		} else {
			kept = append(kept, o)
		}
	}
	slices.SortStableFunc(kept, byPrice)
	return kept, removed
}

// ---- 사기 의심 가격 바로잡기

var (
	reMallList  = rx(`(?s)class="list__mall-price"(.*?)</ul>`)
	reMallItem  = rx(`(?s)<li(.*?)</li>`)
	reMallCode  = rx(`cmpnyc=(\w+)`)
	reLinkCode  = rx(`link_pcode=(\w+)`)
	reMallPrice = rx(`class="text__num">([\d,]+)<`)
	reSpeed     = rx(`(\d{4,5})`)
	fixFields   = []string{"hour", "category", "product_code", "product_name", "crawled_price", "fixed_price", "baseline", "removed"}
	outlierCate = map[string]string{"gpu": "112753", "ram": "112752", "ssd": "112760"}
)

// 상품 페이지의 '쇼핑몰별 최저가' (현금 전용 제외, 가격순)
func mallOffers(src string) []offer {
	var out []offer
	if block := reMallList.FindStringSubmatch(src); block != nil { // 옛 페이지
		for _, m := range reMallItem.FindAllStringSubmatch(block[1], -1) {
			mall, price, code := reMallCode.FindStringSubmatch(m[1]), reMallPrice.FindStringSubmatch(m[1]), reLinkCode.FindStringSubmatch(m[1])
			if strings.Contains(m[1], "badge__cash") || mall == nil || price == nil {
				continue
			}
			o := offer{price: digitsOf(price[1]), mall: mall[1], shipping: -1}
			if code != nil {
				o.code = code[1]
			}
			out = append(out, o)
		}
	} else {
		for _, r := range list(valueAfter(flightText(src), "shopTableRows", isList)) {
			price := digitsOf(str(dig(r, "price")))
			if mall := str(dig(r, "companyCode")); !truthy(dig(r, "isCash")) && price > 0 && mall != "" {
				out = append(out, offer{price: price, mall: mall, code: str(dig(r, "linkProductCode")), shipping: -1})
			}
		}
	}
	slices.SortStableFunc(out, byPrice)
	return out
}

func compact(s string) string { return strings.ToUpper(strings.Join(strings.Fields(s), "")) }

// 상품코드 → 같은 스펙 묶음 (그래픽카드: 칩셋+VRAM). 시세 기준은 가격대가 좁은 그래픽카드만 쓴다.
func gpuGroups(data string) (map[string]string, error) {
	out := map[string]string{}
	for _, name := range []string{"gpu_specs.csv", "gpu_specs_new.csv"} {
		rows, err := readIfExists(filepath.Join(data, "specs", name))
		if err != nil {
			return nil, err
		}
		for _, r := range rows {
			if chip, memory := compact(r["chipset"]), compact(r["memory_size"]); chip != "" && memory != "" {
				out[r["product_code"]] = chip + "|" + memory
			}
		}
	}
	return out, nil
}

type suspect struct {
	ratio                         float64
	code, name                    string
	price, before, median         int // 0 이면 없음
	blocked, failed, lowestIsFake bool
	clean                         int // 바로잡은 가격. 0 이면 남는 판매 없음, -1 이면 모름
	removed                       []offer
	scam                          []rejected
	kept                          map[string]bool
}

func (s *suspect) removedText() string {
	var parts []string
	for _, r := range s.scam {
		parts = append(parts, fmt.Sprintf("%s:%d(%s)", r.mall, r.price, r.why))
	}
	for _, o := range s.removed {
		parts = append(parts, fmt.Sprintf("%s:%d", o.mall, o.price))
	}
	text := strings.Join(parts, " ")
	if s.median > 0 {
		text += fmt.Sprintf(" (같은 스펙 시세 %d)", s.median)
	}
	return text
}

func (s *suspect) judge(offers []offer, scam []rejected) {
	s.scam = scam
	s.lowestIsFake = len(scam) > 0 && !slices.ContainsFunc(offers, func(o offer) bool { return o.price <= s.price })
	type sale struct {
		price int
		mall  string
	}
	trusted := map[sale]bool{}
	for _, o := range offers {
		if o.trusted {
			trusted[sale{o.price, o.mall}] = true
		}
	}
	isTrusted := func(o offer) bool { return trusted[sale{o.price, o.mall}] }
	var ok []offer
	divide := func(odd func(offer) bool) {
		for _, o := range offers {
			if odd(o) && !isTrusted(o) {
				s.removed = append(s.removed, o)
			} else {
				ok = append(ok, o)
			}
		}
	}
	if s.median > 0 {
		floor := float64(s.median) * outlierRatio
		near := 0
		for _, o := range offers {
			if float64(o.price) <= float64(s.price)*1.1 {
				near++
			}
		}
		if !s.lowestIsFake && (float64(s.price) >= floor || near >= consensusMalls || (len(offers) > 0 && isTrusted(offers[0]))) {
			s.clean, ok = s.price, offers // 시세 범위, 여러 쇼핑몰이 같은 값, 오래된 G마켓·옥션 판매 → 그대로
		} else {
			divide(func(o offer) bool { return float64(o.price) < floor })
			if len(ok) > 0 {
				s.clean = ok[0].price
			}
		}
	} else {
		ref := 0.0 // 판매처가 하나면 비교할 것이 없다
		if n := len(offers); n == 2 {
			ref = float64(offers[1].price)
		} else if n > 2 {
			ref = float64(offers[min(5, n)/2].price) // 싼 5곳의 중간값 (이미 가격순)
		}
		divide(func(o offer) bool {
			return float64(o.price) < ref*outlierRatio && !(s.before > 0 && float64(o.price) >= float64(s.before)*dropRatio)
		})
		switch {
		case len(ok) > 0:
			s.clean = ok[0].price
		case !s.lowestIsFake:
			s.clean = -1
		}
	}
	s.kept = map[string]bool{}
	for _, o := range ok {
		s.kept[o.mall] = true
	}
	// 같은 가격·쇼핑몰이 양쪽에 있을 수는 없다 (기준이 가격과 쇼핑몰뿐)
}

func (c *client) fixCategory(data, day string, hour int, slug string) ([]fields, error) {
	path := filepath.Join(data, "latest", slug+".csv")
	header, rows, err := readTable(path)
	if err != nil {
		return nil, err
	}
	col := slices.Index(header, day)
	if col < 0 {
		return nil, nil
	}
	cell := func(row []string, i int) int {
		if i < len(row) {
			return positive(row[i])
		}
		return 0
	}
	// 직전 가격: 오늘 앞선 시간에 받은 값, 없으면 지난 날
	before := map[string]int{}
	for _, row := range rows {
		for i := col + 1; i < len(row); i++ {
			if p := positive(row[i]); p > 0 {
				before[row[0]] = p
				break
			}
		}
	}
	for h := hour - 1; h >= firstHour; h-- {
		if path := snapshotPath(data, day, slug, h); exists(path) {
			snap, err := readCSV(path)
			if err != nil {
				return nil, err
			}
			for _, r := range snap {
				if p := positive(r["price"]); p > 0 {
					before[r["product_code"]] = p
				}
			}
			break
		}
	}
	known, err := loadListings(data)
	if err != nil {
		return nil, err
	}
	groups, market := map[string]string{}, map[string]int{}
	if slug == "gpu" {
		if groups, err = gpuGroups(data); err != nil {
			return nil, err
		}
		prices := map[string][]int{}
		for _, row := range rows {
			if p, g := cell(row, col), groups[row[0]]; p > 0 && g != "" && !reSkipName.MatchString(row[1]) {
				prices[g] = append(prices[g], p)
			}
		}
		for g, list := range prices {
			if len(list) >= 5 {
				slices.Sort(list)
				market[g] = list[len(list)/2]
			}
		}
	}
	var checks []*suspect
	for _, row := range rows {
		s := &suspect{code: row[0], name: row[1], price: cell(row, col), before: before[row[0]], median: market[groups[row[0]]]}
		if s.price == 0 || reSkipName.MatchString(s.name) {
			continue
		}
		switch {
		case known.blockProducts[s.code]:
			s.blocked = true
		case s.median > 0:
			s.ratio = float64(s.price) / float64(s.median)
			if s.before > 0 && float64(s.price) >= float64(s.median)*newRatio {
				continue
			}
		case s.before == 0:
			s.ratio = 1
		case float64(s.price) < float64(s.before)*dropRatio:
			s.ratio = float64(s.price) / float64(s.before)
		default:
			continue
		}
		checks = append(checks, s)
	}
	slices.SortStableFunc(checks, func(a, b *suspect) int {
		if a.ratio != b.ratio {
			return int(math.Copysign(1, a.ratio-b.ratio))
		}
		return strings.Compare(a.code, b.code)
	})
	checks = checks[:min(maxChecks, len(checks))]
	if len(checks) == 0 {
		return nil, nil
	}
	parallel(len(checks), 6, func(i int) {
		s := checks[i]
		if s.blocked {
			return
		}
		src, err := c.get(baseURL + "/info/?pcode=" + s.code + "&cate=" + outlierCate[slug])
		if err != nil { // 페이지를 못 읽으면 그대로 둔다
			s.failed = true
			fmt.Printf("  %s %s: mall list failed (%v)\n", slug, s.code, err)
			return
		}
		s.judge(known.split(mallOffers(src), day, s.median))
	})
	if c.blocked() {
		return nil, errBlocked
	}
	if err := known.save(); err != nil {
		return nil, err
	}
	checks = slices.DeleteFunc(checks, func(s *suspect) bool { return s.failed })

	fixes := map[string]string{}
	var log []fields
	fix := func(s *suspect, price int, why string) {
		value, base := "", ""
		if price > 0 {
			value = strconv.Itoa(price)
		}
		if s.before > 0 {
			base = strconv.Itoa(s.before)
		}
		fixes[s.code] = value
		log = append(log, fields{"hour": fmt.Sprintf("%02d", hour), "category": slug, "product_code": s.code, "product_name": s.name,
			"crawled_price": strconv.Itoa(s.price), "fixed_price": value, "baseline": base, "removed": why})
	}
	counts := map[string]int{}
	for _, s := range checks {
		switch {
		case s.blocked:
			fix(s, 0, "(수동 제외 상품)")
		case s.clean > s.price:
			fix(s, s.clean, s.removedText())
		case s.lowestIsFake && s.clean <= 0:
			fix(s, 0, s.removedText()+" (새 G마켓·옥션 상품 단독)")
		default:
			continue
		}
		for _, o := range s.removed {
			if o.price == s.price {
				counts[o.mall]++
			}
		}
	}
	// 여러 번 빠진 쇼핑몰(사기 의심)에서만 파는 상품도 뺀다
	suspects := map[string]bool{}
	for mall, n := range counts {
		if n >= suspectMin {
			suspects[mall] = true
		}
	}
	for _, s := range checks {
		if _, done := fixes[s.code]; done || len(suspects) == 0 {
			continue
		}
		sellers := maps.Clone(s.kept)
		if s.clean == 0 {
			for _, o := range s.removed {
				sellers[o.mall] = true
			}
		}
		names := slices.Sorted(maps.Keys(sellers))
		if len(names) == 0 || slices.ContainsFunc(names, func(m string) bool { return !suspects[m] }) {
			continue
		}
		why := "(의심 쇼핑몰 단독 신규 상품)"
		if s.clean == 0 {
			why = fmt.Sprintf("(의심 쇼핑몰 단독, 같은 스펙 시세 %d)", s.median)
		} else if s.before > 0 {
			continue
		}
		for i, mall := range names {
			names[i] = fmt.Sprintf("%s:%d", mall, s.price)
		}
		fix(s, 0, strings.Join(names, " ")+" "+why)
	}
	if len(fixes) > 0 {
		for _, path := range []string{path, filepath.Join(data, "history", slug+"_price_history.csv")} {
			if err := setToday(path, day, fixes); err != nil {
				return nil, err
			}
		}
	}
	fmt.Printf("%s: checked %d suspicious prices, fixed %d %v\n", slug, len(checks), len(fixes), slices.Sorted(maps.Keys(suspects)))
	return log, nil
}

func setToday(path, day string, fixes map[string]string) error {
	header, rows, err := readTable(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil
	}
	if err != nil {
		return err
	}
	col := slices.Index(header, day)
	if col < 0 {
		return nil
	}
	for _, row := range rows {
		if v, ok := fixes[row[0]]; ok && col < len(row) {
			row[col] = v
		}
	}
	return writeTable(path, header, rows)
}

func (c *client) fixOutliers(data, day string, hour int, slugs []string) error {
	var results []fields
	for _, slug := range slugs {
		log, err := c.fixCategory(data, day, hour, slug)
		if err != nil {
			return err
		}
		results = append(results, log...)
	}
	path := filepath.Join(dayDir(data, day), "price_fixes.csv")
	old, err := readIfExists(path)
	if err != nil {
		return err
	}
	old = slices.DeleteFunc(old, func(r fields) bool {
		return r["hour"] == fmt.Sprintf("%02d", hour) && slices.Contains(slugs, r["category"])
	})
	if len(results)+len(old) == 0 && !exists(path) {
		return nil
	}
	return writeCSV(path, fixFields, append(old, results...))
}

// ---- 현금몰을 뺀 최저가 (오픈마켓 + 백화점·종합몰)

var openFields = []string{"product_code", "product_name", "price", "shipping", "mall", "offers", "removed", "price2", "ship2", "mall2"}

// '무료배송' → 0, '배송비 3,000원' → 3000, 알 수 없음 → -1
func shippingFee(text string) int {
	if strings.Contains(text, "무료") && !strings.Contains(text, "유/무료") {
		return 0
	}
	if d := reNonDigit.ReplaceAllString(text, ""); d != "" {
		return number(d)
	}
	return -1
}

func (c *client) openOffers(code string) ([]offer, error) {
	result, err := c.callAction(baseURL+"/info/?pcode="+code, "info", "getPriceCompareTabAction", []any{
		number(code), []int{0, 0, 0, 0},
		map[string]any{"sortType": "minPrice", "postPriceYN": false, "cardSaleYN": false, "openMarketMallCodes": []string{},
			"affiliateMallCodes": []string{}, "deliveryLeftRight": false, "warrantyYN": false},
		map[string]int{"openMarket": 10, "affiliate": 10},
	})
	if err != nil {
		return nil, err
	}
	if result == nil { // 오픈마켓·종합몰에서 파는 곳이 없는 상품
		return nil, nil
	}
	if !isObject(result) {
		return nil, errors.New("unexpected offer list")
	}
	var out []offer
	for _, section := range list(dig(result, "sections")) {
		if t := str(dig(section, "sectionType")); t != "openMarket" && t != "affiliate" {
			continue
		}
		for _, item := range list(dig(section, "items")) {
			price, ok := integer(dig(item, "rawPrice"))
			o := offer{price: price, mall: str(dig(item, "companyCode")), name: str(dig(item, "shop")), code: str(dig(item, "linkProductCode")), shipping: -1}
			if !ok || o.mall == "" {
				continue
			}
			if o.name == "" {
				o.name = o.mall
			}
			o.name = strings.TrimSpace(o.name)
			if truthy(dig(item, "hasNpay")) {
				o.name += "(스마트스토어)"
			}
			if d := dig(item, "delivery"); truthy(d) {
				o.shipping = shippingFee(str(d))
			} else if fee, ok := integer(dig(item, "deliveryPrice")); ok {
				o.shipping = fee
			}
			out = append(out, o)
		}
	}
	slices.SortStableFunc(out, byPrice)
	return out, nil
}

func cheapest(offers []offer) (best offer, ok bool) {
	for i, o := range offers {
		if i == 0 || o.total() < best.total() || (o.total() == best.total() && o.price < best.price) {
			best, ok = o, true
		}
	}
	return
}

// 믿을 만한 가격부터 시작해 상품가+배송비가 가장 싼 판매
func pick(offers []offer, floor float64) (best offer, removed []offer, ok bool) {
	for i, o := range offers {
		near := map[string]bool{}
		for _, other := range offers[i:] {
			if float64(other.price) <= float64(o.price)*1.1 {
				near[other.name] = true
			}
		}
		if float64(o.price) >= floor || len(near) >= consensusMalls || o.trusted {
			best, ok = cheapest(offers[i:])
			return best, offers[:i], ok
		}
	}
	return offer{}, offers, false
}

func feeText(fee int) string {
	if fee < 0 {
		return ""
	}
	return strconv.Itoa(fee)
}

func (c *client) openMarket(data, day string, hour int, slug string) error {
	latest, err := readCSV(filepath.Join(data, "latest", slug+".csv"))
	if err != nil {
		return err
	}
	latest = slices.DeleteFunc(latest, func(r fields) bool { return positive(r[day]) == 0 || reSkipName.MatchString(r["product_name"]) })
	if len(latest) == 0 {
		return nil
	}
	path := filepath.Join(data, "latest", slug+"_open.csv")
	old, err := readKeyed(path)
	if err != nil {
		return err
	}
	known, err := loadListings(data)
	if err != nil {
		return err
	}
	type answer struct {
		offers []offer
		err    error
	}
	answers := make([]answer, len(latest))
	parallel(len(latest), 8, func(i int) { answers[i].offers, answers[i].err = c.openOffers(latest[i]["product_code"]) })
	if c.blocked() {
		return errBlocked
	}
	if len(known.blockStores) > 0 { // 가장 싼 판매가 11번가면 스토어를 미리 함께 읽어 둔다
		codes := map[string]bool{}
		for _, a := range answers {
			if len(a.offers) > 0 && isEleven(a.offers[0].mall) && a.offers[0].code != "" {
				codes[a.offers[0].code] = true
			}
		}
		all := slices.Sorted(maps.Keys(codes))
		parallel(len(all), 8, func(i int) { known.storeOf(all[i]) })
	}
	var rows []fields
	failed, skipped := 0, 0
	for i, r := range latest {
		code, name := r["product_code"], r["product_name"]
		if answers[i].err != nil { // 못 읽은 상품은 직전 값을 쓴다
			failed++
			fmt.Printf("  %s %s: open-market list failed (%v)\n", slug, code, answers[i].err)
			if before := old.m[code]; before != nil {
				before["product_name"] = name
				rows = append(rows, before)
			}
			continue
		}
		if known.blockProducts[code] {
			continue
		}
		offers, scam := known.split(answers[i].offers, day, 0)
		best, removed, ok := pick(offers, float64(positive(r[day]))*outlierRatio)
		if !ok {
			continue // 믿을 만한 판매 없음
		}
		if len(removed)+len(scam) > 0 {
			skipped++
		}
		others := slices.DeleteFunc(slices.Clone(offers), func(o offer) bool { return slices.Contains(removed, o) || o.name == best.name })
		var why []string
		for _, s := range scam {
			why = append(why, fmt.Sprintf("%s:%d(%s)", s.name, s.price, s.why))
		}
		for _, o := range removed {
			why = append(why, fmt.Sprintf("%s:%d", o.name, o.price))
		}
		row := fields{"product_code": code, "product_name": name, "price": strconv.Itoa(best.price), "shipping": feeText(best.shipping),
			"mall": best.name, "offers": strconv.Itoa(len(answers[i].offers)), "removed": strings.Join(why, " ")}
		if second, ok := cheapest(others); ok {
			row["price2"], row["ship2"], row["mall2"] = strconv.Itoa(second.price), feeText(second.shipping), second.name
		}
		rows = append(rows, row)
	}
	if err := known.save(); err != nil {
		return err
	}
	if failed*2 > len(latest) {
		return fmt.Errorf("%s: open-market prices failed for %d of %d products", slug, failed, len(latest))
	}
	if err := writeCSV(path, openFields, rows); err != nil {
		return err
	}
	fmt.Printf("%s: open-market prices for %d/%d products (skipped fake low %d, failed %d)\n", slug, len(rows), len(latest), skipped, failed)
	return writeCSV(filepath.Join(dayDir(data, day), fmt.Sprintf("%s_open_%02d.csv", slug, hour)), openFields, rows)
}

// ---- 시간별 기록

func dayDir(data, day string) string { return filepath.Join(data, "hourly", day) }

func snapshotPath(data, day, slug string, hour int) string {
	return filepath.Join(dayDir(data, day), fmt.Sprintf("%s_%02d.csv", slug, hour))
}

func manifestPath(data, day string) string { return filepath.Join(dayDir(data, day), "collected.csv") }

func recordHour(data, day string, hour int, collectedAt string, slugs []string) error {
	manifest, err := readIfExists(manifestPath(data, day))
	if err != nil {
		return err
	}
	hh := fmt.Sprintf("%02d", hour)
	manifest = slices.DeleteFunc(manifest, func(r fields) bool { return r["hour"] == hh && slices.Contains(slugs, r["category"]) })
	for _, slug := range slugs {
		rows, err := readCSV(filepath.Join(data, "latest", slug+".csv"))
		if err != nil {
			return err
		}
		for _, r := range rows {
			r["price"] = r[day]
		}
		if err := writeCSV(snapshotPath(data, day, slug, hour), []string{"product_code", "product_name", "price"}, rows); err != nil {
			return err
		}
		manifest = append(manifest, fields{"hour": hh, "category": slug, "collected_at": collectedAt, "products": strconv.Itoa(len(rows))})
		if err := writeDayTable(data, day, slug); err != nil {
			return err
		}
	}
	slices.SortStableFunc(manifest, func(a, b fields) int {
		if d := strings.Compare(a["hour"], b["hour"]); d != 0 {
			return d
		}
		return slices.Index(hourlySlugs, a["category"]) - slices.Index(hourlySlugs, b["category"])
	})
	return writeCSV(manifestPath(data, day), []string{"hour", "category", "collected_at", "products"}, manifest)
}

// 상품 한 줄, 받은 시간마다 한 칸
func writeDayTable(data, day, slug string) error {
	header := []string{"product_code", "product_name"}
	table := newOrdered[fields]()
	for h := firstHour; h <= lastHour; h++ {
		rows, err := readIfExists(snapshotPath(data, day, slug, h))
		if err != nil {
			return err
		}
		if rows == nil {
			continue
		}
		label := fmt.Sprintf("%02d:00", h)
		header = append(header, label)
		for _, r := range rows {
			row := table.m[r["product_code"]]
			if row == nil {
				row = fields{"product_code": r["product_code"]}
				table.set(r["product_code"], row)
			}
			row["product_name"], row[label] = r["product_name"], r["price"]
		}
	}
	rows := table.values()
	slices.SortStableFunc(rows, func(a, b fields) int { return strings.Compare(a["product_name"], b["product_name"]) })
	return writeCSV(filepath.Join(dayDir(data, day), slug+".csv"), header, rows)
}

// 시간대별 폴더의 날짜들 (오래된 순)
func hourlyDays(data string) []string {
	entries, _ := os.ReadDir(filepath.Join(data, "hourly")) // 폴더가 아직 없으면 빈 목록
	var days []string
	for _, e := range entries {
		if e.IsDir() && reDate.MatchString(e.Name()) {
			days = append(days, e.Name())
		}
	}
	return days
}

func pruneOldDays(data, day string) error {
	today, err := time.Parse(time.DateOnly, day)
	if err != nil {
		return err
	}
	oldest := today.AddDate(0, 0, 1-keepDays).Format(time.DateOnly)
	for _, d := range hourlyDays(data) {
		if d < oldest {
			fmt.Println("removing old hourly folder:", d)
			if err := os.RemoveAll(dayDir(data, d)); err != nil {
				return err
			}
		}
	}
	return nil
}

const (
	readmeStart = "<!-- hourly-prices:start -->"
	readmeEnd   = "<!-- hourly-prices:end -->"
	blobURL     = "https://github.com/kwondohoon1/danawa-monitor-crawler/blob/main"
)

func readmeSection(data, day string, currentHour int) (string, error) {
	link := func(day, file, text string) string {
		return fmt.Sprintf("[%s](%s/data/hourly/%s/%s)", text, blobURL, day, file)
	}
	links := func(day, suffix string) string {
		var out []string
		for _, slug := range hourlySlugs {
			if exists(filepath.Join(dayDir(data, day), slug+".csv")) {
				out = append(out, link(day, slug+".csv", hourlyLabels[slug]+suffix))
			}
		}
		return strings.Join(out, " · ")
	}
	manifest, err := readIfExists(manifestPath(data, day))
	if err != nil {
		return "", err
	}
	lines := []string{readmeStart, fmt.Sprintf("## 그래픽카드 · RAM · SSD 시간대별 가격 (오늘: %s)", day), "",
		"07:00~18:00 KST 매시 정각에 다나와 최저가를 수집합니다. 링크를 누르면 그 시간에 수집한 가격 CSV가 열립니다.", ""}
	if l := links(day, " 오늘 시간대별 모아보기"); l != "" {
		lines = append(lines, l, "")
	}
	lines = append(lines, "| 시간 | 수집 시각 | 그래픽카드 | RAM | SSD |", "|---|---|---|---|---|")
	for h := firstHour; h <= lastHour; h++ {
		when := "대기"
		if h < currentHour {
			when = "미수집"
		}
		cells, first := []string{}, true
		for _, slug := range hourlySlugs {
			i := slices.IndexFunc(manifest, func(r fields) bool { return r["hour"] == fmt.Sprintf("%02d", h) && r["category"] == slug })
			if i < 0 {
				cells = append(cells, "—")
				continue
			}
			r := manifest[i]
			if at := r["collected_at"]; first && len(at) >= 16 {
				when, first = at[11:16], false
			}
			cells = append(cells, link(day, fmt.Sprintf("%s_%02d.csv", slug, h), comma(number(r["products"]))+"개"))
		}
		lines = append(lines, fmt.Sprintf("| %02d:00 | %s | %s |", h, when, strings.Join(cells, " | ")))
	}
	past := slices.DeleteFunc(hourlyDays(data), func(d string) bool { return d >= day })
	slices.Reverse(past)
	if len(past) > 0 {
		lines = append(lines, "", fmt.Sprintf("지난 %d일 시간대별 기록:", keepDays), "")
		for _, d := range past {
			lines = append(lines, "- "+d+": "+links(d, ""))
		}
	}
	return strings.Join(append(lines, readmeEnd), "\n"), nil
}

func updateReadme(path, data, day string, currentHour int) error {
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	text := strings.ReplaceAll(string(raw), "\r\n", "\n")
	section, err := readmeSection(data, day, currentHour)
	if err != nil {
		return err
	}
	start, end := strings.Index(text, readmeStart), strings.Index(text, readmeEnd)
	if start < 0 || end < start {
		return fmt.Errorf("%s has no hourly price section", path)
	}
	return writeFile(path, text[:start]+section+text[end+len(readmeEnd):])
}

// ---- 한 시간 몫

func (c *client) hourly(data, readme string) error {
	start := now()
	day, hour := start.Format(time.DateOnly), start.Hour()
	if hour < firstHour || hour > lastHour {
		fmt.Println("outside 07:00-18:00, nothing to collect")
		return nil
	}
	manifest, err := readIfExists(manifestPath(data, day))
	if err != nil {
		return err
	}
	done := 0
	for _, r := range manifest {
		if r["hour"] == fmt.Sprintf("%02d", hour) && slices.Contains(hourlySlugs, r["category"]) {
			done++
		}
	}
	if done == len(hourlySlugs) {
		fmt.Printf("%s %02d:00 already collected\n", day, hour)
		return nil
	}
	if err := c.prices(data, hourlySlugs, false, true); err != nil {
		return err
	}
	for _, slug := range hourlySlugs {
		if err := c.missingSpecs(data, slug); err != nil {
			return err
		}
	}
	if err := c.fixOutliers(data, day, hour, hourlySlugs); err != nil {
		return err
	}
	for _, slug := range hourlySlugs {
		if err := c.openMarket(data, day, hour, slug); err != nil {
			return err
		}
	}
	if err := recordHour(data, day, hour, stamp(start), hourlySlugs); err != nil {
		return err
	}
	if err := pruneOldDays(data, day); err != nil {
		return err
	}
	return updateReadme(readme, data, day, now().Hour())
}
