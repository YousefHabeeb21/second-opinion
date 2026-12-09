// Package record saves raw CTA responses to disk and reads them back for replay.
//
// Format: gzip-compressed JSON Lines, one file per UTC hour (cta-YYYYMMDD-HH.jsonl.gz). Each line is
// {"kind":"positions"|"arrivals","fetched_at":"...","body":{...the CTA response, untouched...}}.
// The synthetic generator writes the same format, so replay can't tell the two apart.
package record

import (
	"bufio"
	"compress/gzip"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"sort"
	"sync"
	"time"
)

const (
	KindPositions = "positions"
	KindArrivals  = "arrivals"
)

// Line is one recorded response.
type Line struct {
	Kind      string          `json:"kind"`
	FetchedAt time.Time       `json:"fetched_at"`
	Body      json.RawMessage `json:"body"`
}

// Writer appends Lines, starting a new file every UTC hour.
type Writer struct {
	Prefix string // file name prefix: "cta" for real recordings, "synth" for generated ones
	dir    string
	mu     sync.Mutex
	hour   string
	f      *os.File
	gz     *gzip.Writer
}

func NewWriter(dir string) (*Writer, error) {
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return nil, err
	}
	return &Writer{Prefix: "cta", dir: dir}, nil
}

// Write appends one line. The gzip stream is flushed each time, so a crash loses at most one line.
func (w *Writer) Write(l Line) error {
	w.mu.Lock()
	defer w.mu.Unlock()
	hour := l.FetchedAt.UTC().Format("20060102-15")
	if hour != w.hour {
		if err := w.closeLocked(); err != nil {
			return err
		}
		// A file for this hour may exist from before a restart: name the new one uniquely.
		name := fmt.Sprintf("%s-%s-%d.jsonl.gz", w.Prefix, hour, time.Now().UnixNano())
		f, err := os.Create(filepath.Join(w.dir, name))
		if err != nil {
			return err
		}
		w.f, w.gz, w.hour = f, gzip.NewWriter(f), hour
	}
	b, err := json.Marshal(l)
	if err != nil {
		return err
	}
	if _, err := w.gz.Write(append(b, '\n')); err != nil {
		return err
	}
	return w.gz.Flush()
}

func (w *Writer) Close() error {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.closeLocked()
}

func (w *Writer) closeLocked() error {
	if w.gz == nil {
		return nil
	}
	err := errors.Join(w.gz.Close(), w.f.Close())
	w.gz, w.f, w.hour = nil, nil, ""
	return err
}

// Files lists recordings in dir in time order (the names sort by time).
func Files(dir string) ([]string, error) {
	files, err := filepath.Glob(filepath.Join(dir, "*.jsonl.gz"))
	sort.Strings(files)
	return files, err
}

// ReadFile calls fn for every line in one recording and returns how many lines it had to skip.
// A crash can leave a file cut short (no gzip footer) or with a half-written last line: both are
// read up to the last complete line instead of failing the whole replay.
func ReadFile(path string, fn func(Line) error) (skipped int, err error) {
	f, err := os.Open(path)
	if err != nil {
		return 0, err
	}
	defer func() { _ = f.Close() }() // read-only
	gz, err := gzip.NewReader(f)
	if err != nil {
		return 0, fmt.Errorf("%s: %w", path, err)
	}
	sc := bufio.NewScanner(gz)
	sc.Buffer(make([]byte, 1<<20), 64<<20) // positions bodies can be large
	for sc.Scan() {
		var l Line
		if err := json.Unmarshal(sc.Bytes(), &l); err != nil {
			skipped++
			continue
		}
		if err := fn(l); err != nil {
			return skipped, err
		}
	}
	if err := sc.Err(); err != nil && !errors.Is(err, io.ErrUnexpectedEOF) {
		return skipped, fmt.Errorf("%s: %w", path, err)
	}
	return skipped, nil
}
