package main

// 상품 페이지 HTML → 스펙. 규칙은 danawa_crawler/*_specs.py 와 같다 (tests/test_go_specs.py 가 두 쪽 결과를 비교).

import (
	"fmt"
	"regexp"
	"slices"
	"strconv"
	"strings"

	"golang.org/x/net/html"
)

type fields map[string]string

// 파이썬의 \b 는 한글도 글자로 본다. Go 의 \b 는 영문·숫자만 보므로 직접 적는다.
const (
	wordStart = `(?:^|[^\p{L}\p{N}_])`
	wordEnd   = `(?:$|[^\p{L}\p{N}_])`
)

func rx(pattern string) *regexp.Regexp { return regexp.MustCompile(pattern) }

func normalizeSpace(s string) string { return strings.Join(strings.Fields(s), " ") }

var (
	reTimes     = rx(`(?i)(\d)\s*x\s*(\d)`)
	reArrow     = rx(`\s*↔\s*`)
	reColon     = rx(`\s*:\s*`)
	reDigitPair = rx(`(\d):\s+(\d)`)
	reWon       = rx(`(\d)\s+원($|[^가-힣])`)
)

func clean(v string) string {
	v = normalizeSpace(v)
	for range 2 { // 앞뒤 숫자를 함께 먹으므로 '1x2x3' 은 두 번 돌아야 다 바뀐다
		v = reTimes.ReplaceAllString(v, "${1}x${2}")
	}
	v = reArrow.ReplaceAllString(v, " ↔ ")
	v = reColon.ReplaceAllString(v, ": ")
	for range 2 {
		v = reDigitPair.ReplaceAllString(v, "${1}:${2}")
	}
	return reWon.ReplaceAllString(v, "${1}원${2}")
}

// ---- HTML

func attr(n *html.Node, key string) string {
	for _, a := range n.Attr {
		if a.Key == key {
			return a.Val
		}
	}
	return ""
}

func hasClass(n *html.Node, class string) bool {
	return n.Type == html.ElementNode && slices.Contains(strings.Fields(attr(n, "class")), class)
}

func find(root *html.Node, ok func(*html.Node) bool) *html.Node {
	for n := range root.Descendants() {
		if ok(n) {
			return n
		}
	}
	return nil
}

func texts(n *html.Node) []string {
	var out []string
	var walk func(*html.Node)
	walk = func(n *html.Node) {
		if n.Type == html.TextNode {
			if s := normalizeSpace(n.Data); s != "" {
				out = append(out, s)
			}
		}
		if n.Type == html.ElementNode && (n.Data == "script" || n.Data == "style" || n.Data == "template") {
			return
		}
		for c := n.FirstChild; c != nil; c = c.NextSibling {
			walk(c)
		}
	}
	walk(n)
	return out
}

func parseHTML(src string) *html.Node {
	doc, err := html.Parse(strings.NewReader(src))
	if err != nil { // strings.Reader 는 읽기 오류가 없고, HTML 은 어떤 글이든 해석된다
		panic(err)
	}
	return doc
}

// 옛 페이지는 .spec_list .items, 새 페이지는 [data-testid="ProductHeader-specs"] 에 같은 스펙 요약이 있다.
func specContainer(doc *html.Node) *html.Node {
	for list := range doc.Descendants() {
		if hasClass(list, "spec_list") {
			if n := find(list, func(n *html.Node) bool { return hasClass(n, "items") }); n != nil {
				return n
			}
		}
	}
	if n := find(doc, func(n *html.Node) bool { return hasClass(n, "spec_list") }); n != nil {
		return n
	}
	return find(doc, func(n *html.Node) bool { return attr(n, "data-testid") == "ProductHeader-specs" })
}

var reOldSpecs = rx(`(?is)<div[^>]*class=["'][^"']*\bspec_list\b[^"']*["'][^>]*>\s*<div[^>]*class=["'][^"']*\bitems\b[^"']*["'][^>]*>(.*?)</div>`)

