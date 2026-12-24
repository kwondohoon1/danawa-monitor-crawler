package main

// 다나와 목록(Next.js 서버 액션 fetchProductList) → 상품·가격. 규칙은 danawa_crawler/core.py 와 같다.

import (
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"net/http"
	"net/url"
	"slices"
	"strings"
	"sync"
	"time"
)

const (
	listAction   = "fetchProductList"
	undefined    = "$undefined" // 서버 액션 인자에서 '값 없음'
	listCount    = 90
	maxPages     = 100
	pageDelay    = 100 * time.Millisecond
	contextTries = 5
)

// ---- 서버 액션

var (
	reActionRef   = rx(`createServerReference\)\("([0-9a-f]{40,})",[^)]*?"(\w+)"\)`)
	reNextChunk   = rx(`/_next/static/chunks/[^"'\s]+?\.js`)
	reFlightChunk = rx(`self\.__next_f\.push\(\[1,"((?:\\.|[^"\\])*)"\]\)`)

	actions   = map[string]string{}
	actionsMu sync.Mutex
)

// 서버 액션 id 는 다나와가 새로 배포할 때마다 바뀌므로 페이지의 JS 조각에서 이름으로 찾는다 (실행 중엔 기억).
func (c *client) actionID(page, name string) (string, error) {
	actionsMu.Lock()
	defer actionsMu.Unlock()
	if id := actions[name]; id != "" {
		return id, nil
	}
	src, err := c.get(page)
	if err != nil {
		return "", err
	}
	for _, chunk := range unique(reNextChunk.FindAllString(src, -1)) {
		js, err := c.get(baseURL + chunk)
		if errors.Is(err, errBlocked) {
			return "", err
		}
		if err != nil {
			fmt.Printf("server action lookup: %s failed (%v)\n", chunk, err)
			continue
		}
		for _, m := range reActionRef.FindAllStringSubmatch(js, -1) {
			actions[m[2]] = m[1]
		}
		if id := actions[name]; id != "" {
			return id, nil
		}
	}
	return "", fmt.Errorf("could not find Danawa server action %s on %s", name, page)
}

func routerStateTree(segment string) string {
	return url.QueryEscape(fmt.Sprintf(`["",{"children":["(catalog)",{"children":["%s",{"children":["__PAGE__",{},null,null,0]},null,null,0]},null,null,0]},null,null,16]`, segment))
}

// 응답(줄마다 '0:{"a":"$@1",...}' / '1:{...}')에서 돌려준 값
func actionResult(text string) (any, error) {
	rows := map[string]string{}
	for line := range strings.Lines(text) {
		if key, value, ok := strings.Cut(line, ":"); ok {
			rows[key] = value
		}
	}
	first, err := decodeJSON(rows["0"])
	if err != nil {
		return nil, fmt.Errorf("unexpected Danawa server action answer: %.200q", text)
	}
	answer := dig(first, "a")
	if ref, ok := strings.CutPrefix(str(answer), "$@"); ok {
		return decodeJSON(rows[ref])
	}
	return answer, nil
}

func (c *client) callAction(page, segment, name string, args []any) (any, error) {
	body, err := json.Marshal(args)
	if err != nil {
		return nil, err
	}
	for attempt := range 2 { // 배포가 바뀌어 id 가 안 맞으면 한 번 다시 찾는다
		id, err := c.actionID(page, name)
		if err != nil {
			return nil, err
		}
		text, err := c.request("POST", page, body, http.Header{
			"Accept":                 {"text/x-component"},
			"Content-Type":           {"text/plain;charset=UTF-8"},
			"Next-Action":            {id},
			"Next-Router-State-Tree": {routerStateTree(segment)},
			"Origin":                 {baseURL},
			"Referer":                {page},
		})
		if errors.Is(err, errBlocked) {
			return nil, err
		}
		if err == nil && strings.HasPrefix(text, "0:") {
			return actionResult(text)
		}
		if attempt == 1 {
			if err == nil {
				err = fmt.Errorf("unexpected answer: %.200q", text)
			}
			return nil, fmt.Errorf("server action %s: %w", name, err)
		}
		fmt.Printf("server action %s: %v, looking up the action again\n", name, err)
		actionsMu.Lock()
		clear(actions)
		actionsMu.Unlock()
	}
	panic("unreachable")
}

// ---- 목록 페이지에서 읽는 분류 정보

type listCategory struct {
	slug, name, cate string
	attributes       []string // 다나와 목록 필터 '속성|값|값|OR'
	addDelivery      bool     // 배송비 포함가로 받음
}

