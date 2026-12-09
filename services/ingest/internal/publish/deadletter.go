package publish

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"sync"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
)

// FileDeadLetter appends undeliverable records to dir/deadletter-YYYYMMDD.jsonl, one JSON per line.
// They can be inspected, and re-sent by hand once the problem is fixed.
type FileDeadLetter struct {
	Dir string
	mu  sync.Mutex
	now func() time.Time
}

func NewFileDeadLetter(dir string) *FileDeadLetter {
	return &FileDeadLetter{Dir: dir, now: time.Now}
}

type deadLetterLine struct {
	FailedAt     time.Time       `json:"failed_at"`
	Reason       string          `json:"reason"`
	PartitionKey string          `json:"partition_key"`
	Data         json.RawMessage `json:"data"`
}

func (d *FileDeadLetter) Write(recs []model.Record, reason string) error {
	d.mu.Lock()
	defer d.mu.Unlock()
	if err := os.MkdirAll(d.Dir, 0o755); err != nil {
		return err
	}
	now := d.now().UTC()
	path := filepath.Join(d.Dir, "deadletter-"+now.Format("20060102")+".jsonl")
	f, err := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o644)
	if err != nil {
		return err
	}
	enc := json.NewEncoder(f)
	for _, r := range recs {
		if err := enc.Encode(deadLetterLine{FailedAt: now, Reason: reason, PartitionKey: r.PartitionKey, Data: r.Data}); err != nil {
			_ = f.Close() // already returning the write error
			return fmt.Errorf("write %s: %w", path, err)
		}
	}
	return f.Close()
}

// DeadLetterFiles lists dead-letter files waiting to be redriven, oldest first.
func DeadLetterFiles(dir string) ([]string, error) {
	return filepath.Glob(filepath.Join(dir, "deadletter-*.jsonl"))
}

// ReadDeadLetter loads the records from one dead-letter file.
func ReadDeadLetter(path string) ([]model.Record, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer func() { _ = f.Close() }() // read-only
	var recs []model.Record
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 1<<20), 16<<20)
	for sc.Scan() {
		var l deadLetterLine
		if err := json.Unmarshal(sc.Bytes(), &l); err != nil {
			return nil, fmt.Errorf("%s: %w", path, err)
		}
		recs = append(recs, model.Record{PartitionKey: l.PartitionKey, Data: l.Data})
	}
	return recs, sc.Err()
}
