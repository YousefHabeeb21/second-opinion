package record

import (
	"compress/gzip"
	"encoding/json"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestWriteThenReadAcrossHours(t *testing.T) {
	dir := t.TempDir()
	w, err := NewWriter(dir)
	if err != nil {
		t.Fatal(err)
	}
	start := time.Date(2026, 12, 8, 13, 59, 30, 0, time.UTC)
	for i := 0; i < 4; i++ { // 13:59:30, 13:59:45, 14:00:00, 14:00:15 -> two files
		l := Line{Kind: KindPositions, FetchedAt: start.Add(time.Duration(i) * 15 * time.Second), Body: json.RawMessage(`{"n":` + string(rune('0'+i)) + `}`)}
		if err := w.Write(l); err != nil {
			t.Fatal(err)
		}
	}
	if err := w.Close(); err != nil {
		t.Fatal(err)
	}

	files, _ := Files(dir)
	if len(files) != 2 {
		t.Fatalf("want 2 hourly files, got %v", files)
	}
	var got []string
	for _, f := range files {
		if _, err := ReadFile(f, func(l Line) error { got = append(got, string(l.Body)); return nil }); err != nil {
			t.Fatal(err)
		}
	}
	if len(got) != 4 || got[0] != `{"n":0}` || got[3] != `{"n":3}` {
		t.Errorf("lines out of order or missing: %v", got)
	}
}

func TestReadsFileCutShortByCrash(t *testing.T) {
	dir := t.TempDir()
	w, _ := NewWriter(dir)
	now := time.Date(2026, 12, 8, 13, 0, 0, 0, time.UTC)
	_ = w.Write(Line{Kind: KindArrivals, FetchedAt: now, Body: json.RawMessage(`{}`)})
	// Simulate a crash: the gzip footer is never written (no Close).
	files, _ := Files(dir)
	_ = w.f.Close()
	b, _ := os.ReadFile(files[0])
	if len(b) == 0 {
		t.Fatal("nothing flushed")
	}
	n := 0
	if _, err := ReadFile(files[0], func(Line) error { n++; return nil }); err != nil {
		t.Fatalf("truncated file should still read: %v", err)
	}
	if n != 1 {
		t.Errorf("want 1 line, got %d", n)
	}
}

func TestSkipsHalfWrittenLine(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "cta-20261208-13-1.jsonl.gz")
	f, _ := os.Create(path)
	gz := gzip.NewWriter(f)
	_, _ = gz.Write([]byte(`{"kind":"positions","fetched_at":"2026-12-08T13:00:00Z","body":{}}` + "\n"))
	_, _ = gz.Write([]byte(`{"kind":"positions","fetched_at":"2026-12-08T13:00:15Z","bo`)) // crash mid-line
	_ = gz.Flush()
	_ = f.Close()

	n := 0
	skipped, err := ReadFile(path, func(Line) error { n++; return nil })
	if err != nil || n != 1 || skipped != 1 {
		t.Errorf("want 1 line read and 1 skipped, got n=%d skipped=%d err=%v", n, skipped, err)
	}
}