type listContext struct {
	category, listCategory string
	physics                [4]string
	group, depth           int
	total                  string
}

func flightText(src string) string {
	var b strings.Builder
	for _, m := range reFlightChunk.FindAllStringSubmatch(src, -1) {
		var s string
		if json.Unmarshal([]byte(`"`+m[1]+`"`), &s) == nil {
			b.WriteString(s)
		}
	}
	return b.String()
}

// "key": 다음에 오는 값들 중 ok 가 처음 받아들이는 것
func valueAfter(text, key string, ok func(any) bool) any {
	marker := `"` + key + `":`
	for {
		i := strings.Index(text, marker)
		if i < 0 {
			return nil
		}
		text = text[i+len(marker):]
		if v, err := decodeJSON(text); err == nil && ok(v) {
			return v
		}
	}
}

func isObject(v any) bool { _, ok := v.(map[string]any); return ok }
func isList(v any) bool   { _, ok := v.([]any); return ok }

var (
	reHierarchy = rx(`"uiCategoryHierarchyCodes":\[([^\]]*)\]`)
	reDigits    = rx(`\d+`)
	reTotal     = rx(`"totalCount":(\d+),"currentPage"`)
)

func parseContext(src string) (*listContext, error) {
	text := flightText(src)
	origin := valueAfter(text, "originCategory", isObject)
	code := str(dig(origin, "code"))
	if !isDigits(code) || len(code) < 4 {
		return nil, errors.New("could not find originCategory in Danawa list page")
	}
	physics, current := valueAfter(text, "physicsCategory", isObject), valueAfter(text, "currentCategory", isObject)
	either := func(key, fallback string) int {
		for _, v := range []any{dig(current, key), dig(origin, key)} {
			if s := str(v); s != "" {
				return number(s)
			}
		}
		return number(fallback)
	}
	ctx := &listContext{category: code[3:], listCategory: code[3:], group: either("group", code[:2]), depth: either("depth", code[2:3])}
	if m := reHierarchy.FindStringSubmatch(text); m != nil {
		if codes := reDigits.FindAllString(m[1], -1); len(codes) > 0 {
			ctx.listCategory = codes[len(codes)-1]
		}
	}
	for i := range ctx.physics {
		ctx.physics[i] = str(dig(physics, fmt.Sprintf("physicsCate%d", i+1)))
	}
	if m := reTotal.FindStringSubmatch(text); m != nil {
		ctx.total = m[1]
	}
	return ctx, nil
}

func (cat listCategory) pageURL() string { return baseURL + "/list/?cate=" + cat.cate }

func (c *client) context(cat listCategory) (*listContext, error) {
	target := fmt.Sprintf("%s&page=1&listCount=%d&viewMethod=LIST&categoryCode=%s&listCategoryCode=%s", cat.pageURL(), listCount, cat.cate, cat.cate)
	var last error
	for attempt := range contextTries {
		src, _, err := c.once("GET", target, nil, nil, true)
		if err == nil {
			var ctx *listContext
			if ctx, err = parseContext(src); err == nil {
				return ctx, nil
			}
		}
		if errors.Is(err, errBlocked) {
			return nil, err
		}
		last = err
		fmt.Printf("[%s] list context attempt %d failed: %v\n", cat.slug, attempt+1, err)
		time.Sleep(min(5*time.Second, time.Duration(1+attempt)*time.Second))
	}
	return nil, fmt.Errorf("could not load Danawa list context for %s: %w", cat.name, last)
}

// ---- 목록 한 페이지

type query struct {
	page, count        int
	sort, maker        string
	minPrice, maxPrice int // maxPrice 0 이면 가격 조건 없음
}

type listPage struct {
	products []any
	total    int // 모르면 -1
	next     bool
	priceKey string // 배송비 포함이면 total, 아니면 min
}

