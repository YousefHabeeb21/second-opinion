// Package synth generates realistic fake CTA responses, so replay and CI work without real
// recordings (CTA's license doesn't clearly allow publishing those; docs/design.md C12).
//
// Trains run along the real station sequences from GTFS (fixtures/synthetic/lines.json). Each
// segment takes its scheduled time plus random variation, with occasional delays. From that "true"
// movement it writes what CTA's two APIs would have said: positions, and countdown predictions that
// are good but not perfect. A few scheduled trains never show up ("ghosts").
package synth

import (
	"encoding/json"
	"fmt"
	"math"
	"math/rand/v2"
	"os"
	"slices"
	"strings"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/model"
	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/record"
)

// Station and Leg mirror fixtures/synthetic/lines.json.
type Station struct {
	StationID  string  `json:"station_id"`
	StopID     string  `json:"stop_id"`
	Name       string  `json:"name"`
	Lat        float64 `json:"lat"`
	Lon        float64 `json:"lon"`
	SecsToNext *int    `json:"secs_to_next"`
}

type Leg struct {
	Route                string    `json:"route"`
	TrDr                 string    `json:"tr_dr"`
	DestinationName      string    `json:"destination_name"`
	DestinationStationID string    `json:"destination_station_id"`
	Stations             []Station `json:"stations"`
}

// LoadLines reads lines.json.
func LoadLines(path string) ([]Leg, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var f struct {
		Lines []Leg `json:"lines"`
	}
	if err := json.Unmarshal(b, &f); err != nil {
		return nil, fmt.Errorf("%s: %w", path, err)
	}
	return f.Lines, nil
}

// Options control one generated recording.
type Options struct {
	Start          time.Time // first poll
	Duration       time.Duration
	Headway        time.Duration // time between trains on each leg
	PositionsEvery time.Duration
	ArrivalsEvery  time.Duration
	Stations       []string // scored stations to generate arrivals for
	Seed           uint64
	GhostShare     float64 // share of trains that are scheduled but never run
}

const (
	horizon      = 15 * time.Minute // CTA predicts up to 15 min ahead
	approachSecs = 60
	ctaBias      = 20 * time.Second // CTA predicts arrival; trains "pass" a little later (dwell)
)

var runPrefix = map[string]int{"Red": 8, "Blue": 1, "Brn": 4, "G": 0, "Org": 7, "P": 5, "Pink": 3, "Y": 6}

type train struct {
	leg     *Leg
	run     string
	arrive  []time.Time // true time at each station (index 0 = departure)
	sched   []time.Duration
	delayed []bool // segment i (station i -> i+1) had an incident
	ghost   bool
}

// Generate writes the recording through w and returns how many lines it wrote.
func Generate(legs []Leg, o Options, w *record.Writer) (int, error) {
	rng := rand.New(rand.NewPCG(o.Seed, o.Seed^0x5eed))
	trains := makeTrains(legs, o, rng)
	end := o.Start.Add(o.Duration)
	lines := 0

	nextPos, nextArr := o.Start, o.Start
	for {
		t := nextPos
		kind := record.KindPositions
		if nextArr.Before(nextPos) {
			t, kind = nextArr, record.KindArrivals
		}
		if !t.Before(end) {
			return lines, nil
		}
		if kind == record.KindPositions {
			if err := w.Write(record.Line{Kind: kind, FetchedAt: t.UTC(), Body: positionsBody(trains, t, rng)}); err != nil {
				return lines, err
			}
			lines++
			nextPos = nextPos.Add(o.PositionsEvery)
			continue
		}
		for i := 0; i < len(o.Stations); i += 4 {
			group := o.Stations[i:min(i+4, len(o.Stations))]
			if err := w.Write(record.Line{Kind: kind, FetchedAt: t.UTC(), Body: arrivalsBody(trains, group, t)}); err != nil {
				return lines, err
			}
			lines++
		}
		nextArr = nextArr.Add(o.ArrivalsEvery)
	}
}