type page struct {
	src       string
	doc       *html.Node
	container *html.Node
}

func newPage(src string) *page {
	doc := parseHTML(src)
	return &page{src, doc, specContainer(doc)}
}

func (p *page) tokens() []string {
	if p.container == nil {
		return nil
	}
	return texts(p.container)
}

// TV·노트북: 옛 페이지는 .items 안의 첫 </div> 까지만 읽는다.
func (p *page) tokensToFirstDiv() []string {
	if m := reOldSpecs.FindStringSubmatch(p.src); m != nil {
		return texts(parseHTML(m[1]))
	}
	return p.tokens()
}

var reRegistered = rx(`등록월\s*:\s*(\d{4})\s*[./년]\s*(\d{1,2})`)

func month(text string) string {
	m := reRegistered.FindStringSubmatch(text)
	if m == nil {
		return ""
	}
	return fmt.Sprintf("%s/%02s", m[1], m[2])
}

func (p *page) registrationMonth() string { return month(strings.Join(texts(p.doc), " ")) }

func (p *page) imageURL() string {
	meta := find(p.doc, func(n *html.Node) bool { return n.Data == "meta" && attr(n, "property") == "og:image" })
	if meta == nil {
		return ""
	}
	url := normalizeSpace(attr(meta, "content"))
	if !strings.HasPrefix(url, "http") {
		return ""
	}
	url, _, _ = strings.Cut(url, "?") // ?shrink=160:160 은 작은 그림
	return url
}

// ---- 토큰

func joinTokens(tokens []string) string {
	var out []string
	for _, t := range tokens {
		n := len(out)
		switch {
		case t == "/":
			if n > 0 && out[n-1] != "/" {
				out = append(out, "/")
			}
		case t == ":":
			if n > 0 && out[n-1] != "/" && out[n-1] != ":" {
				out[n-1] += ":"
			}
		case n > 0 && strings.HasSuffix(out[n-1], ":"):
			out[n-1] += " " + t
		default:
			out = append(out, t)
		}
	}
	for len(out) > 0 && out[len(out)-1] == "/" {
		out = out[:len(out)-1]
	}
	return clean(strings.Join(out, " "))
}

func valueTokens(tokens []string) []string {
	var out []string
	for _, t := range tokens {
		if t != "/" && t != ":" {
			out = append(out, t)
		}
	}
	return out
}

func sectionTokens(tokens []string, section string) []string {
	start := slices.Index(tokens, "["+section+"]")
	if start < 0 {
		return nil
	}
	rest := tokens[start+1:]
	if end := slices.IndexFunc(rest, func(t string) bool { return strings.HasPrefix(t, "[") && strings.HasSuffix(t, "]") }); end >= 0 {
		rest = rest[:end]
	}
	return rest
}

func firstMatching(values []string, re *regexp.Regexp) string {
	for _, v := range values {
		if re.MatchString(v) {
			return clean(v)
		}
	}
	return ""
}

func unique(values []string) []string {
	var out []string
	for _, v := range values {
		if !slices.Contains(out, v) {
			out = append(out, v)
		}
	}
	return out
}

func matchingUnique(values []string, re *regexp.Regexp) string {
	var out []string
	for _, v := range values {
		if re.MatchString(v) {
			out = append(out, clean(v))
		}
	}
	return strings.Join(unique(out), " / ")
}

// candidates 순서대로 찾아 처음 들어 있는 것
func firstContained(text string, candidates ...string) string {
	for _, c := range candidates {
		if strings.Contains(text, c) {
			return c
		}
	}
	return ""
}

func firstValue(values []string, candidates ...string) string {
	for _, c := range candidates {
		if slices.ContainsFunc(values, func(v string) bool { return strings.Contains(v, c) }) {
			return c
		}
	}
	return ""
}

func number(s string) int { n, _ := strconv.Atoi(s); return n }

// ---- 모니터