func (c *client) listPage(cat listCategory, ctx *listContext, q query) (*listPage, error) {
	optional := func(s string) string {
		if s == "" {
			return undefined
		}
		return s
	}
	var attributes []string
	for _, a := range cat.attributes { // '속성|값|값|OR' → 새 목록 '속성|값|OR'
		p := strings.Split(a, "|")
		if len(p) == 4 && p[1] == p[2] {
			p = slices.Delete(p, 2, 3)
		}
		attributes = append(attributes, strings.Join(p, "|"))
	}
	var low, high any = undefined, undefined
	if q.maxPrice > 0 {
		low, high = q.minPrice, q.maxPrice
	}
	delivery, priceKey := "N", "min"
	if cat.addDelivery {
		delivery, priceKey = "Y", "total"
	}
	result, err := c.callAction(cat.pageURL(), "list", listAction, []any{map[string]any{
		"categoryCode": ctx.category, "page": q.page, "listCount": q.count, "sortMethod": q.sort, "viewMethod": "LIST",
		"searchMaker": optional(q.maker), "searchBrand": undefined, "searchAttributeValue": optional(strings.Join(attributes, ",")),
		"priceRangeMinPrice": low, "priceRangeMaxPrice": high, "innerSearchKeyword": undefined, "innerDetailSearchKeyword": undefined,
		"registerDateRange": undefined, "sDiscountProductRate": undefined, "zeroPriceYN": "Y", "addDelivery": delivery,
		"physicsCate1": ctx.physics[0], "physicsCate2": ctx.physics[1], "physicsCate3": ctx.physics[2], "physicsCate4": ctx.physics[3],
		"group": ctx.group, "depth": ctx.depth, "bSearchOptionMultiCategoryYN": "N", "finderAttributeValue": undefined,
		"bGamingNotebookFinderCategory": undefined, "sCompanyCategoryYN": "N",
	}})
	if err != nil {
		return nil, err
	}
	data := dig(result, "data")
	if !isObject(data) || !truthy(dig(result, "success")) {
		return nil, fmt.Errorf("Danawa product list failed: %.200s", fmt.Sprint(result))
	}
	p := &listPage{products: list(dig(data, "products")), total: -1, next: truthy(dig(data, "pagination", "hasNextPage")), priceKey: priceKey}
	for _, v := range []any{dig(data, "totalCount"), dig(data, "pagination", "totalCount")} {
		if n, ok := integer(v); ok {
			p.total = n
			break
		}
	}
	return p, nil
}

type product struct {
	code, name    string
	price         int // 0 이면 가격 없음
	image, spec   string
	borrowedImage bool // 색상·용량 옵션이 대표 상품 사진을 빌려 씀
}

type products = ordered[product]

func (p *listPage) price(v any) int {
	if n, ok := integer(dig(v, p.priceKey)); ok && n > 100 {
		return n
	}
	return 0
}

func keepCheaper(all *products, p product) {
	old, ok := all.m[p.code]
	if !ok || (p.price > 0 && (old.price == 0 || p.price < old.price)) {
		all.set(p.code, p)
	}
}

func merge(all *products, more *products) (added int) {
	before := len(all.keys)
	for _, p := range more.values() {
		keepCheaper(all, p)
	}
	return len(all.keys) - before
}

func nameWithOption(base string, option any) string {
	o := normalizeSpace(html.UnescapeString(str(option)))
	if o == "" || strings.Contains(base, "("+o+")") || strings.HasSuffix(base, o) {
		return base
	}
	return base + " (" + o + ")"
}

func imageOf(item any) string {
	u, _, _ := strings.Cut(str(dig(item, "image", "url")), "?")
	return strings.TrimSpace(u)
}

func specOf(item any) string {
	d := dig(item, "description")
	if isObject(d) {
		d = dig(d, "pc", "raw")
	}
	return normalizeSpace(html.UnescapeString(str(d)))
}

// 용량·색상 묶음(bundleProductList)은 옵션마다 한 줄, 이름은 '기본 이름 (옵션)'
func (p *listPage) items() *products {
	all := newOrdered[product]()
	add := func(item any, name, image, spec string, borrowed bool) {
		if code := str(dig(item, "productCode")); isDigits(code) && name != "" {
			keepCheaper(all, product{code, name, p.price(dig(item, "price")), image, spec, borrowed && image != ""})
		}
	}
	for _, item := range p.products {
		base := normalizeSpace(html.UnescapeString(str(dig(item, "name", "full"))))
		image, spec, code := imageOf(item), specOf(item), str(dig(item, "productCode"))
		listed := false
		for _, b := range list(dig(item, "bundleProductList")) {
			own := imageOf(b)
			same := str(dig(b, "productCode")) == code
			listed = listed || same
			shown := own
			if shown == "" {
				shown = image
			}
			add(b, nameWithOption(base, dig(b, "bundleName")), shown, spec, own == "" && !same)
		}
		if !listed {
			add(item, nameWithOption(base, dig(item, "productBundleName")), image, spec, false)
		}
	}
	return all
}

