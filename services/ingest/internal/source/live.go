package source

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"sync"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/budget"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/cta"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/record"
)

// CTAAPI is the part of cta.Client that Live uses (an interface, so tests can fake CTA).
type CTAAPI interface {
	Positions(ctx context.Context, routes []string) ([]byte, error)
	Arrivals(ctx context.Context, stationIDs []string) ([]byte, error)
}

// Recorder saves raw responses. nil means recording is off.
type Recorder interface {
	Write(record.Line) error
}

// Live polls CTA on two clocks: positions every PositionsEvery, arrivals every ArrivalsEvery.
type Live struct {
	CTA            CTAAPI
	Budget         *budget.Guard
	Recorder       Recorder
	Log            *slog.Logger
	Routes         []string
	Stations       []string
	PositionsEvery time.Duration
	ArrivalsEvery  time.Duration
	CallGap        time.Duration // pause between the arrivals calls of one tick, to be gentle with CTA
	Now            func() time.Time
}

// ErrInvalidKey stops ingest: retrying with a bad key would only burn the budget.
var ErrInvalidKey = errors.New("CTA rejected the API key (error 101)")

// Run polls until ctx ends or CTA rejects the key.
//
// Positions and arrivals each get their own goroutine. Arrival-time accuracy depends on positions
// arriving every 15 s (docs/design.md C4: ±7.5 s), so a slow arrivals poll (5 calls, 10 s timeout each)
// must never delay a positions poll.
func (l *Live) Run(ctx context.Context, out chan<- Batch) error {
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()

	var (
		wg       sync.WaitGroup
		once     sync.Once
		firstErr error
	)
	loop := func(every time.Duration, poll func(context.Context, chan<- Batch) error) {
		defer wg.Done()
		t := time.NewTicker(every)
		defer t.Stop()
		for {
			if err := poll(ctx, out); err != nil && ctx.Err() == nil {
				// A fatal error in one loop stops the other one too.
				once.Do(func() { firstErr = err; cancel() })
				return
			}
			select {
			case <-ctx.Done():
				return
			case <-t.C:
			}
		}
	}
	wg.Add(2)
	go loop(l.PositionsEvery, l.pollPositions)
	go loop(l.ArrivalsEvery, l.pollArrivals)
	wg.Wait() // both loops have returned, so reading firstErr is safe
	return firstErr
}

func (l *Live) meta(fetchedAt time.Time) model.Meta {
	return model.Meta{FetchedAt: fetchedAt, EmittedAt: l.Now(), Source: "live"}
}

func (l *Live) pollPositions(ctx context.Context, out chan<- Batch) error {
	body, fetchedAt, ok := l.call(ctx, record.KindPositions, func() ([]byte, error) { return l.CTA.Positions(ctx, l.Routes) })
	if !ok {
		return nil
	}
	resp, err := cta.ParsePositions(body)
	if err != nil {
		return l.handleAPIError(err)
	}
	recs, bad := model.PositionRecords(resp, l.meta(fetchedAt))
	l.logSkipped(record.KindPositions, bad)
	return send(ctx, out, Batch{Kind: record.KindPositions, PolledAt: fetchedAt, Records: recs, Skipped: len(bad)})
}

// pollArrivals asks for the scored stations 4 at a time and sends them as one batch.
func (l *Live) pollArrivals(ctx context.Context, out chan<- Batch) error {
	if len(l.Stations) == 0 {
		return nil
	}
	b := Batch{Kind: record.KindArrivals, PolledAt: l.Now()}
	for i := 0; i < len(l.Stations); i += budget.StationsPerArrivalsCall {
		if i > 0 && l.CallGap > 0 {
			if sleep(ctx, l.CallGap) != nil {
				break // shutting down: still send what we already have
			}
		}
		group := l.Stations[i:min(i+budget.StationsPerArrivalsCall, len(l.Stations))]
		body, fetchedAt, ok := l.call(ctx, record.KindArrivals, func() ([]byte, error) { return l.CTA.Arrivals(ctx, group) })
		if !ok {
			continue
		}
		resp, err := cta.ParseArrivals(body)
		if err != nil {
			if err := l.handleAPIError(err); err != nil {
				return err
			}
			continue
		}
		recs, bad := model.PredictionRecords(resp, l.meta(fetchedAt))
		l.logSkipped(record.KindArrivals, bad)
		b.Records = append(b.Records, recs...)
		b.Skipped += len(bad)
	}
	if len(b.Records) == 0 {
		return nil
	}
	return send(ctx, out, b)
}

// call spends one call from the budget, makes it, and records the raw body.
// ok=false means "skip this one": shutting down, no budget left, or a failure that's already logged.
func (l *Live) call(ctx context.Context, kind string, fn func() ([]byte, error)) (body []byte, fetchedAt time.Time, ok bool) {
	if ctx.Err() != nil {
		return nil, time.Time{}, false // shutting down: don't spend budget
	}
	if !l.Budget.Take(1) {
		day, calls, limit := l.Budget.Snapshot()
		l.Log.Warn("daily CTA budget reached, skipping poll until midnight Chicago", "kind", kind, "day", day, "calls", calls, "limit", limit)
		return nil, time.Time{}, false
	}
	body, err := fn()
	fetchedAt = l.Now()
	if err != nil {
		if ctx.Err() == nil {
			l.Log.Warn("CTA call failed, will try again next tick", "kind", kind, "err", err)
		}
		return nil, time.Time{}, false
	}
	if l.Recorder != nil {
		if err := l.Recorder.Write(record.Line{Kind: kind, FetchedAt: fetchedAt.UTC(), Body: body}); err != nil {
			l.Log.Error("recording failed", "err", err)
		}
	}
	return body, fetchedAt, true
}

// handleAPIError decides what a CTA error means: stop, pause for the day, or skip this poll.
func (l *Live) handleAPIError(err error) error {
	var apiErr *cta.APIError
	if errors.As(err, &apiErr) {
		switch apiErr.Code {
		case cta.ErrInvalidKey:
			return ErrInvalidKey
		case cta.ErrDailyLimitHit:
			l.Budget.Exhaust()
			l.Log.Error("CTA says the daily limit is used up; pausing until midnight Chicago", "err", err)
			return nil
		}
	}
	l.Log.Warn("unreadable CTA response, skipping", "err", err)
	return nil
}

func (l *Live) logSkipped(kind string, errs []error) {
	if len(errs) > 0 {
		l.Log.Warn("skipped unreadable items", "kind", kind, "count", len(errs), "first", fmt.Sprint(errs[0]))
	}
}

func sleep(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-t.C:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}
