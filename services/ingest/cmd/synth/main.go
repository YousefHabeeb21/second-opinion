// Command synth writes a synthetic CTA recording for replay (see internal/synth).
//
//	synth -out fixtures/recordings -start 2026-12-01T07:00 -duration 2h
//
// Scored stations and poll intervals default to SCORED_STATIONS, POSITIONS_POLL_SECONDS and
// ARRIVALS_POLL_SECONDS, so the recording matches what live polling would produce.
package main

import (
	"flag"
	"fmt"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/record"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/synth"
)

func main() {
	lines := flag.String("lines", "fixtures/synthetic/lines.json", "station sequences built from GTFS")
	out := flag.String("out", os.Getenv("REPLAY_PATH"), "output folder (default REPLAY_PATH)")
	start := flag.String("start", "2026-12-01T07:00", "first poll, Chicago local time")
	duration := flag.Duration("duration", 2*time.Hour, "how much time to simulate")
	headway := flag.Duration("headway", 8*time.Minute, "time between trains on each line and direction")
	seed := flag.Uint64("seed", 1, "random seed (same seed = same recording)")
	flag.Parse()

	if err := run(*lines, *out, *start, *duration, *headway, *seed); err != nil {
		fmt.Fprintln(os.Stderr, "[synth]", err)
		os.Exit(1)
	}
}

func run(linesPath, out, start string, duration, headway time.Duration, seed uint64) error {
	if out == "" {
		return fmt.Errorf("no output folder: pass -out or set REPLAY_PATH")
	}
	t0, err := time.ParseInLocation("2006-01-02T15:04", start, model.Chicago)
	if err != nil {
		return fmt.Errorf("-start: %w", err)
	}
	legs, err := synth.LoadLines(linesPath)
	if err != nil {
		return err
	}
	// Only replace earlier synthetic files; never touch real recordings.
	old, _ := filepath.Glob(filepath.Join(out, "synth-*.jsonl.gz"))
	for _, f := range old {
		if err := os.Remove(f); err != nil {
			return err
		}
	}
	w, err := record.NewWriter(out)
	if err != nil {
		return err
	}
	w.Prefix = "synth"

	o := synth.Options{
		Start: t0, Duration: duration, Headway: headway, Seed: seed, GhostShare: 0.03,
		PositionsEvery: envSeconds("POSITIONS_POLL_SECONDS", 15), ArrivalsEvery: envSeconds("ARRIVALS_POLL_SECONDS", 60),
		Stations: splitList(os.Getenv("SCORED_STATIONS")),
	}
	n, err := synth.Generate(legs, o, w)
	if cerr := w.Close(); err == nil {
		err = cerr
	}
	if err != nil {
		return err
	}
	fmt.Printf("[synth] wrote %d responses (%s from %s, %d legs, %d scored stations) to %s\n",
		n, duration, t0.Format(time.RFC3339), len(legs), len(o.Stations), out)
	return nil
}

func envSeconds(name string, def int) time.Duration {
	if n, err := strconv.Atoi(os.Getenv(name)); err == nil && n > 0 {
		return time.Duration(n) * time.Second
	}
	return time.Duration(def) * time.Second
}

func splitList(s string) []string {
	var out []string
	for _, p := range strings.Split(s, ",") {
		if p = strings.TrimSpace(p); p != "" {
			out = append(out, p)
		}
	}
	return out
}