// 목록에 실린 대표 상품 코드 → 가격 (다나와 totalCount 는 이것을 센다)
func (p *listPage) listed(into map[string]int) {
	for _, item := range p.products {
		if code := str(dig(item, "productCode")); isDigits(code) {
			into[code] = p.price(dig(item, "price"))
		}
	}
}

// ---- 카테고리 전체: 한 번에 보여 주는 양에 한도가 있어 가격대로 나눠 받는다

type priceRange struct{ low, high int }

func (r priceRange) String() string { return comma(r.low) + "-" + comma(r.high) }

func (r priceRange) split(listed map[string]int) (left, right priceRange, ok bool) {
	at := 0
	for _, p := range listed {
		at = max(at, p)
	}
	if at == 0 || r.low >= r.high {
		return
	}
	if at >= r.high {
		at = (r.low + r.high) / 2
	}
	if at < r.low || at >= r.high {
		return
	}
	return priceRange{r.low, at}, priceRange{at + 1, r.high}, true
}

func (c *client) boundary(cat listCategory, ctx *listContext, sort string) (int, error) {
	p, err := c.listPage(cat, ctx, query{page: 1, count: 30, sort: sort})
	if err != nil {
		return 0, err
	}
	for _, item := range p.items().values() {
		if item.price > 0 {
			return item.price, nil
		}
	}
	return 0, fmt.Errorf("could not determine price bounds for %s", cat.name)
}

// 한 조건의 목록을 끝 페이지까지
func (c *client) pages(cat listCategory, ctx *listContext, q query, label string) (all *products, listed map[string]int, total int, err error) {
	all, listed, total = newOrdered[product](), map[string]int{}, -1
	q.count = listCount
	for q.page = 1; q.page <= maxPages; q.page++ {
		if q.page > 1 {
			time.Sleep(pageDelay)
		}
		p, err := c.listPage(cat, ctx, q)
		if err != nil {
			return nil, nil, 0, err
		}
		if q.page == 1 {
			total = p.total
		}
		items := p.items()
		added := merge(all, items)
		p.listed(listed)
		fmt.Printf("[%s] %s page %d: %d products, %d new, %d total\n", cat.slug, label, q.page, len(items.keys), added, len(all.keys))
		if len(items.keys) == 0 || (q.page > 1 && added == 0) || !p.next {
			break
		}
	}
	return all, listed, total, nil
}

func byName(a, b product) int { return strings.Compare(a.name, b.name) }

func (c *client) crawlCategory(cat listCategory) ([]product, error) {
	ctx, err := c.context(cat)
	if err != nil {
		return nil, err
	}
	if ctx.total != "" && len(cat.attributes) == 0 {
		fmt.Printf("[%s] Danawa reports %s products before price splitting\n", cat.slug, comma(number(ctx.total)))
	}
	low, err := c.boundary(cat, ctx, "MinPrice")
	if err != nil {
		return nil, err
	}
	high, err := c.boundary(cat, ctx, "MaxPrice")
	if err != nil {
		return nil, err
	}
	all := newOrdered[product]()
	pending, done := []priceRange{{min(low, high), max(low, high)}}, map[priceRange]bool{}
	for len(pending) > 0 {
		r := pending[0]
		pending = pending[1:]
		if done[r] {
			continue
		}
		done[r] = true
		found, listed, total, err := c.pages(cat, ctx, query{sort: "MinPrice", minPrice: r.low, maxPrice: r.high}, "price "+r.String())
		if err != nil {
			return nil, err
		}
		// 파이썬은 가격대마다 이름순으로 합친다. 이름이 같은 상품의 순서까지 맞추려고 그대로 한다
		sorted := newOrdered[product]()
		items := found.values()
		slices.SortStableFunc(items, byName)
		for _, p := range items {
			sorted.set(p.code, p)
		}
		merge(all, sorted)
		if total < 0 || len(listed) >= total {
			continue
		}
		left, right, ok := r.split(listed)
		if !ok {
			fmt.Printf("[%s] warning: price %s returned %d/%d products but cannot be split further\n", cat.slug, r, len(listed), total)
			continue
		}
		fmt.Printf("[%s] splitting price %s because collected %d/%d: %s and %s\n", cat.slug, r, len(listed), total, left, right)
		count, err := c.listPage(cat, ctx, query{page: 1, count: 30, sort: "MinPrice", minPrice: left.low, maxPrice: left.high})
		if err != nil {
			return nil, err
		}
		covered := 0
		for _, p := range listed {
			if p >= left.low && p <= left.high { // 가격 없음(0)은 left.low 보다 작다
				covered++
			}
		}
		if count.total < 0 || covered < count.total {
			pending = slices.Insert(pending, 0, left)
		}
		pending = slices.Insert(pending, 0, right)
	}
	extra, _, _, err := c.pages(cat, ctx, query{sort: "NEW"}, "supplement NEW")
	if err != nil {
		return nil, err
	}
	items := extra.values()
	slices.SortStableFunc(items, byName)
	for _, p := range items {
		keepCheaper(all, p)
	}
	fmt.Printf("[%s] collected %d unique products\n", cat.slug, len(all.keys))
	out := all.values()
	slices.SortStableFunc(out, byName)
	return out, nil
}

