package main

import (
	"encoding/csv"
	"errors"
	"os"
	"path/filepath"
	"slices"
	"strings"
)

// CSV 는 파이썬 csv 모듈이 쓰던 것과 같은 모양이다: BOM, CRLF, 필요할 때만 따옴표.

func readTable(path string) (header []string, rows [][]string, err error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, nil, err
	}
	r := csv.NewReader(strings.NewReader(strings.TrimPrefix(string(data), "\ufeff")))
	r.FieldsPerRecord = -1
	records, err := r.ReadAll()
	if err != nil || len(records) == 0 {
		return nil, nil, err
	}
	return records[0], records[1:], nil
}

func readCSV(path string) ([]fields, error) {
	header, records, err := readTable(path)
	rows := make([]fields, 0, len(records))
	for _, rec := range records {
		row := fields{}
		for i, name := range header {
			if i < len(rec) {
				row[name] = rec[i]
			}
		}
		rows = append(rows, row)
	}
	return rows, err
}

// 없는 파일은 빈 목록
func readIfExists(path string) ([]fields, error) {
	rows, err := readCSV(path)
	if errors.Is(err, os.ErrNotExist) {
		return nil, nil
	}
	return rows, err
}

func exists(path string) bool { _, err := os.Stat(path); return err == nil }

// 다 쓴 뒤에 이름을 바꾼다 — 도중에 꺼져도 기존 파일이 반쪽이 되지 않는다.
func writeFile(path, text string) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	if err := os.WriteFile(path+".tmp", []byte(text), 0o644); err != nil {
		return err
	}
	return os.Rename(path+".tmp", path)
}

func writeTable(path string, header []string, rows [][]string) error {
	var b strings.Builder
	b.WriteString("\ufeff")
	for _, row := range slices.Insert(slices.Clone(rows), 0, header) {
		for i, v := range row {
			if i > 0 {
				b.WriteByte(',')
			}
			if strings.ContainsAny(v, ",\"\r\n") {
				v = `"` + strings.ReplaceAll(v, `"`, `""`) + `"`
			}
			b.WriteString(v)
		}
		b.WriteString("\r\n")
	}
	return writeFile(path, b.String())
}

func writeCSV(path string, names []string, rows []fields) error {
	table := make([][]string, len(rows))
	for i, row := range rows {
		for _, name := range names {
			table[i] = append(table[i], row[name])
		}
	}
	return writeTable(path, names, table)
}

// 넣은 순서를 기억하는 표 (파이썬 dict 처럼: 값을 바꿔도 자리는 그대로)
type ordered[T any] struct {
	keys []string
	m    map[string]T
}

func newOrdered[T any]() *ordered[T] { return &ordered[T]{m: map[string]T{}} }

func (o *ordered[T]) set(key string, v T) {
	if _, ok := o.m[key]; !ok {
		o.keys = append(o.keys, key)
	}
	o.m[key] = v
}

func (o *ordered[T]) remove(key string) {
	if _, ok := o.m[key]; ok {
		delete(o.m, key)
		o.keys = slices.DeleteFunc(o.keys, func(k string) bool { return k == key })
	}
}

func (o *ordered[T]) values() []T {
	out := make([]T, len(o.keys))
	for i, k := range o.keys {
		out[i] = o.m[k]
	}
	return out
}
