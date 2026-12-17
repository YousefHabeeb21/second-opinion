// Package publish sends records to Kinesis.
//
// One PutRecords call carries up to 500 records. Kinesis can accept some records and reject others
// (e.g. a shard is briefly over its limit), so after each call we resend only the rejected ones,
// waiting longer each time (exponential backoff with jitter). After 5 attempts, what's left goes to
// a local dead-letter file instead of being lost silently.
package publish

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"math/rand/v2"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/kinesis"
	"github.com/aws/aws-sdk-go-v2/service/kinesis/types"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
)

const (
	MaxRecordsPerCall = 500
	MaxBytesPerCall   = 5 << 20 // 5 MiB
)

// PutRecordsAPI is the one Kinesis method we use. The real client has it, and so does the fake in
// the tests: an interface is satisfied by any type that has the methods, no "implements" keyword.
type PutRecordsAPI interface {
	PutRecords(ctx context.Context, in *kinesis.PutRecordsInput, opts ...func(*kinesis.Options)) (*kinesis.PutRecordsOutput, error)
}

// DeadLetter stores records that could not be delivered.
type DeadLetter interface {
	Write(recs []model.Record, reason string) error
}

// Publisher sends records to one stream.
type Publisher struct {
	API         PutRecordsAPI
	Stream      string
	DLQ         DeadLetter
	Log         *slog.Logger
	MaxAttempts int
	BaseDelay   time.Duration
	MaxDelay    time.Duration
	Sleep       func(context.Context, time.Duration) error // swapped out in tests
}

// New returns a Publisher with the docs/design.md C6.1 retry policy.
func New(api PutRecordsAPI, stream string, dlq DeadLetter, log *slog.Logger) *Publisher {
	return &Publisher{
		API: api, Stream: stream, DLQ: dlq, Log: log,
		MaxAttempts: 5, BaseDelay: 100 * time.Millisecond, MaxDelay: 5 * time.Second, Sleep: sleepCtx,
	}
}

// Result counts what happened to one Publish call.
type Result struct {
	Sent, DeadLettered, Calls int
}

// Publish sends all records, in chunks that fit one PutRecords call each.
func (p *Publisher) Publish(ctx context.Context, recs []model.Record) (Result, error) {
	var total Result
	var errs []error
	for _, chunk := range Chunk(recs) {
		r, err := p.sendChunk(ctx, chunk)
		total.Sent += r.Sent
		total.DeadLettered += r.DeadLettered
		total.Calls += r.Calls
		errs = append(errs, err) // keep going: one chunk's trouble shouldn't stop the others
	}
	return total, errors.Join(errs...)
}

func (p *Publisher) sendChunk(ctx context.Context, pending []model.Record) (Result, error) {
	var res Result
	lastErr := "unknown"
	for attempt := 0; attempt < p.MaxAttempts && len(pending) > 0; attempt++ {
		if attempt > 0 {
			if err := p.Sleep(ctx, p.backoff(attempt)); err != nil {
				break // shutting down: dead-letter what's left below
			}
		}
		res.Calls++
		out, err := p.API.PutRecords(ctx, &kinesis.PutRecordsInput{
			StreamName: aws.String(p.Stream),
			Records:    toEntries(pending),
		})
		if err == nil && len(out.Records) != len(pending) {
			// Kinesis promises one result per record, in order. If not, we can't tell which records
			// made it, so treat the call as failed (a resend may duplicate; event_id dedupe handles that).
			err = fmt.Errorf("PutRecords returned %d results for %d records", len(out.Records), len(pending))
		}
		if err != nil {
			// The whole call failed (network, throttling of the call itself): retry everything.
			lastErr = err.Error()
			p.Log.Warn("PutRecords failed", "attempt", attempt+1, "records", len(pending), "err", err)
			continue
		}
		// Results come back in the same order as the records we sent.
		var failed []model.Record
		for i, r := range out.Records {
			if r.ErrorCode != nil {
				failed = append(failed, pending[i])
				lastErr = aws.ToString(r.ErrorCode) + ": " + aws.ToString(r.ErrorMessage)
			}
		}
		res.Sent += len(pending) - len(failed)
		if len(failed) > 0 {
			p.Log.Warn("PutRecords partly failed, retrying the failed records", "attempt", attempt+1,
				"failed", len(failed), "of", len(pending), "last_error", lastErr)
		}
		pending = failed
	}

	if len(pending) > 0 {
		res.DeadLettered = len(pending)
		reason := fmt.Sprintf("gave up after %d attempts: %s", res.Calls, lastErr)
		p.Log.Error("records dead-lettered", "count", len(pending), "reason", reason)
		if err := p.DLQ.Write(pending, reason); err != nil {
			return res, fmt.Errorf("dead-letter write failed, %d records lost: %w", len(pending), err)
		}
	}
	return res, nil
}

// backoff is "full jitter": a random wait between 0 and min(MaxDelay, BaseDelay*2^attempt).
// The randomness stops many clients from retrying in lockstep.
func (p *Publisher) backoff(attempt int) time.Duration {
	ceiling := min(p.BaseDelay<<attempt, p.MaxDelay)
	return time.Duration(rand.Int64N(int64(ceiling) + 1))
}

// Chunk splits records into groups that respect PutRecords' limits (500 records, 5 MiB).
func Chunk(recs []model.Record) [][]model.Record {
	var chunks [][]model.Record
	var cur []model.Record
	size := 0
	for _, r := range recs {
		n := len(r.Data) + len(r.PartitionKey)
		if len(cur) > 0 && (len(cur) == MaxRecordsPerCall || size+n > MaxBytesPerCall) {
			chunks = append(chunks, cur)
			cur, size = nil, 0
		}
		cur = append(cur, r)
		size += n
	}
	if len(cur) > 0 {
		chunks = append(chunks, cur)
	}
	return chunks
}

func toEntries(recs []model.Record) []types.PutRecordsRequestEntry {
	out := make([]types.PutRecordsRequestEntry, len(recs))
	for i, r := range recs {
		out[i] = types.PutRecordsRequestEntry{Data: r.Data, PartitionKey: aws.String(r.PartitionKey)}
	}
	return out
}

func sleepCtx(ctx context.Context, d time.Duration) error {
	t := time.NewTimer(d)
	defer t.Stop()
	// select waits for whichever happens first: the timer, or the context being cancelled.
	select {
	case <-t.C:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}