// ---- 목록 필터 (노트북 제조사, 모니터 디스플레이 기술)

func (c *client) searchOptions(ctx *listContext) ([]any, error) {
	text, err := c.get(baseURL + "/api/list/search-option/?categoryCode=" + ctx.listCategory + "&mode=extend")
	if err != nil {
		return nil, err
	}
	answer, err := decodeJSON(text)
	return list(dig(answer, "filterGroups")), err
}

func baseOptions(group any) []any {
	if all := list(dig(group, "allOptions")); len(all) > 0 {
		return all
	}
	return list(dig(group, "baseOptions"))
}

var laptopMakers = []string{"에이서", "ASUS", "DELL", "GIGABYTE", "MSI", "레노버", "HP", "삼성전자", "LG전자"}

func (c *client) crawlLaptops() ([]product, error) {
	cat := listCategory{slug: "laptop", name: "노트북", cate: "112758"}
	ctx, err := c.context(cat)
	if err != nil {
		return nil, err
	}
	groups, err := c.searchOptions(ctx)
	if err != nil {
		return nil, err
	}
	codes := map[string]string{}
	for _, g := range groups {
		if str(dig(g, "type")) != "maker" {
			continue
		}
		options := slices.Clone(baseOptions(g)) // 처음 보이는 10곳뿐이고 나머지는 sortableOptions('더보기')에 있다
		if more, ok := dig(g, "sortableOptions").(map[string]any); ok {
			for _, v := range more {
				options = append(options, list(v)...)
			}
		}
		for _, o := range options {
			if v := str(dig(o, "value")); v != "" {
				codes[str(dig(o, "label"))] = v
			}
		}
		break
	}
	all := newOrdered[product]()
	for _, maker := range laptopMakers {
		if codes[maker] == "" {
			fmt.Printf("[laptop] Danawa has no maker filter '%s' now, skipped\n", maker)
			continue
		}
		for page := 1; page <= 2; page++ {
			p, err := c.listPage(cat, ctx, query{page: page, count: listCount, sort: "BEST", maker: codes[maker]})
			if err != nil {
				return nil, err
			}
			items := p.items()
			fmt.Printf("[laptop] %s page %d: %d products, %d new\n", maker, page, len(items.keys), merge(all, items))
		}
	}
	out := all.values()
	slices.SortStableFunc(out, byName)
	return out, nil
}

// 상품코드 → '퀀텀닷(QD) / Mini LED' (필터 순서). 상품 페이지에는 없어서 필터를 하나씩 걸어 받은 목록으로 안다.
func (c *client) displayTech() (map[string]string, error) {
	cat := listCategory{slug: "monitor_display_tech", name: "모니터", cate: "112757"}
	ctx, err := c.context(cat)
	if err != nil {
		return nil, err
	}
	groups, err := c.searchOptions(ctx)
	if err != nil {
		return nil, err
	}
	for _, g := range groups {
		if str(dig(g, "title")) != "디스플레이 기술" {
			continue
		}
		labels := map[string][]string{}
		for _, o := range baseOptions(g) {
			mode := str(dig(o, "metadata", "multiSelectType"))
			if mode == "" {
				mode = "OR"
			}
			value := str(dig(o, "value"))
			cat.attributes = []string{strings.Join([]string{str(dig(g, "metadata", "attributeSeq")), value, value, mode}, "|")}
			found, err := c.crawlCategory(cat)
			if err != nil {
				return nil, err
			}
			for _, p := range found {
				labels[p.code] = append(labels[p.code], str(dig(o, "label")))
			}
		}
		out := map[string]string{}
		for code, names := range labels {
			out[code] = strings.Join(names, " / ")
		}
		return out, nil
	}
	return nil, errors.New("'디스플레이 기술' filter not found")
}
