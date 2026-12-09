// Package app wires the ingest service together:
//
//	source (live CTA or replay) ──batches──► channel ──► publisher ──► Kinesis
//	                                                         └─ failures ─► dead-letter file
//	heartbeat ──every 60 s──► DynamoDB pipeline_status      /healthz on HEALTH_PORT
package app

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"strconv"
	"sync/atomic"
	"time"

	awsconfig "github.com/aws/aws-sdk-go-v2/config"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	"github.com/aws/aws-sdk-go-v2/service/kinesis"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/budget"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/config"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/cta"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/heartbeat"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/publish"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/record"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/source"
)

const (
	Component       = "ingest"        // heartbeat row for live polling (it also stores today's call count)
	ReplayComponent = "ingest-replay" // separate row, so a replay never overwrites the live one
	HeartbeatEvery  = 60 * time.Second
	CTATimeout      = 10 * time.Second
	// DrainTimeout caps how long shutdown spends sending batches already polled. Whatever is left
	// after that is dead-lettered, before Docker's stop_grace_period (30 s) runs out and kills us.
	DrainTimeout = 15 * time.Second
)

// stats is shared between the publish loop, the heartbeat and /healthz, which run on different
// goroutines. atomic types make each read/write safe without a lock.
type stats struct {
	lastPoll     atomic.Int64 // unix nanoseconds
	lastPublish  atomic.Int64
	published    atomic.Int64
	deadLettered atomic.Int64
	skipped      atomic.Int64
}

// Run starts ingest and blocks until ctx is cancelled (Ctrl-C / docker stop) or the source ends.
func Run(ctx context.Context, cfg config.Config, log *slog.Logger) error {
	// The SDK finds region, credentials and AWS_ENDPOINT_URL by itself: Floci in dev, real AWS otherwise.
	awsCfg, err := awsconfig.LoadDefaultConfig(ctx, awsconfig.WithRegion(cfg.AWSRegion))
	if err != nil {
		return fmt.Errorf("load AWS config: %w", err)
	}
	status := heartbeat.Store{API: dynamodb.NewFromConfig(awsCfg), Table: cfg.StatusTable}
	guard := budget.NewGuard(cfg.DailyCallLimit, model.Chicago, time.Now)
	st := &stats{}

	src, cleanup, err := buildSource(ctx, cfg, log, guard, status)
	if err != nil {
		return err
	}
	defer cleanup()

	dlq := publish.NewFileDeadLetter(cfg.DeadLetterPath)
	pub := publish.New(kinesis.NewFromConfig(awsCfg), cfg.StreamName, dlq, log)

	srv := healthServer(cfg, st, guard)
	go func() {
		if err := srv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			log.Error("health server stopped", "err", err)
		}
	}()
	defer func() { _ = srv.Close() }()

	hbCtx, stopHeartbeat := context.WithCancel(ctx)
	hbDone := make(chan struct{})
	go func() {
		defer close(hbDone)
		heartbeat.Run(hbCtx, HeartbeatEvery, status, func() heartbeat.Status { return snapshot(cfg, st, guard) },
			func(err error) { log.Warn("heartbeat write failed", "err", err) })
	}()

	// The source runs on its own goroutine and hands batches over this channel. The buffer lets
	// polling continue for a few batches if Kinesis is slow, without either side waiting.
	batches := make(chan source.Batch, 16)
	srcErr := make(chan error, 1)
	go func() {
		srcErr <- src.Run(ctx, batches)
		close(batches) // tells the loop below there is nothing more to come
	}()

	pump(ctx, batches, pub, dlq, st, DrainTimeout, log)

	err = <-srcErr
	stopHeartbeat()
	<-hbDone
	log.Info("ingest stopped", "published", st.published.Load(), "dead_lettered", st.deadLettered.Load(), "skipped", st.skipped.Load())
	return err
}

func buildSource(ctx context.Context, cfg config.Config, log *slog.Logger, guard *budget.Guard, status heartbeat.Store) (source.Source, func(), error) {
	if cfg.DataSource == "replay" {
		return &source.Replay{Dir: cfg.ReplayPath, Speed: cfg.ReplaySpeed, Log: log, Now: time.Now}, func() {}, nil
	}

	planned := budget.PlannedDaily(cfg.PositionsEvery, cfg.ArrivalsEvery, len(cfg.ScoredStations))
	if err := budget.CheckPlan(planned, cfg.DailyCallLimit); err != nil {
		return nil, nil, fmt.Errorf("budget guard: %w", err)
	}
	// Carry on counting from where the last run left off today.
	if prev, found, err := status.Get(ctx, Component); err != nil {
		log.Warn("could not read last heartbeat; starting today's count at 0", "err", err)
	} else if found {
		guard.Restore(prev.CallsDay, prev.CallsToday)
	}
	day, calls, limit := guard.Snapshot()
	log.Info("budget", "planned_per_day", planned, "limit", limit, "day", day, "used_so_far", calls)

	live := &source.Live{
		CTA: cta.NewClient(cfg.CTABaseURL, cfg.CTAAPIKey, CTATimeout), Budget: guard, Log: log,
		Routes: cfg.Routes, Stations: cfg.ScoredStations,
		PositionsEvery: cfg.PositionsEvery, ArrivalsEvery: cfg.ArrivalsEvery, CallGap: 250 * time.Millisecond, Now: time.Now,
	}
	if len(cfg.ScoredStations) == 0 {
		log.Warn("SCORED_STATIONS is empty: only positions will be polled")
	}
	cleanup := func() {}
	if cfg.RecordPath != "" {
		w, err := record.NewWriter(cfg.RecordPath)
		if err != nil {
			return nil, nil, fmt.Errorf("recorder: %w", err)
		}
		live.Recorder = w
		cleanup = func() {
			if err := w.Close(); err != nil {
				log.Error("closing recording", "err", err)
			}
		}
	}
	return live, cleanup, nil
}