func makeTrains(legs []Leg, o Options, rng *rand.Rand) []*train {
	var trains []*train
	counters := map[string]int{}
	for i := range legs {
		leg := &legs[i]
		var total time.Duration
		var sched []time.Duration
		for _, s := range leg.Stations[:len(leg.Stations)-1] {
			d := 90 * time.Second
			if s.SecsToNext != nil {
				d = time.Duration(*s.SecsToNext) * time.Second
			}
			sched = append(sched, d)
			total += d
		}
		// Start early enough that the line is already full of trains at o.Start.
		for dep := o.Start.Add(-total); dep.Before(o.Start.Add(o.Duration + horizon)); dep = dep.Add(o.Headway) {
			counters[leg.Route]++
			tr := &train{
				leg:   leg,
				run:   fmt.Sprintf("%d%02d", runPrefix[leg.Route], counters[leg.Route]%100),
				sched: sched,
				ghost: rng.Float64() < o.GhostShare,
			}
			at := dep.Add(time.Duration(rng.IntN(121)-60) * time.Second)
			tr.arrive = append(tr.arrive, at)
			for _, d := range sched {
				f := max(1+0.12*rng.NormFloat64(), 0.6)
				actual := time.Duration(float64(d) * f)
				delayed := rng.Float64() < 0.03
				if delayed {
					actual += time.Duration(60+rng.IntN(181)) * time.Second
				}
				tr.delayed = append(tr.delayed, delayed)
				at = at.Add(actual)
				tr.arrive = append(tr.arrive, at)
			}
			trains = append(trains, tr)
		}
	}
	return trains
}

// next returns the index of the station the train is heading to at t, or -1 if not running.
func (tr *train) next(t time.Time) int {
	if tr.ghost || t.Before(tr.arrive[0]) || !t.Before(tr.arrive[len(tr.arrive)-1]) {
		return -1
	}
	for k := 1; k < len(tr.arrive); k++ {
		if tr.arrive[k].After(t) {
			return k
		}
	}
	return -1
}

// ctaETA is CTA's countdown for station j: time left on the current segment by the schedule
// (it notices delays), plus scheduled times for the segments after it.
func (tr *train) ctaETA(k, j int, t time.Time) time.Time {
	elapsed := t.Sub(tr.arrive[k-1])
	left := tr.sched[k-1] - elapsed
	if tr.delayed[k-1] {
		left = tr.arrive[k].Sub(t) // CTA knows about the incident
	}
	left = max(left, 15*time.Second)
	eta := t.Add(left)
	for s := k; s < j; s++ {
		eta = eta.Add(tr.sched[s])
	}
	return eta.Add(-ctaBias)
}

func positionsBody(trains []*train, t time.Time, rng *rand.Rand) json.RawMessage {
	byRoute := map[string][]map[string]any{}
	for _, tr := range trains {
		k := tr.next(t)
		if k < 0 {
			continue
		}
		from, to := tr.leg.Stations[k-1], tr.leg.Stations[k]
		frac := float64(t.Sub(tr.arrive[k-1])) / float64(tr.arrive[k].Sub(tr.arrive[k-1]))
		eta := tr.ctaETA(k, k, t)
		byRoute[tr.leg.Route] = append(byRoute[tr.leg.Route], map[string]any{
			"rn": tr.run, "destSt": destStop(tr.leg), "destNm": tr.leg.DestinationName, "trDr": tr.leg.TrDr,
			"nextStaId": to.StationID, "nextStpId": to.StopID, "nextStaNm": to.Name,
			"prdt": ctaTime(t.Add(-time.Duration(rng.IntN(10)) * time.Second)), "arrT": ctaTime(eta),
			"isApp": flag(eta.Sub(t) <= approachSecs*time.Second), "isDly": flag(tr.delayed[k-1]), "flags": nil,
			"lat":     fmt.Sprintf("%.5f", from.Lat+(to.Lat-from.Lat)*frac),
			"lon":     fmt.Sprintf("%.5f", from.Lon+(to.Lon-from.Lon)*frac),
			"heading": fmt.Sprint(bearing(from, to)),
		})
	}
	var routes []map[string]any
	for _, r := range []string{"Red", "Blue", "Brn", "G", "Org", "P", "Pink", "Y"} {
		routes = append(routes, map[string]any{"@name": strings.ToLower(r), "train": byRoute[r]})
	}
	return mustJSON(map[string]any{"ctatt": map[string]any{"tmst": ctaTime(t), "errCd": "0", "errNm": nil, "route": routes}})
}

