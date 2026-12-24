package main

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

const danawaURL = "https://prod.danawa.com"

// 접속은 Go 기본 방식 그대로다 — 브라우저인 척하지 않는다. 다나와가 막으면(403) 돌아가지 않고 멈춘다.
var (
	baseURL   = env("DANAWA_BASE", danawaURL) // 시험에서는 저장한 응답을 주는 서버로 바꾼다
	elevenURL = env("ELEVEN_BASE", "https://www.11st.co.kr")
	kst       = time.FixedZone("KST", 9*3600)

	errBlocked = errors.New("Danawa refused access (HTTP 403)")
)

const tripAfter = 20 // 403 이 이만큼 이어지면 이번 실행에서는 더 요청하지 않는다

func env(name, fallback string) string {
	if v := os.Getenv(name); v != "" {
		return v
	}
	return fallback
}

func now() time.Time {
	if t, err := time.Parse(time.RFC3339, os.Getenv("DANAWA_NOW")); err == nil {
		return t.In(kst)
	}
	return time.Now().In(kst)
}

func stamp(t time.Time) string { return t.Format("2006-01-02T15:04:05-07:00") }

type statusError int

func (e statusError) Error() string { return fmt.Sprintf("HTTP %d", int(e)) }

type client struct {
	http  *http.Client
	ticks <-chan time.Time // 전체 요청 속도 제한 (재시도 포함)

	mu      sync.Mutex
	streak  int // 이어진 403 수
	refused int // 이번 실행의 403 수
}

func newClient(timeout time.Duration, rate float64) *client {
	return &client{http: &http.Client{Timeout: timeout}, ticks: time.Tick(time.Duration(float64(time.Second) / rate))}
}

func (c *client) blocked() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.streak >= tripAfter
}

func (c *client) sawRefusal() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.refused > 0
}

// 한 번 요청. fresh 면 새 연결로 (한 연결은 다나와의 같은 서버로 가므로, 이상한 페이지가 왔을 때 다시 받으려면 새 연결이 필요하다)
func (c *client) once(method, url string, body []byte, header http.Header, fresh bool) (string, http.Header, error) {
	if c.blocked() {
		return "", nil, errBlocked
	}
	<-c.ticks
	req, err := http.NewRequest(method, strings.Replace(url, danawaURL, baseURL, 1), bytes.NewReader(body))
	if err != nil {
		return "", nil, err
	}
	for k, v := range header {
		req.Header[k] = v
	}
	h := c.http
	if fresh {
		t := http.DefaultTransport.(*http.Transport).Clone()
		defer t.CloseIdleConnections()
		h = &http.Client{Timeout: c.http.Timeout, Transport: t}
	}
	resp, err := h.Do(req)
	if err != nil {
		return "", nil, err
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(resp.Body)
	if err != nil {
		return "", nil, err
	}
	c.mu.Lock()
	if resp.StatusCode == http.StatusForbidden {
		c.streak++
		c.refused++
	} else {
		c.streak = 0
	}
	c.mu.Unlock()
	switch {
	case resp.StatusCode == http.StatusForbidden:
		return "", nil, errBlocked
	case resp.StatusCode >= 400:
		return "", resp.Header, statusError(resp.StatusCode)
	}
	return string(data), resp.Header, nil
}

const requestRetries = 6

// 연결 오류와 429·5xx 는 간격을 늘려 가며 다시 시도한다 (Retry-After 가 있으면 그만큼 기다림).
func (c *client) request(method, url string, body []byte, header http.Header) (string, error) {
	for attempt := 0; ; attempt++ {
		text, reply, err := c.once(method, url, body, header, attempt > 0)
		var status statusError
		if err == nil || errors.Is(err, errBlocked) || attempt == requestRetries ||
			(errors.As(err, &status) && status != 429 && status < 500) {
			return text, err
		}
		wait := time.Second << attempt
		if s, e := strconv.Atoi(reply.Get("Retry-After")); e == nil {
			wait = time.Duration(s) * time.Second
		}
		time.Sleep(min(wait, time.Minute))
	}
}

func (c *client) get(url string) (string, error) { return c.request("GET", url, nil, nil) }

// 순서를 지키며 n 개를 workers 개씩 동시에
func parallel(n, workers int, do func(i int)) {
	jobs := make(chan int)
	var wg sync.WaitGroup
	for range workers {
		wg.Go(func() {
			for i := range jobs {
				do(i)
			}
		})
	}
	for i := range n {
		jobs <- i
	}
	close(jobs)
	wg.Wait()
}

// ---- 모양이 정해지지 않은 JSON

func decodeJSON(text string) (any, error) {
	d := json.NewDecoder(strings.NewReader(text))
	d.UseNumber()
	var v any
	err := d.Decode(&v)
	return v, err
}

func dig(v any, keys ...string) any {
	for _, k := range keys {
		m, _ := v.(map[string]any)
		v = m[k]
	}
	return v
}

func list(v any) []any { l, _ := v.([]any); return l }

// 파이썬의 str(v or "")
func str(v any) string {
	switch v := v.(type) {
	case string:
		return v
	case json.Number:
		if v.String() != "0" {
			return v.String()
		}
	}
	return ""
}

func integer(v any) (int, bool) {
	n, ok := v.(json.Number)
	if !ok {
		return 0, false
	}
	i, err := strconv.Atoi(n.String())
	return i, err == nil
}

func truthy(v any) bool {
	switch v := v.(type) {
	case nil:
		return false
	case bool:
		return v
	case string:
		return v != ""
	case json.Number:
		return v.String() != "0"
	}
	return true
}

func isDigits(s string) bool {
	return s != "" && strings.Trim(s, "0123456789") == ""
}

// 1234567 → 1,234,567
func comma(n int) string {
	s := strconv.Itoa(n)
	for i := len(s) - 3; i > 0; i -= 3 {
		s = s[:i] + "," + s[i:]
	}
	return s
}
