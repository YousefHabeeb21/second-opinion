package source

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/budget"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/record"
)

var quiet = slog.New(slog.NewTextHandler(io.Discard, nil))

const posBody = `{"ctatt":{"tmst":"2026-12-08T17:05:30","errCd":"0","route":[{"@name":"red","train":[
 {"rn":"812","trDr":"1","nextStaId":"41400","prdt":"2026-12-08T17:05:10","arrT":"2026-12-08T17:06:10"}]}]}}`

func etaBody(stations []string) string {
	var etas []string
	for _, s := range stations {
		etas = append(etas, `{"staId":"`+s+`","rn":"812","rt":"Red","prdt":"2026-12-08T17:05:10","arrT":"2026-12-08T17:09:10"}`)
	}
	return `{"ctatt":{"tmst":"2026-12-08T17:05:30","errCd":"0","eta":[` + strings.Join(etas, ",") + `]}}`
}

type fakeCTA struct {
	mu            sync.Mutex
	arrivalGroups [][]string
	positionsBody string
}

func (f *fakeCTA) Positions(context.Context, []string) ([]byte, error) {
	return []byte(f.positionsBody), nil
}

func (f *fakeCTA) Arrivals(_ context.Context, ids []string) ([]byte, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.arrivalGroups = append(f.arrivalGroups, ids)
	return []byte(etaBody(ids)), nil
}

// memRecorder is written by both polling loops at once, so it needs a lock (like the real record.Writer).
type memRecorder struct {
	mu    sync.Mutex
	lines []record.Line
}

func (m *memRecorder) Write(l record.Line) error {
	m.mu.Lock()
	defer m.mu.Unlock()
	m.lines = append(m.lines, l)
	return nil
}

func newLive(api CTAAPI, stations []string, limit int) (*Live, *memRecorder) {
	rec := &memRecorder{}
	return &Live{
		CTA: api, Budget: budget.NewGuard(limit, model.Chicago, time.Now), Recorder: rec, Log: quiet,
		Routes: []string{"Red"}, Stations: stations,
		PositionsEvery: time.Hour, ArrivalsEvery: time.Hour, Now: time.Now,
	}, rec
}

// runOnce starts Live, collects the batches from its first immediate polls, then stops it.
func runOnce(t *testing.T, l *Live) ([]Batch, error) {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	out := make(chan Batch, 10)
	errCh := make(chan error, 1)
	go func() { errCh <- l.Run(ctx, out) }() // a goroutine: Run happens concurrently with this test
	time.Sleep(100 * time.Millisecond)
	cancel()
	err := <-errCh
	close(out)
	var batches []Batch
	for b := range out {
		batches = append(batches, b)
	}
	return batches, err
}

func TestLiveBatchesStationsFourPerCall(t *testing.T) {
	stations := []string{"40380", "41400", "41220", "41320", "40170", "41660"}
	fc := &fakeCTA{positionsBody: posBody}
	l, rec := newLive(fc, stations, 100000)
	batches, err := runOnce(t, l)
	if err != nil {
		t.Fatal(err)
	}
	if len(fc.arrivalGroups) != 2 || len(fc.arrivalGroups[0]) != 4 || len(fc.arrivalGroups[1]) != 2 {
		t.Fatalf("want groups of 4+2, got %v", fc.arrivalGroups)
	}
	// The two loops run concurrently, so the batches can come in either order.
	byKind := map[string]Batch{}
	for _, b := range batches {
		byKind[b.Kind] = b
	}
	if len(batches) != 2 || len(byKind[record.KindPositions].Records) != 1 || len(byKind[record.KindArrivals].Records) != 6 {
		t.Fatalf("want a positions batch and one arrivals batch of 6, got %+v", batches)
	}
	if len(rec.lines) != 3 { // 1 positions + 2 arrivals responses recorded raw
		t.Errorf("recorded %d lines, want 3", len(rec.lines))
	}
	if _, calls, _ := l.Budget.Snapshot(); calls != 3 {
		t.Errorf("budget counted %d calls, want 3", calls)
	}
}

func TestLiveSkipsWhenBudgetGone(t *testing.T) {
	fc := &fakeCTA{positionsBody: posBody}
	l, _ := newLive(fc, []string{"40380"}, 100000)
	l.Budget.Exhaust()
	batches, err := runOnce(t, l)
	if err != nil || len(batches) != 0 || len(fc.arrivalGroups) != 0 {
		t.Errorf("no calls should be made: err=%v batches=%d calls=%d", err, len(batches), len(fc.arrivalGroups))
	}
}