var (
	reInch       = rx(`\d+(?:\.\d+)?\s*cm\s*\(\s*\d+(?:\.\d+)?\s*인치\s*\)|\d+(?:\.\d+)?\s*인치|\d+(?:\.\d+)?\s*cm`)
	reResolution = rx(`(?i)[0-9]{3,5}\s*x\s*[0-9]{3,5}`)
	reHz         = rx(`(?i)\d+(?:\.\d+)?\s*Hz` + wordEnd)
	reAspect     = rx(`\(\s*\d+\s*:\s*\d+\s*\)`)
	reShape      = rx(`평면|커브드|곡면|벤더블`)
	reNits       = rx(`(?i)(\d+(?:,\d{3})?(?:\.\d+)?)\s*nits?` + wordEnd)
	reColor      = rx(`색상\s*:?\s*(.+)`)
	panels       = []string{"QD-OLED", "OLED", "IPS Black", "Nano IPS", "Nano-IPS", "Fast IPS", "Rapid IPS", "AH-IPS", "IPS", "VA", "TN", "PLS", "ADS", "AHVA"}
	colorWords   = []string{"스페이스 그레이", "다크 그레이", "라이트 그레이", "매트 블랙", "블랙", "화이트", "실버", "그레이", "핑크", "블루", "레드", "그린",
		"옐로우", "골드", "베이지", "브라운", "민트", "퍼플", "오렌지", "네이비", "Black", "White", "Silver", "Gray", "Grey"}
)

func panel(values []string) string {
	for _, match := range []func(v, p string) bool{
		func(v, p string) bool { return v == p },
		strings.Contains,
	} {
		for _, v := range values {
			v = clean(v)
			for _, p := range panels {
				if match(strings.ToLower(v), strings.ToLower(p)) {
					return v
				}
			}
		}
	}
	return ""
}

func brightness(values []string) string {
	for _, v := range values {
		if m := reNits.FindStringSubmatch(v); m != nil {
			return strings.ReplaceAll(m[1], ",", "") + "nits"
		}
	}
	return ""
}

func color(tokens []string) string {
	for i, t := range tokens {
		if t == "[색상영역]" || t == "색상영역" {
			continue
		}
		if t == "색상" || t == "[색상]" {
			for _, next := range tokens[i+1 : min(i+4, len(tokens))] {
				if next != "/" && next != ":" {
					return clean(next)
				}
			}
		}
		if m := reColor.FindStringSubmatch(t); m != nil && !strings.Contains(t, "색상영역") {
			return clean(m[1])
		}
	}
	return ""
}

func colorFromName(name string) string {
	var found []string
	for _, w := range colorWords {
		if strings.Contains(strings.ToLower(name), strings.ToLower(w)) {
			found = append(found, w)
		}
	}
	return strings.Join(found, " / ")
}

func parseMonitor(p *page, name string) fields {
	tokens := p.tokens()
	values := valueTokens(tokens)
	f := fields{
		"inch":               firstMatching(values, reInch),
		"resolution":         firstMatching(values, reResolution),
		"refresh_rate":       firstMatching(values, reHz),
		"panel":              panel(values),
		"aspect_ratio":       firstMatching(values, reAspect),
		"shape":              firstMatching(values, reShape),
		"brightness":         brightness(values),
		"color":              color(tokens),
		"special_features":   joinTokens(sectionTokens(tokens, "게임특화")),
		"full_spec":          joinTokens(tokens),
		"registration_month": p.registrationMonth(),
		"image_url":          p.imageURL(),
	}
	if f["full_spec"] != "" && f["color"] == "" {
		f["color"] = colorFromName(name)
	}
	return f
}

// ---- TV

var (
	reTvSize       = rx(`\d+(?:\.\d+)?\s*인치`)
	reTvDisplay    = rx(`(?i)OLED|QLED|QNED|미니\s*LED|Mini\s*LED|Micro\s*RGB|LED|LCD|상업용디스플레이`)
	reTvResolution = rx(`(?i)UHD|QHD|FHD|HD|[0-9]{3,5}\s*x\s*[0-9]{3,5}`)
	reHdr          = rx(`(?i)HDR|HLG|Dolby\s*Vision|돌비\s*비전`)
)