func componentFor(cfg config.Config) string {
	if cfg.DataSource == "replay" {
		return ReplayComponent
	}
	return Component
}

func snapshot(cfg config.Config, st *stats, guard *budget.Guard) heartbeat.Status {
	day, calls, limit := guard.Snapshot()
	s := heartbeat.Status{
		Component: componentFor(cfg), State: "running", DataSource: cfg.DataSource,
		CallsDay: day, CallsToday: calls, CallBudget: limit,
		RecordsPublished: st.published.Load(), RecordsDeadLettered: st.deadLettered.Load(), UpdatedAt: time.Now(),
	}
	if n := st.lastPoll.Load(); n > 0 {
		s.LastPollAt = time.Unix(0, n)
	}
	return s
}

// healthServer answers /healthz: 200 while batches are getting through to Kinesis, 503 if nothing has
// been published for 3 polling intervals (with a startup grace period).
func healthServer(cfg config.Config, st *stats, guard *budget.Guard) *http.Server {
	started := time.Now()
	stale := max(3*cfg.PositionsEvery, time.Minute)
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		last := time.Unix(0, st.lastPublish.Load())
		healthy := time.Since(started) < stale || time.Since(last) < stale
		_, calls, limit := guard.Snapshot()
		body := map[string]any{
			"healthy": healthy, "source": cfg.DataSource, "records_published": st.published.Load(),
			"records_dead_lettered": st.deadLettered.Load(), "calls_today": calls, "call_budget": limit,
		}
		if st.lastPublish.Load() > 0 {
			body["last_publish_at"] = last.UTC().Format(time.RFC3339)
		}
		w.Header().Set("Content-Type", "application/json")
		if !healthy {
			w.WriteHeader(http.StatusServiceUnavailable)
		}
		_ = json.NewEncoder(w).Encode(body)
	})
	return &http.Server{Addr: ":" + strconv.Itoa(cfg.HealthPort), Handler: mux, ReadHeaderTimeout: 5 * time.Second}
}

// Redrive re-sends dead-lettered records (e.g. after Floci restarted and the stream was missing).
// Each file is renamed to *.redriven before sending; records that fail again land in a new
// dead-letter file, so nothing is sent twice by accident and nothing is lost.
func Redrive(ctx context.Context, cfg config.Config, log *slog.Logger) error {
	awsCfg, err := awsconfig.LoadDefaultConfig(ctx, awsconfig.WithRegion(cfg.AWSRegion))
	if err != nil {
		return fmt.Errorf("load AWS config: %w", err)
	}
	dlq := publish.NewFileDeadLetter(cfg.DeadLetterPath)
	pub := publish.New(kinesis.NewFromConfig(awsCfg), cfg.StreamName, dlq, log)
	files, err := publish.DeadLetterFiles(cfg.DeadLetterPath)
	if err != nil {
		return err
	}
	if len(files) == 0 {
		log.Info("nothing to redrive", "dir", cfg.DeadLetterPath)
		return nil
	}
	for _, f := range files {
		recs, err := publish.ReadDeadLetter(f)
		if err != nil {
			return err
		}
		done := f + ".redriven"
		if err := os.Rename(f, done); err != nil {
			return err
		}
		res, err := pub.Publish(ctx, recs)
		log.Info("redriven", "file", f, "records", len(recs), "sent", res.Sent, "dead_lettered_again", res.DeadLettered)
		if err != nil {
			return err
		}
	}
	return nil
}

// batchPublisher is the part of publish.Publisher that pump uses (an interface, so tests can fake a slow Kinesis).
type batchPublisher interface {
	Publish(ctx context.Context, recs []model.Record) (publish.Result, error)
}

// pump sends every batch from the source until the channel closes.
// It keeps publishing after ctx is cancelled, so batches already polled aren't dropped on shutdown,
// but only for drain. After that, the rest goes straight to the dead-letter file.
func pump(ctx context.Context, batches <-chan source.Batch, pub batchPublisher, dlq publish.DeadLetter, st *stats, drain time.Duration, log *slog.Logger) {
	pubCtx := context.WithoutCancel(ctx)
	var drainUntil time.Time
	for b := range batches {
		st.lastPoll.Store(b.PolledAt.UnixNano())
		st.skipped.Add(int64(b.Skipped))
		if len(b.Records) == 0 {
			continue
		}
		deadline := time.Now().Add(30 * time.Second)
		if ctx.Err() != nil { // shutting down
			if drainUntil.IsZero() {
				drainUntil = time.Now().Add(drain)
			}
			if time.Now().After(drainUntil) {
				if err := dlq.Write(b.Records, "shutdown: drain time ran out"); err != nil {
					log.Error("records lost at shutdown", "count", len(b.Records), "err", err)
				}
				st.deadLettered.Add(int64(len(b.Records)))
				continue
			}
			deadline = drainUntil
		}
		c, cancel := context.WithDeadline(pubCtx, deadline)
		res, err := pub.Publish(c, b.Records)
		cancel()
		st.published.Add(int64(res.Sent))
		st.deadLettered.Add(int64(res.DeadLettered))
		if err != nil {
			log.Error("publish failed", "err", err)
			continue
		}
		st.lastPublish.Store(time.Now().UnixNano())
		log.Debug("published", "kind", b.Kind, "records", res.Sent, "calls", res.Calls)
	}
}
