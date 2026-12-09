package synth

import (
	"testing"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/cta"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/record"
)

func generate(t *testing.T, seed uint64) []record.Line {
	t.Helper()
	legs, err := LoadLines("../../../../fixtures/synthetic/lines.json")
	if err != nil {
		t.Fatal(err)
	}
	dir := t.TempDir()
	w, _ := record.NewWriter(dir)
	o := Options{
		Start: time.Date(2026, 12, 1, 8, 0, 0, 0, model.Chicago), Duration: 20 * time.Minute, Headway: 8 * time.Minute,
		PositionsEvery: 15 * time.Second, ArrivalsEvery: time.Minute, Seed: seed, GhostShare: 0.05,
		Stations: []string{"40380", "41400", "41220", "41320", "40170"},
	}
	if _, err := Generate(legs, o, w); err != nil {
		t.Fatal(err)
	}
	_ = w.Close()
	files, _ := record.Files(dir)
	var lines []record.Line
	for _, f := range files {
		_, _ = record.ReadFile(f, func(l record.Line) error { lines = append(lines, l); return nil })
	}
	return lines
}

func TestGeneratesParseableCTAResponses(t *testing.T) {
	lines := generate(t, 1)
	var pos, arr, trains, etas, scheduled int
	for _, l := range lines {
		switch l.Kind {
		case record.KindPositions:
			pos++
			r, err := cta.ParsePositions(l.Body)
			if err != nil {
				t.Fatal(err)
			}
			recs, bad := model.PositionRecords(r, model.Meta{FetchedAt: l.FetchedAt, EmittedAt: time.Now(), Source: "replay"})
			if len(bad) > 0 {
				t.Fatalf("unreadable trains: %v", bad[0])
			}
			trains += len(recs)
		case record.KindArrivals:
			arr++
			r, err := cta.ParseArrivals(l.Body)
			if err != nil {
				t.Fatal(err)
			}
			for _, e := range r.CTATT.ETAs {
				etas++
				if e.IsScheduled.Bool() {
					scheduled++
				}
				at, _ := model.ParseCTATime(string(e.ArrivalAt), l.FetchedAt)
				pt, _ := model.ParseCTATime(string(e.PredictedAt), l.FetchedAt)
				if at.Sub(pt) > 15*time.Minute {
					t.Errorf("prediction beyond 15 min: %s -> %s", pt, at)
				}
			}
		}
	}
	// 20 min: 80 positions polls; 20 arrivals polls x 2 calls (5 stations, 4 per call).
	if pos != 80 || arr != 40 {
		t.Errorf("got %d positions and %d arrivals lines", pos, arr)
	}
	if trains/pos < 50 {
		t.Errorf("only %d trains per poll on average", trains/pos)
	}
	if etas == 0 || scheduled == 0 || scheduled == etas {
		t.Errorf("want a mix of live and scheduled predictions, got %d/%d scheduled", scheduled, etas)
	}
}

func TestSameSeedSameOutput(t *testing.T) {
	a, b := generate(t, 7), generate(t, 7)
	if len(a) != len(b) || string(a[10].Body) != string(b[10].Body) {
		t.Error("same seed should give identical recordings")
	}
}

func TestTrainsMoveForward(t *testing.T) {
	// Follow one run: its next station index along the leg must never go backwards.
	lines := generate(t, 3)
	lastIdx := map[string]int{}
	legs, _ := LoadLines("../../../../fixtures/synthetic/lines.json")
	order := map[string]map[string]int{} // route+dir -> station -> index
	for _, l := range legs {
		m := map[string]int{}
		for i, s := range l.Stations {
			m[s.StationID] = i
		}
		order[l.Route+l.TrDr+l.DestinationName] = m
	}
	for _, l := range lines {
		if l.Kind != record.KindPositions {
			continue
		}
		r, _ := cta.ParsePositions(l.Body)
		for _, rt := range r.CTATT.Routes {
			for _, tr := range rt.Trains {
				key := model.NormalizeRoute(string(rt.Name)) + string(tr.Direction) + string(tr.DestinationName)
				idx := order[key][string(tr.NextStationID)]
				id := key + string(tr.RunNumber)
				if prev, ok := lastIdx[id]; ok && idx < prev {
					t.Fatalf("run %s went backwards: %d -> %d", id, prev, idx)
				}
				lastIdx[id] = idx
			}
		}
	}
}