func parseTv(p *page, _ string) fields {
	tokens := p.tokensToFirstDiv()
	values := valueTokens(tokens)
	registered := ""
	if i := strings.Index(p.src, "등록월"); i >= 0 {
		part := []rune(p.src[i:min(i+2000, len(p.src))])
		registered = month(strings.Join(texts(parseHTML(string(part[:min(500, len(part))]))), " "))
	}
	return fields{
		"screen_size":        firstMatching(values, reTvSize),
		"display_type":       firstMatching(values, reTvDisplay),
		"resolution":         firstMatching(values, reTvResolution),
		"refresh_rate":       firstMatching(values, reHz),
		"hdr":                matchingUnique(valueTokens(sectionTokens(tokens, "화질")), reHdr),
		"smart_features":     joinTokens(sectionTokens(tokens, "스마트")),
		"full_spec":          joinTokens(tokens),
		"registration_month": registered,
	}
}

// ---- 키보드

var (
	reKeys       = rx(`(\d{2,3})\s*키`)
	reMah        = rx(`(?i)(\d{3,5})\s*mAh`)
	reForce      = rx(`(?i)키압\s*:?\s*(\d+(?:\.\d+)?)\s*g`)
	reForceValue = rx(`(?i)^(\d+(?:\.\d+)?)\s*g$`)
	rePolling    = rx(`(?i)^(8000|4000|1000|125)\s*Hz$`)
	reResponse   = rx(`(?i)(0\.1|0\.125|0\.2|0\.25|1)\s*ms\s*응답속도`)
	reUnlimited  = rx(`동시입력\s*:?\s*무한|무한\s*동시입력`)
	reRollover   = rx(`동시입력\s*:?\s*(\d+)\s*키`)
)

type step struct {
	from  int
	label string
}

func bucket(values []string, re *regexp.Regexp, steps []step) string {
	for _, v := range values {
		if m := re.FindStringSubmatch(v); m != nil {
			for _, s := range steps {
				if number(m[1]) >= s.from {
					return s.label
				}
			}
		}
	}
	return ""
}

func firstGroup(values []string, re *regexp.Regexp, unit string) string {
	for _, v := range values {
		if m := re.FindStringSubmatch(v); m != nil {
			return m[1] + unit
		}
	}
	return ""
}

func actuationForce(values []string) string {
	for i, v := range values {
		if m := reForce.FindStringSubmatch(v); m != nil {
			return m[1] + "g"
		}
		if v == "키압" && i+1 < len(values) {
			if m := reForceValue.FindStringSubmatch(values[i+1]); m != nil {
				return m[1] + "g"
			}
		}
	}
	return ""
}

func switchContact(values []string, text string) string {
	has := func(s string) bool { return strings.Contains(text, s) }
	switch {
	case slices.Contains(values, "기계식"):
		return "기계식"
	case has("자석축"), has("마그네틱"):
		return "무접점(자석축)"
	case has("광축"):
		return "무접점(광축)"
	case has("정전용량"):
		return "무접점(정전용량)"
	case slices.Contains(values, "펜타그래프"):
		return "펜타그래프"
	case slices.Contains(values, "멤브레인"):
		return "멤브레인"
	}
	return ""
}

func rollover(values []string) string {
	text := strings.Join(values, " / ")
	if reUnlimited.MatchString(text) {
		return "무한"
	}
	if m := reRollover.FindStringSubmatch(text); m != nil {
		if number(m[1]) >= 5 {
			return "5키 이상"
		}
		return "5키 미만"
	}
	return ""
}

