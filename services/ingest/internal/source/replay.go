package source

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/cta"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/record"
)

// Replay plays recordings back through the same parsing as Live, Speed times faster than real life.
// Event times come from the recording (polled_at, predicted_at…), so a replay looks exactly like the
// original day to everything downstream.
type Replay struct {
	Dir   string
	Speed float64
	Log   *slog.Logger
	Now   func() time.Time
	Sleep func(context.Context, time.Duration) error // swapped out in tests
}

// MaxGap caps the wait between two lines, so a recording with an overnight hole doesn't stall.
const MaxGap = time.Minute

var errNoRecordings = errors.New("no recordings found")

func (r *Replay) Run(ctx context.Context, out chan<- Batch) error {
	files, err := record.Files(r.Dir)
	if err != nil {
		return err
	}
	if len(files) == 0 {
		return fmt.Errorf("%w in %s (run `make synth` to generate some)", errNoRecordings, r.Dir)
	}
	sleepFn := r.Sleep
	if sleepFn == nil {
		sleepFn = sleep
	}

	var prev time.Time
	lines := 0
	for _, f := range files {
		r.Log.Info("replaying", "file", f)
		skipped, err := record.ReadFile(f, func(l record.Line) error {
			if !prev.IsZero() {
				gap := min(l.FetchedAt.Sub(prev), MaxGap)
				if gap > 0 {
					if err := sleepFn(ctx, time.Duration(float64(gap)/r.Speed)); err != nil {
						return err
					}
				}
			}
			prev = l.FetchedAt
			lines++
			b, err := r.toBatch(l)
			if err != nil {
				r.Log.Warn("skipping unreadable recorded line", "err", err)
				return nil
			}
			return send(ctx, out, b)
		})
		if skipped > 0 {
			r.Log.Warn("skipped unreadable lines (e.g. cut short by a crash)", "file", f, "count", skipped)
		}
		if err != nil {
			if ctx.Err() != nil {
				return nil
			}
			return err
		}
	}
	r.Log.Info("replay finished", "files", len(files), "lines", lines)
	return nil
}

func (r *Replay) toBatch(l record.Line) (Batch, error) {
	var recs []model.Record
	var bad []error
	m := model.Meta{FetchedAt: l.FetchedAt, EmittedAt: r.Now(), Source: "replay"}
	switch l.Kind {
	case record.KindPositions:
		resp, err := cta.ParsePositions(l.Body)
		if err != nil {
			return Batch{}, err
		}
		recs, bad = model.PositionRecords(resp, m)
	case record.KindArrivals:
		resp, err := cta.ParseArrivals(l.Body)
		if err != nil {
			return Batch{}, err
		}
		recs, bad = model.PredictionRecords(resp, m)
	default:
		return Batch{}, fmt.Errorf("unknown kind %q", l.Kind)
	}
	return Batch{Kind: l.Kind, PolledAt: l.FetchedAt, Records: recs, Skipped: len(bad)}, nil
}
