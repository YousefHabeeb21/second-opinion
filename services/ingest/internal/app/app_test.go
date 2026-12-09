package app

import (
	"context"
	"io"
	"log/slog"
	"sync"
	"testing"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/publish"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/source"
)

// hangingPublisher acts like Kinesis being unreachable: each call waits until its deadline.
type hangingPublisher struct {
	mu        sync.Mutex
	deadlines []time.Time
}

func (h *hangingPublisher) Publish(ctx context.Context, recs []model.Record) (publish.Result, error) {
	d, _ := ctx.Deadline()
	h.mu.Lock()
	h.deadlines = append(h.deadlines, d)
	h.mu.Unlock()
	<-ctx.Done()
	return publish.Result{DeadLettered: len(recs)}, ctx.Err()
}

// fastPublisher always succeeds right away.
type fastPublisher struct{ calls int }

func (f *fastPublisher) Publish(_ context.Context, recs []model.Record) (publish.Result, error) {
	f.calls++
	return publish.Result{Sent: len(recs), Calls: 1}, nil
}

type memDLQ struct{ reasons []string }

func (m *memDLQ) Write(_ []model.Record, reason string) error {
	m.reasons = append(m.reasons, reason)
	return nil
}

func batches(n int) chan source.Batch {
	ch := make(chan source.Batch, n)
	for range n {
		ch <- source.Batch{Kind: "positions", PolledAt: time.Now(), Records: []model.Record{{PartitionKey: "Red:812", Data: []byte("{}")}}}
	}
	close(ch)
	return ch
}

var quiet = slog.New(slog.NewTextHandler(io.Discard, nil))

// The gap noted in the P1 walkthrough: shutdown must not hang on a stuck Kinesis.
func TestShutdownDrainIsCapped(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel() // already shutting down
	pub, dlq, st := &hangingPublisher{}, &memDLQ{}, &stats{}
	const drain = 100 * time.Millisecond

	start := time.Now()
	pump(ctx, batches(3), pub, dlq, st, drain, quiet)
	took := time.Since(start)

	if took > drain+500*time.Millisecond {
		t.Fatalf("shutdown took %v, want about %v", took, drain)
	}
	// Batch 1 gets one try, bounded by the drain deadline (not the normal 30 s).
	if len(pub.deadlines) != 1 || pub.deadlines[0].Sub(start) > drain+50*time.Millisecond {
		t.Fatalf("publish attempts/deadlines = %v", pub.deadlines)
	}
	// Batches 2 and 3 go straight to the dead-letter file once the drain time has run out.
	if len(dlq.reasons) != 2 || dlq.reasons[0] != "shutdown: drain time ran out" {
		t.Fatalf("dead-letter writes = %q", dlq.reasons)
	}
	if got := st.deadLettered.Load(); got != 3 {
		t.Fatalf("deadLettered = %d, want 3 (1 by publisher + 2 by drain cap)", got)
	}
}

func TestShutdownStillSendsWhatItCanInTime(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	pub, dlq, st := &fastPublisher{}, &memDLQ{}, &stats{}
	pump(ctx, batches(5), pub, dlq, st, time.Second, quiet)
	if pub.calls != 5 || len(dlq.reasons) != 0 || st.published.Load() != 5 {
		t.Fatalf("calls=%d dlq=%d published=%d, want 5/0/5", pub.calls, len(dlq.reasons), st.published.Load())
	}
}

func TestNormalRunUsesThePerBatchDeadline(t *testing.T) {
	pub := &hangingPublisher{}
	ctx := context.Background()
	ch := make(chan source.Batch, 1)
	ch <- source.Batch{Records: []model.Record{{PartitionKey: "k", Data: []byte("{}")}}}
	close(ch)
	// Not shutting down: the deadline should be the normal 30 s (deadlineRecorder returns at once).
	done := make(chan struct{})
	go func() {
		pump(ctx, ch, &deadlineRecorder{pub}, &memDLQ{}, &stats{}, time.Second, quiet)
		close(done)
	}()
	<-done
	if d := time.Until(pub.deadlines[0]); d < 25*time.Second {
		t.Fatalf("deadline %v from now, want about 30 s", d)
	}
}

// deadlineRecorder records the deadline then returns at once instead of waiting for it.
type deadlineRecorder struct{ h *hangingPublisher }

func (d *deadlineRecorder) Publish(ctx context.Context, recs []model.Record) (publish.Result, error) {
	dl, _ := ctx.Deadline()
	d.h.deadlines = append(d.h.deadlines, dl)
	return publish.Result{Sent: len(recs)}, nil
}