func parseKeyboard(p *page, name string) fields {
	tokens := p.tokens()
	values := valueTokens(tokens)
	text := strings.Join(append([]string{name}, values...), " / ")
	battery := ""
	for _, v := range values { // 후보 순서가 아니라 스펙에 먼저 나온 것
		if battery = firstContained(v, "내장 배터리", "AAA형 1개", "AAA형 2개", "AAA형 3개", "AA형 1개", "AA형 2개"); battery != "" {
			break
		}
	}
	var extra []string
	for _, f := range []string{"멀티페어링", "멀티미디어", "래피드 트리거"} {
		if strings.Contains(text, f) {
			extra = append(extra, f)
		}
	}
	return fields{
		"size":                firstValue(values, "컴팩트 풀배열", "텐키리스", "풀배열", "미니"),
		"key_layout":          bucket(values, reKeys, []step{{103, "103키 이상"}, {94, "102~94키"}, {84, "93~84키"}, {75, "83~75키"}, {0, "74키 이하"}}),
		"connection_type":     firstValue(values, "유선+무선", "유선", "무선"),
		"battery":             battery,
		"battery_capacity":    bucket(values, reMah, []step{{8000, "8000~mAh"}, {6000, "6000~7999mAh"}, {4000, "4000~5999mAh"}, {2000, "2000~3999mAh"}, {0, "2000mAh 미만"}}),
		"switch_contact_type": switchContact(values, text),
		"switch_type":         firstContained(text, "저소음", "넌클릭", "리니어", "클릭"),
		"actuation_force":     actuationForce(values),
		"key_switch": firstContained(text, "저소음 바다축", "저소음 솜사탕축", "제조사 축", "저소음 적축", "저소음 갈축", "자석축",
			"적축", "갈축", "청축", "황축", "흑축", "백축", "은축", "광축"),
		"polling_rate":       firstGroup(values, rePolling, "Hz"),
		"response_time":      firstGroup(values, reResponse, "ms 응답속도"),
		"rollover":           rollover(values),
		"keycap_material":    firstValue(values, "PBT", "ABS"),
		"keycap_printing":    firstValue(values, "이중사출 키캡", "염료승화 방식", "레이저각인 키캡"),
		"extra_features":     strings.Join(extra, " / "),
		"full_spec":          joinTokens(tokens),
		"registration_month": p.registrationMonth(),
	}
}

// ---- 노트북

func brandPattern(p string) *regexp.Regexp { return rx(`(?i)` + p) }