func TestLiveStopsOnInvalidKeyAndPausesOnLimit(t *testing.T) {
	fc := &fakeCTA{positionsBody: `{"ctatt":{"errCd":"101","errNm":"Invalid API key"}}`}
	l, _ := newLive(fc, nil, 100000)
	if _, err := runOnce(t, l); !errors.Is(err, ErrInvalidKey) {
		t.Errorf("want ErrInvalidKey, got %v", err)
	}

	fc = &fakeCTA{positionsBody: `{"ctatt":{"errCd":"102","errNm":"limit"}}`}
	l, _ = newLive(fc, nil, 100000)
	if _, err := runOnce(t, l); err != nil {
		t.Fatalf("limit hit should pause, not stop: %v", err)
	}
	if _, calls, limit := l.Budget.Snapshot(); calls != limit {
		t.Errorf("budget should be exhausted, got %d/%d", calls, limit)
	}
}

func TestReplayPlaysInOrderAtSpeed(t *testing.T) {
	dir := t.TempDir()
	w, _ := record.NewWriter(dir)
	t0 := time.Date(2026, 12, 8, 23, 5, 30, 0, time.UTC)
	_ = w.Write(record.Line{Kind: record.KindPositions, FetchedAt: t0, Body: json.RawMessage(posBody)})
	_ = w.Write(record.Line{Kind: record.KindArrivals, FetchedAt: t0.Add(20 * time.Second), Body: json.RawMessage(etaBody([]string{"40380"}))})
	_ = w.Write(record.Line{Kind: record.KindPositions, FetchedAt: t0.Add(2 * time.Hour), Body: json.RawMessage(posBody)})
	_ = w.Close()

	var waits []time.Duration
	r := &Replay{Dir: dir, Speed: 10, Log: quiet, Now: time.Now,
		Sleep: func(_ context.Context, d time.Duration) error { waits = append(waits, d); return nil }}
	out := make(chan Batch, 10)
	if err := r.Run(context.Background(), out); err != nil {
		t.Fatal(err)
	}
	close(out)
	var kinds []string
	for b := range out {
		kinds = append(kinds, b.Kind)
	}
	if strings.Join(kinds, ",") != "positions,arrivals,positions" {
		t.Errorf("order: %v", kinds)
	}
	// 20 s at 10x = 2 s; a 2 h hole is capped at 1 min, so 6 s at 10x.
	if len(waits) != 2 || waits[0] != 2*time.Second || waits[1] != 6*time.Second {
		t.Errorf("waits: %v", waits)
	}
}

func TestReplayWithoutRecordingsSaysWhatToDo(t *testing.T) {
	r := &Replay{Dir: t.TempDir(), Speed: 1, Log: quiet, Now: time.Now}
	err := r.Run(context.Background(), make(chan Batch))
	if !errors.Is(err, errNoRecordings) || !strings.Contains(err.Error(), "make synth") {
		t.Errorf("got %v", err)
	}
}

type slowArrivalsCTA struct {
	mu        sync.Mutex
	positions int
}

func (f *slowArrivalsCTA) Positions(context.Context, []string) ([]byte, error) {
	f.mu.Lock()
	f.positions++
	f.mu.Unlock()
	return []byte(posBody), nil
}

func (f *slowArrivalsCTA) Arrivals(ctx context.Context, ids []string) ([]byte, error) {
	select { // CTA is having a bad day: every arrivals call hangs for a second
	case <-time.After(time.Second):
	case <-ctx.Done():
	}
	return []byte(etaBody(ids)), nil
}

func TestSlowArrivalsDoNotDelayPositions(t *testing.T) {
	fc := &slowArrivalsCTA{}
	l, _ := newLive(fc, []string{"40380", "41400", "41220", "41320", "40170"}, 100000)
	l.PositionsEvery = 50 * time.Millisecond
	ctx, cancel := context.WithTimeout(context.Background(), 600*time.Millisecond)
	defer cancel()
	out := make(chan Batch, 100)
	if err := l.Run(ctx, out); err != nil {
		t.Fatal(err)
	}
	fc.mu.Lock()
	defer fc.mu.Unlock()
	// 600 ms / 50 ms = ~12 polls. If arrivals blocked positions, we'd see 1.
	if fc.positions < 8 {
		t.Errorf("positions were starved by slow arrivals: only %d polls", fc.positions)
	}
}

func TestEventsCarryTheirSource(t *testing.T) {
	fc := &fakeCTA{positionsBody: posBody}
	l, _ := newLive(fc, nil, 100000)
	batches, _ := runOnce(t, l)
	var ev model.TrainPosition
	if len(batches) == 0 {
		t.Fatal("no batches")
	}
	if err := json.Unmarshal(batches[0].Records[0].Data, &ev); err != nil || ev.Source != "live" {
		t.Errorf("want source=live, got %q (%v)", ev.Source, err)
	}
}