func arrivalsBody(trains []*train, stations []string, t time.Time) json.RawMessage {
	type eta struct {
		at time.Time
		v  map[string]any
	}
	var etas []eta
	for _, tr := range trains {
		for _, sid := range stations {
			j := slices.IndexFunc(tr.leg.Stations, func(s Station) bool { return s.StationID == sid })
			if j <= 0 || j == len(tr.leg.Stations)-1 { // no predictions for origin or terminal arrivals
				continue
			}
			st := tr.leg.Stations[j]
			base := map[string]any{
				"staId": st.StationID, "stpId": st.StopID, "staNm": st.Name, "stpDe": "Service toward " + tr.leg.DestinationName,
				"rn": tr.run, "rt": tr.leg.Route, "destNm": tr.leg.DestinationName, "trDr": tr.leg.TrDr,
				"prdt": ctaTime(t), "isFlt": "0", "isDly": "0", "flags": nil,
			}
			if k := tr.next(t); k > 0 && k <= j { // live prediction
				at := tr.ctaETA(k, j, t)
				if at.Sub(t) > horizon {
					continue
				}
				from, to := tr.leg.Stations[k-1], tr.leg.Stations[k]
				base["destSt"] = destStop(tr.leg)
				base["arrT"], base["isApp"], base["isSch"] = ctaTime(at), flag(at.Sub(t) <= approachSecs*time.Second), "0"
				base["isDly"] = flag(tr.delayed[k-1])
				base["lat"], base["lon"], base["heading"] = fmt.Sprintf("%.5f", from.Lat), fmt.Sprintf("%.5f", from.Lon), fmt.Sprint(bearing(from, to))
				etas = append(etas, eta{at, base})
			} else if t.Before(tr.arrive[0]) { // not departed yet: schedule-only prediction (ghosts stay here)
				at := tr.arrive[0]
				for s := 0; s < j; s++ {
					at = at.Add(tr.sched[s])
				}
				if at.Sub(t) > horizon {
					continue
				}
				base["destSt"], base["arrT"], base["isApp"], base["isSch"] = "0", ctaTime(at), "0", "1"
				base["lat"], base["lon"], base["heading"] = "", "", ""
				etas = append(etas, eta{at, base})
			} else if tr.ghost && t.Sub(tr.arrive[0]) < 30*time.Minute { // a ghost keeps "arriving" on the schedule
				at := t.Add(2 * time.Minute)
				base["destSt"], base["arrT"], base["isApp"], base["isSch"] = "0", ctaTime(at), "0", "1"
				base["lat"], base["lon"], base["heading"] = "", "", ""
				etas = append(etas, eta{at, base})
			}
		}
	}
	slices.SortFunc(etas, func(a, b eta) int { return a.at.Compare(b.at) })
	list := make([]map[string]any, len(etas))
	for i, e := range etas {
		list[i] = e.v
	}
	return mustJSON(map[string]any{"ctatt": map[string]any{"tmst": ctaTime(t), "errCd": "0", "errNm": nil, "eta": list}})
}

func destStop(l *Leg) string { return l.Stations[len(l.Stations)-1].StopID }

func ctaTime(t time.Time) string { return t.In(model.Chicago).Format("2006-01-02T15:04:05") }

func flag(b bool) string {
	if b {
		return "1"
	}
	return "0"
}

// bearing is the compass direction from a to b (0 = north, 90 = east), as CTA reports heading.
func bearing(a, b Station) int {
	φ1, φ2 := a.Lat*math.Pi/180, b.Lat*math.Pi/180
	Δλ := (b.Lon - a.Lon) * math.Pi / 180
	y := math.Sin(Δλ) * math.Cos(φ2)
	x := math.Cos(φ1)*math.Sin(φ2) - math.Sin(φ1)*math.Cos(φ2)*math.Cos(Δλ)
	return (int(math.Round(math.Atan2(y, x)*180/math.Pi)) + 360) % 360
}

func mustJSON(v any) json.RawMessage {
	b, err := json.Marshal(v)
	if err != nil {
		panic(err)
	}
	return b
}