var (
	laptopBrands = []struct {
		name string
		re   *regexp.Regexp
	}{
		{"ACER", brandPattern(wordStart + `ACER` + wordEnd + `|에이서`)},
		{"ASUS", brandPattern(wordStart + `ASUS` + wordEnd + `|에이수스`)},
		{"DELL", brandPattern(wordStart + `DELL` + wordEnd + `|델`)},
		{"GIGABYTE", brandPattern(wordStart + `GIGABYTE` + wordEnd + `|기가바이트`)},
		{"MSI", brandPattern(wordStart + `MSI` + wordEnd)},
		{"LENOVO", brandPattern(wordStart + `LENOVO` + wordEnd + `|레노버`)},
		{"HP", brandPattern(wordStart + `HP` + wordEnd)},
		{"삼성", brandPattern(`삼성`)},
		{"LG", brandPattern(`LG전자|` + wordStart + `LG` + wordEnd)},
	}
	laptopSections = []string{"화면", "화면정보", "CPU", "NPU", "그래픽", "램", "구성", "저장장치", "네트워크", "영상입출력", "단자", "입력장치",
		"파워", "전원", "배터리", "주요제원", "용도"}
	cpuStops      = []string{"NPU", "그래픽", "램", "구성", "저장장치", "전원", "배터리", "용도", "화면", "화면정보"}
	graphicsStops = []string{"TGP", "램", "구성", "저장장치", "전원", "배터리", "용도", "화면", "화면정보", "CPU"}

	reKg            = rx(`(?i)\d+(?:\.\d+)?\s*kg` + wordEnd)
	reOs            = rx(`(?i)윈도우|Windows|OS미포함|프리도스|FreeDOS|리눅스|Linux|macOS|크롬OS`)
	reLaptopPanel   = rx(`(?i)OLED|AMOLED|IPS|WVA|TN|VA|미니\s*LED|Mini\s*LED|터치스크린`)
	reCpuBrand      = rx(`(?i)인텔|Intel|AMD|애플|Apple|퀄컴|Qualcomm`)
	reCpuModel      = rx(`(?i)코어\s*울트라|코어\s*\d|Core\s*Ultra|Core\s*i[3579]|라이젠\s*\d|Ryzen\s*\d|M[1-9]|스냅드래곤|Snapdragon|\d{3,5}[A-Z]{0,2}|[A-Z0-9]{3,}[- ][A-Z0-9]{2,}`)
	reTops          = rx(`(?i)\d+(?:\.\d+)?\s*TOPS` + wordEnd)
	reGraphicsType  = rx(`외장그래픽|내장그래픽|통합그래픽`)
	reGraphicsModel = rx(`(?i)RTX\s*\d{4}|GTX\s*\d{3,4}|Arc\s*[A-Z0-9]+|Radeon\s*[A-Z0-9 ]+|Intel\s*Graphics|Iris\s*Xe|UHD\s*Graphics|Adreno\s*[A-Z0-9]+|Mali\s*[A-Z0-9]+`)
	reSize          = rx(`(?i)\d+(?:\.\d+)?\s*(?:GB|TB)`)
	reRamType       = rx(`(?i)LPDDR\dX?|DDR\d|온보드|SO-DIMM`)
	reRamSlots      = rx(`램\s*교체|메모리\s*슬롯|슬롯\s*\d+개|온보드`)
	reStorageSlot   = rx(`(?i)M\.2|NVMe|저장\s*슬롯|슬롯\s*\d+개`)
	reWireless      = rx(`(?i)Wi-?Fi|802\.11|무선랜|블루투스|Bluetooth`)
	reBattery       = rx(`(?i)\d+(?:\.\d+)?\s*(?:Wh|mAh)` + wordEnd)
	rePorts         = rx(`(?i)USB|썬더볼트|Thunderbolt|HDMI|DP|DisplayPort|LAN|RJ-?45|카드리더|오디오|헤드폰`)
	reNotPorts      = rx(`CPU|그래픽|램`)

	reCores = labelPatterns(`\d+\s*코어`, "코어", "코어 수")
	reVram  = labelPatterns(`\d+(?:\.\d+)?\s*(?:GB|MB)`, "VRAM", "그래픽 메모리")
	reRamOf = labelPatterns(`\d+(?:\.\d+)?\s*(?:GB|TB)`, "램")
	reSsdOf = labelPatterns(`\d+(?:\.\d+)?\s*(?:TB|GB)`, "SSD", "용량")
)

func labelPatterns(value string, labels ...string) []*regexp.Regexp {
	var out []*regexp.Regexp
	for _, l := range labels {
		l = regexp.QuoteMeta(l)
		out = append(out, rx(`(?i)(?:\[`+l+`\]|`+l+`)\s*:?\s*(`+value+`)`))
	}
	return out
}

func labeledValue(spec string, patterns []*regexp.Regexp) string {
	for _, re := range patterns {
		if m := re.FindStringSubmatch(spec); m != nil {
			return clean(m[1])
		}
	}
	return ""
}

func label(v string) string { return strings.Trim(strings.TrimSpace(v), "[]") }

// 이름표 다음부터 다른 이름표가 나올 때까지
func section(values []string, name string, stops []string) []string {
	start := slices.IndexFunc(values, func(v string) bool { return label(v) == name })
	if start < 0 {
		return nil
	}
	rest := values[start+1:]
	if end := slices.IndexFunc(rest, func(v string) bool { l := label(v); return l != name && slices.Contains(stops, l) }); end >= 0 {
		rest = rest[:end]
	}
	return rest
}

