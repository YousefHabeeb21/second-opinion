// Command ingest polls CTA (or replays recordings) and publishes events to Kinesis.
//
//	ingest               run the service (configured by env vars; see .env.example)
//	ingest -healthcheck  exit 0 if the running service's /healthz says healthy (Docker HEALTHCHECK)
//	ingest -redrive      re-send dead-lettered records to Kinesis, then exit
package main

import (
	"context"
	"flag"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/app"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/config"
)

func main() {
	healthcheck := flag.Bool("healthcheck", false, "probe the local /healthz and exit")
	redrive := flag.Bool("redrive", false, "re-send dead-lettered records, then exit")
	flag.Parse()
	if *healthcheck {
		os.Exit(probe())
	}

	// JSON logs, one object per line (docs/design.md C6.8).
	log := slog.New(slog.NewJSONHandler(os.Stdout, &slog.HandlerOptions{Level: slog.LevelInfo}))

	cfg, err := config.Load(os.Getenv)
	if err != nil {
		fmt.Fprintf(os.Stderr, "[ingest] invalid config:\n%v\n", err)
		os.Exit(2)
	}
	fmt.Println(cfg.Banner())

	// ctx is cancelled on Ctrl-C or `docker stop` (SIGTERM). Every part of ingest watches it to shut down cleanly.
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	run := app.Run
	if *redrive {
		run = app.Redrive
	}
	if err := run(ctx, cfg, log); err != nil {
		log.Error("ingest failed", "err", err)
		os.Exit(1)
	}
}

func probe() int {
	port := os.Getenv("HEALTH_PORT")
	c := http.Client{Timeout: 3 * time.Second}
	resp, err := c.Get("http://127.0.0.1:" + port + "/healthz")
	if err != nil {
		return 1
	}
	defer func() { _ = resp.Body.Close() }() // read-only: a close error changes nothing
	if resp.StatusCode != http.StatusOK {
		return 1
	}
	return 0
}
