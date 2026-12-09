// Package source produces batches of Kinesis records, either by polling CTA (Live) or by playing
// back recordings (Replay). Both satisfy the Source interface, so the rest of ingest doesn't care
// which one is running.
package source

import (
	"context"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
)

// Batch is what one poll produced: everything in it goes to Kinesis together.
type Batch struct {
	Kind     string // record.KindPositions or record.KindArrivals
	PolledAt time.Time
	Records  []model.Record
	Skipped  int // items CTA sent that we couldn't read
}

// Source sends batches on out until ctx is cancelled or it runs out of data.
// The caller owns out; a Source never closes it.
type Source interface {
	Run(ctx context.Context, out chan<- Batch) error
}

// send delivers a batch. If there's room in the channel it always goes in, even while shutting down
// (data already fetched shouldn't be thrown away). Otherwise it waits, unless we're shutting down:
// a plain `out <- b` could block forever.
func send(ctx context.Context, out chan<- Batch, b Batch) error {
	select {
	case out <- b:
		return nil
	default:
	}
	select {
	case out <- b:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}