func joinedSection(values []string, name string, stops []string) string {
	var out []string
	for _, v := range section(values, name, stops) {
		if v = clean(v); v != "" {
			out = append(out, v)
		}
	}
	return strings.Join(out, " / ")
}

func parseLaptop(p *page, name string) fields {
	tokens := p.tokensToFirstDiv()
	values := valueTokens(tokens)
	full := joinTokens(tokens)
	cpu, graphics := section(values, "CPU", laptopSections), section(values, "그래픽", laptopSections)
	brand := ""
	for _, b := range laptopBrands {
		if b.re.MatchString(name) {
			brand = b.name
			break
		}
	}
	ram := labeledValue(full, reRamOf)
	if ram == "" {
		ram = firstMatching(section(values, "구성", laptopSections), reSize)
	}
	var ports []string
	for _, v := range values {
		if rePorts.MatchString(v) && !reNotPorts.MatchString(v) {
			ports = append(ports, clean(v))
		}
	}
	return fields{
		"brand":              brand,
		"inch":               firstMatching(values, reInch),
		"weight":             firstMatching(values, reKg),
		"operating_system":   firstMatching(values, reOs),
		"resolution":         firstMatching(values, reResolution),
		"refresh_rate":       firstMatching(values, reHz),
		"panel":              firstMatching(values, reLaptopPanel),
		"cpu":                joinedSection(values, "CPU", cpuStops),
		"cpu_brand":          firstMatching(cpu, reCpuBrand),
		"cpu_model":          firstMatching(cpu, reCpuModel),
		"cpu_cores":          labeledValue(full, reCores),
		"npu":                firstMatching(values, reTops),
		"graphics":           joinedSection(values, "그래픽", graphicsStops),
		"graphics_type":      firstMatching(graphics, reGraphicsType),
		"graphics_model":     firstMatching(graphics, reGraphicsModel),
		"graphics_memory":    labeledValue(full, reVram),
		"ram":                ram,
		"ram_type":           firstMatching(values, reRamType),
		"ram_slots":          firstMatching(values, reRamSlots),
		"ssd":                labeledValue(full, reSsdOf),
		"storage_slot":       firstMatching(values, reStorageSlot),
		"wireless":           matchingUnique(section(values, "네트워크", laptopSections), reWireless),
		"battery":            firstMatching(values, reBattery),
		"ports":              strings.Join(unique(ports[:min(12, len(ports))]), " / "),
		"full_spec":          full,
		"registration_month": p.registrationMonth(),
	}
}

// ---- GPU · RAM · SSD

var (
	reSections   = rx(`^(?:\[[^\]]*\]\s*)+`)
	reCapacity   = rx(`(?i)\((\d+(?:\.\d+)?\s*[GT]B(?:\([^)]*\))?)\)\s*$`)
	reGpuMemory  = rx(`(?i)` + wordStart + `(\d+)\s*GB` + wordEnd)
	rePcie       = rx(`(?i)^PCIe[\d.]+x\d+(?:\(at x\d+\))?`)
	reGpuMemType = rx(`(?i)^G?DDR\d+X?$|^HBM\d*e?$`)
	rePsu        = rx(`(?i)^\d+W 이상$`)
	reFans       = rx(`^\d팬$`)
	reDdr        = rx(`(?i)^DDR\d$`)
	reRamSpeed   = rx(`(?i)^\d+\s*MHz.*$|^\d+\s*MT/s.*$`)
	reVoltage    = rx(`(?i)^\d+(?:\.\d+)?V$`)
	reSsdBus     = rx(`(?i)^(?:PCIe|SATA|NVMe|USB)[^:]*$`)
	reNand       = rx(`(?i)^(?:SLC|MLC|TLC|QLC)(?:\s.*)?$`)
)

type items []string

func (list items) labeled(labels ...string) string {
	for _, l := range labels {
		for _, item := range list {
			if v, ok := strings.CutPrefix(item, l+":"); ok {
				return normalizeSpace(v)
			}
		}
	}
	return ""
}

