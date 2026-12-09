package publish

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/kinesis"
	"github.com/aws/aws-sdk-go-v2/service/kinesis/types"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
)

// fakeKinesis rejects records according to a script, and remembers what it was sent.
type fakeKinesis struct {
	calls    [][]string                      // partition keys sent in each call
	reject   func(call int, key string) bool // true = this record fails on this call
	failCall func(call int) error            // non-nil = the whole call fails
	short    func(call int) bool             // true = return one result too few
}

func (f *fakeKinesis) PutRecords(_ context.Context, in *kinesis.PutRecordsInput, _ ...func(*kinesis.Options)) (*kinesis.PutRecordsOutput, error) {
	call := len(f.calls)
	var keys []string
	for _, e := range in.Records {
		keys = append(keys, aws.ToString(e.PartitionKey))
	}
	f.calls = append(f.calls, keys)
	if f.failCall != nil {
		if err := f.failCall(call); err != nil {
			return nil, err
		}
	}
	out := &kinesis.PutRecordsOutput{}
	for _, k := range keys {
		r := types.PutRecordsResultEntry{SequenceNumber: aws.String("1")}
		if f.reject != nil && f.reject(call, k) {
			r = types.PutRecordsResultEntry{ErrorCode: aws.String("ProvisionedThroughputExceededException"), ErrorMessage: aws.String("slow down")}
		}
		out.Records = append(out.Records, r)
	}
	if f.short != nil && f.short(call) {
		out.Records = out.Records[:len(out.Records)-1]
	}
	return out, nil
}

type memDLQ struct{ recs []model.Record }

func (m *memDLQ) Write(recs []model.Record, _ string) error {
	m.recs = append(m.recs, recs...)
	return nil
}

func recs(n int) []model.Record {
	var out []model.Record
	for i := 0; i < n; i++ {
		out = append(out, model.Record{PartitionKey: fmt.Sprintf("Red:%d", i), Data: []byte(`{}`)})
	}
	return out
}

func newTestPublisher(api PutRecordsAPI, dlq DeadLetter) *Publisher {
	p := New(api, "cta-events", dlq, slog.New(slog.NewTextHandler(io.Discard, nil)))
	p.Sleep = func(context.Context, time.Duration) error { return nil } // no real waiting in tests
	return p
}

func TestRetriesOnlyFailedRecords(t *testing.T) {
	// Call 0: records 1 and 3 fail. Call 1: everything succeeds.
	fk := &fakeKinesis{reject: func(call int, k string) bool { return call == 0 && (k == "Red:1" || k == "Red:3") }}
	dlq := &memDLQ{}
	res, err := newTestPublisher(fk, dlq).Publish(context.Background(), recs(5))
	if err != nil {
		t.Fatal(err)
	}
	if len(fk.calls) != 2 || strings.Join(fk.calls[1], ",") != "Red:1,Red:3" {
		t.Fatalf("second call should resend only the 2 failures, got %v", fk.calls)
	}
	if res.Sent != 5 || res.DeadLettered != 0 || len(dlq.recs) != 0 {
		t.Errorf("result %+v, dlq %d", res, len(dlq.recs))
	}
}

func TestGivesUpAfterFiveAttemptsAndDeadLetters(t *testing.T) {
	fk := &fakeKinesis{reject: func(_ int, k string) bool { return k == "Red:2" }} // always fails
	dlq := &memDLQ{}
	res, err := newTestPublisher(fk, dlq).Publish(context.Background(), recs(3))
	if err != nil {
		t.Fatal(err)
	}
	if len(fk.calls) != 5 {
		t.Errorf("want 5 attempts, got %d", len(fk.calls))
	}
	if res.Sent != 2 || res.DeadLettered != 1 || len(dlq.recs) != 1 || dlq.recs[0].PartitionKey != "Red:2" {
		t.Errorf("result %+v, dlq %+v", res, dlq.recs)
	}
}