func (list items) matching(re *regexp.Regexp) string {
	for _, item := range list {
		if !strings.Contains(item, ":") {
			if m := re.FindString(item); m != "" {
				return m
			}
		}
	}
	return ""
}

func (list items) oneOf(candidates ...string) string {
	for _, c := range candidates {
		if slices.Contains(list, c) {
			return c
		}
	}
	return ""
}

// 첫 항목이 이름표 없는 값이면 그 값 (GPU 칩셋, SSD 크기)
func (list items) head() string {
	if len(list) == 0 || strings.Contains(list[0], ":") {
		return ""
	}
	return list[0]
}

func capacity(name string) string {
	if m := reCapacity.FindStringSubmatch(name); m != nil {
		return m[1]
	}
	return ""
}

func component(parse func(items, string) fields) func(*page, string) fields {
	return func(p *page, name string) fields {
		full := joinTokens(p.tokens())
		var list items
		for _, item := range strings.Split(full, " / ") {
			if item = normalizeSpace(reSections.ReplaceAllString(item, "")); item != "" {
				list = append(list, item)
			}
		}
		f := parse(list, name)
		f["full_spec"], f["registration_month"] = full, p.registrationMonth()
		return f
	}
}

func gpuFields(list items, name string) fields {
	chipset, memory := list.head(), ""
	if strings.HasPrefix(chipset, "PCIe") {
		chipset = ""
	}
	if m := reGpuMemory.FindStringSubmatch(name); m != nil {
		memory = m[1] + "GB"
	}
	return fields{
		"chipset": chipset, "interface": list.matching(rePcie), "memory_type": list.matching(reGpuMemType), "memory_size": memory,
		"base_clock": list.labeled("베이스클럭"), "boost_clock": list.labeled("부스트클럭"),
		"stream_processors": list.labeled("스트림 프로세서", "쿠다 프로세서"), "memory_bandwidth": list.labeled("VRAM 대역폭", "메모리 대역폭"),
		"outputs": list.labeled("출력단자"), "power_consumption": list.labeled("사용전력"), "recommended_psu": list.matching(rePsu),
		"power_connector": list.labeled("전원 포트"), "length": list.labeled("가로(길이)"), "thickness": list.labeled("두께"), "fans": list.matching(reFans),
	}
}

func ramFields(list items, name string) fields {
	var features []string
	for _, f := range []string{"XMP3.0", "XMP", "EXPO", "온다이ECC", "ECC", "PMIC 언락"} {
		if slices.Contains(list, f) {
			features = append(features, f)
		}
	}
	led := list.labeled("LED색상")
	if led == "" && slices.Contains(list, "LED 라이트") {
		led = "LED"
	}
	return fields{
		"usage": list.oneOf("데스크탑용", "노트북용", "서버용"), "generation": list.matching(reDdr), "capacity": capacity(name),
		"speed": list.matching(reRamSpeed), "timing": list.labeled("램타이밍"), "voltage": list.matching(reVoltage),
		"module_count": list.labeled("램개수"), "heatsink": list.labeled("히트싱크"), "led_color": led, "height": list.labeled("높이"),
		"features": strings.Join(features, " / "),
	}
}

func ssdFields(list items, name string) fields {
	return fields{
		"form_factor": list.head(), "interface": list.matching(reSsdBus), "capacity": capacity(name), "nand": list.matching(reNand),
		"dram": list.oneOf("DRAM 탑재", "DRAM 미탑재", "HMB 지원"), "controller": list.labeled("컨트롤러"),
		"seq_read": list.labeled("순차읽기"), "seq_write": list.labeled("순차쓰기"), "read_iops": list.labeled("읽기IOPS"),
		"write_iops": list.labeled("쓰기IOPS"), "tbw": list.labeled("TBW"), "mtbf": list.labeled("MTBF"), "warranty": list.labeled("A/S기간"),
		"heatsink": list.oneOf("방열판 포함", "방열판 미포함"),
	}
}