func TestWholeCallFailureRetriesEverything(t *testing.T) {
	fk := &fakeKinesis{failCall: func(call int) error {
		if call < 2 {
			return errors.New("connection reset")
		}
		return nil
	}}
	res, err := newTestPublisher(fk, &memDLQ{}).Publish(context.Background(), recs(4))
	if err != nil || res.Sent != 4 || len(fk.calls) != 3 || len(fk.calls[2]) != 4 {
		t.Errorf("err=%v res=%+v calls=%v", err, res, fk.calls)
	}
}

func TestChunkRespectsLimits(t *testing.T) {
	if got := Chunk(recs(1201)); len(got) != 3 || len(got[0]) != 500 || len(got[2]) != 201 {
		t.Errorf("1201 records: got %d chunks", len(got))
	}
	big := []model.Record{{PartitionKey: "a", Data: bytes.Repeat([]byte("x"), 3<<20)}, {PartitionKey: "b", Data: bytes.Repeat([]byte("x"), 3<<20)}}
	if got := Chunk(big); len(got) != 2 {
		t.Errorf("two 3 MiB records must not share a 5 MiB call, got %d chunks", len(got))
	}
}

func TestBackoffStaysUnderCeiling(t *testing.T) {
	p := newTestPublisher(&fakeKinesis{}, &memDLQ{})
	for attempt := 1; attempt <= 10; attempt++ {
		ceiling := min(p.BaseDelay<<attempt, p.MaxDelay)
		for i := 0; i < 50; i++ {
			if d := p.backoff(attempt); d < 0 || d > ceiling {
				t.Fatalf("attempt %d: %v outside [0, %v]", attempt, d, ceiling)
			}
		}
	}
}

func TestFileDeadLetterAppendsJSONLines(t *testing.T) {
	dir := t.TempDir()
	d := NewFileDeadLetter(dir)
	d.now = func() time.Time { return time.Date(2026, 12, 8, 12, 0, 0, 0, time.UTC) }
	if err := d.Write(recs(2), "test"); err != nil {
		t.Fatal(err)
	}
	b, err := os.ReadFile(filepath.Join(dir, "deadletter-20261208.jsonl"))
	if err != nil {
		t.Fatal(err)
	}
	if n := bytes.Count(b, []byte("\n")); n != 2 || !bytes.Contains(b, []byte(`"data":{}`)) {
		t.Errorf("unexpected file:\n%s", b)
	}
}

func TestShortResponseIsTreatedAsFailedCall(t *testing.T) {
	// Call 0 answers with 2 results for 3 records: we can't tell which one got lost, so resend all 3.
	fk := &fakeKinesis{short: func(call int) bool { return call == 0 }}
	res, err := newTestPublisher(fk, &memDLQ{}).Publish(context.Background(), recs(3))
	if err != nil {
		t.Fatal(err)
	}
	if len(fk.calls) != 2 || len(fk.calls[1]) != 3 || res.Sent != 3 {
		t.Errorf("want a full resend, got calls=%v res=%+v", fk.calls, res)
	}
}

type failingDLQ struct{}

func (failingDLQ) Write([]model.Record, string) error { return errors.New("disk full") }

func TestDeadLetterFailureDoesNotStopOtherChunks(t *testing.T) {
	// 600 records = 2 chunks; Red:0 (first chunk) always fails, and so does its dead-letter write.
	fk := &fakeKinesis{reject: func(_ int, k string) bool { return k == "Red:0" }}
	res, err := newTestPublisher(fk, failingDLQ{}).Publish(context.Background(), recs(600))
	if err == nil {
		t.Fatal("want the dead-letter error reported")
	}
	if res.Sent != 599 {
		t.Errorf("the second chunk should still be sent: %+v", res)
	}
}

func TestDeadLetterRoundTrip(t *testing.T) {
	dir := t.TempDir()
	d := NewFileDeadLetter(dir)
	if err := d.Write(recs(3), "test"); err != nil {
		t.Fatal(err)
	}
	files, err := DeadLetterFiles(dir)
	if err != nil || len(files) != 1 {
		t.Fatalf("files=%v err=%v", files, err)
	}
	got, err := ReadDeadLetter(files[0])
	if err != nil || len(got) != 3 || got[2].PartitionKey != "Red:2" || string(got[0].Data) != "{}" {
		t.Errorf("got %+v err=%v", got, err)
	}
}
