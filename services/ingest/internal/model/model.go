// Package model turns CTA responses into the events we put on Kinesis (docs/design.md C7).
//
// Every event is one flat JSON object: the envelope fields (type, schema_version, event_id,
// emitted_at) plus the event's own fields. All times are UTC.
package model

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"strconv"
	"strings"
	"time"
	_ "time/tzdata" // embeds the timezone database, so "America/Chicago" works in a minimal container

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/cta"
)

const (
	TypeTrainPosition = "train_position"
	TypeCtaPrediction = "cta_prediction"
	SchemaVersion     = 1
)

// Chicago is CTA's clock. CTA timestamps have no offset, so we attach this zone, then convert to UTC.
var Chicago = mustLoad("America/Chicago")

func mustLoad(name string) *time.Location {
	loc, err := time.LoadLocation(name)
	if err != nil {
		panic(err) // can't happen: tzdata is embedded
	}
	return loc
}

// Envelope is the part every event shares.
type Envelope struct {
	Type          string    `json:"type"`
	SchemaVersion int       `json:"schema_version"`
	EventID       string    `json:"event_id"`
	EmittedAt     time.Time `json:"emitted_at"`
	// Source is "live" (polled from CTA) or "replay" (played back from a recording). Optional in the
	// schema (C7 allows optional fields): it lets the processor and dbt keep replayed or synthetic
	// data out of the real-data run.
	Source string `json:"source,omitempty"`
}

// Meta describes one CTA response: when it was fetched, when we emit its events, and from where.
type Meta struct {
	FetchedAt time.Time // when the response was received (live: now; replay: the recorded time)
	EmittedAt time.Time
	Source    string // "live" or "replay"
}

func (m Meta) envelope(typ, id string) Envelope {
	return Envelope{Type: typ, SchemaVersion: SchemaVersion, EventID: id, EmittedAt: m.EmittedAt.UTC(), Source: m.Source}
}

// TrainPosition v1: where one train is, from the Locations API.
type TrainPosition struct {
	Envelope                    // embedded: its fields are written at the top level of the JSON
	PolledAt          time.Time `json:"polled_at"`
	Route             string    `json:"route"`
	RunNumber         string    `json:"run_number"`
	DirectionCode     string    `json:"direction_code"`
	DestinationStopID string    `json:"destination_stop_id"`
	DestinationName   string    `json:"destination_name"`
	NextStationID     string    `json:"next_station_id"`
	NextStopID        string    `json:"next_stop_id"`
	NextStationName   string    `json:"next_station_name"`
	PredictedAt       time.Time `json:"predicted_at"`
	ArrivalAt         time.Time `json:"arrival_at"`
	IsApproaching     bool      `json:"is_approaching"`
	IsDelayed         bool      `json:"is_delayed"`
	Lat               *float64  `json:"lat"` // pointer: null when CTA sends no position
	Lon               *float64  `json:"lon"`
	Heading           *int      `json:"heading"`
}

// CtaPrediction v1: CTA's countdown for one train at one station, from the Arrivals API.
type CtaPrediction struct {
	Envelope
	PolledAt        time.Time `json:"polled_at"`
	StationID       string    `json:"station_id"`
	StopID          string    `json:"stop_id"`
	Route           string    `json:"route"`
	RunNumber       string    `json:"run_number"`
	DirectionCode   string    `json:"direction_code"`
	DestinationName string    `json:"destination_name"`
	PredictedAt     time.Time `json:"predicted_at"`
	ArrivalAt       time.Time `json:"arrival_at"`
	IsApproaching   bool      `json:"is_approaching"`
	IsScheduled     bool      `json:"is_scheduled"`
	IsDelayed       bool      `json:"is_delayed"`
	IsFault         bool      `json:"is_fault"`
}

// Record is one Kinesis record: the bytes plus the partition key that picks its shard.
type Record struct {
	PartitionKey string
	Data         []byte
}

// ParseCTATime reads a CTA local time in either documented format and returns it in UTC.
// ref is a nearby moment we already trust (the fetch time, or the response's own timestamp). It only
// matters in the hour that happens twice each November, when clocks go back: 01:30 could be 06:30 or
// 07:30 UTC, and we pick whichever is closer to ref.
func ParseCTATime(s string, ref time.Time) (time.Time, error) {
	for _, layout := range []string{"2006-01-02T15:04:05", "20060102 15:04:05"} {
		t, err := time.ParseInLocation(layout, s, Chicago) // Go picks the first (daylight) reading
		if err != nil {
			continue
		}
		later := t.Add(time.Hour)
		ambiguous := later.In(Chicago).Format(layout) == s // the same wall-clock time, one hour later
		if ambiguous && !ref.IsZero() && absDur(later.Sub(ref)) < absDur(t.Sub(ref)) {
			t = later
		}
		return t.UTC(), nil
	}
	return time.Time{}, fmt.Errorf("unrecognised CTA time %q", s)
}

func absDur(d time.Duration) time.Duration {
	if d < 0 {
		return -d
	}
	return d
}

// Route codes come back lower case in Locations ("red") but as codes in Arrivals ("Red", "Brn").
var routeCodes = map[string]string{
	"red": "Red", "blue": "Blue", "brn": "Brn", "g": "G", "org": "Org", "p": "P", "pink": "Pink", "y": "Y",
}

// NormalizeRoute maps any spelling CTA uses to the canonical route code.
func NormalizeRoute(s string) string {
	if c, ok := routeCodes[strings.ToLower(strings.TrimSpace(s))]; ok {
		return c
	}
	return s
}

// PositionRecords converts a Locations response into Kinesis records. Trains that can't be read
// are skipped and returned as errors, so one bad train never blocks the rest.
func PositionRecords(r cta.PositionsResponse, m Meta) ([]Record, []error) {
	var recs []Record
	var errs []error
	polledAt, err := ParseCTATime(string(r.CTATT.Timestamp), m.FetchedAt)
	if err != nil {
		return nil, []error{fmt.Errorf("positions tmst: %w", err)}
	}
	for _, rt := range r.CTATT.Routes {
		route := NormalizeRoute(string(rt.Name))
		for _, tr := range rt.Trains {
			ev, err := newTrainPosition(route, tr, polledAt, m)
			if err != nil {
				errs = append(errs, err)
				continue
			}
			recs = append(recs, mustRecord(ev.Route+":"+ev.RunNumber, ev))
		}
	}
	return recs, errs
}

func newTrainPosition(route string, tr cta.Train, polledAt time.Time, m Meta) (TrainPosition, error) {
	predictedAt, err1 := ParseCTATime(string(tr.PredictedAt), polledAt)
	arrivalAt, err2 := ParseCTATime(string(tr.ArrivalAt), polledAt)
	if err1 != nil || err2 != nil || tr.RunNumber == "" {
		return TrainPosition{}, fmt.Errorf("train %s/%s: bad run number or times (%q, %q)", route, tr.RunNumber, tr.PredictedAt, tr.ArrivalAt)
	}
	run := string(tr.RunNumber)
	return TrainPosition{
		Envelope: m.envelope(TypeTrainPosition, eventID(route, run, predictedAt.Format(time.RFC3339))),
		PolledAt: polledAt, Route: route, RunNumber: run, DirectionCode: string(tr.Direction),
		DestinationStopID: string(tr.DestinationStopID), DestinationName: string(tr.DestinationName),
		NextStationID: string(tr.NextStationID), NextStopID: string(tr.NextStopID), NextStationName: string(tr.NextStationName),
		PredictedAt: predictedAt, ArrivalAt: arrivalAt,
		IsApproaching: tr.IsApproaching.Bool(), IsDelayed: tr.IsDelayed.Bool(),
		Lat: optFloat(tr.Lat), Lon: optFloat(tr.Lon), Heading: optInt(tr.Heading),
	}, nil
}

// PredictionRecords converts an Arrivals response into Kinesis records.
func PredictionRecords(r cta.ArrivalsResponse, m Meta) ([]Record, []error) {
	var recs []Record
	var errs []error
	polledAt, err := ParseCTATime(string(r.CTATT.Timestamp), m.FetchedAt)
	if err != nil {
		return nil, []error{fmt.Errorf("arrivals tmst: %w", err)}
	}
	for _, e := range r.CTATT.ETAs {
		predictedAt, err1 := ParseCTATime(string(e.PredictedAt), polledAt)
		arrivalAt, err2 := ParseCTATime(string(e.ArrivalAt), polledAt)
		if err1 != nil || err2 != nil || e.RunNumber == "" || e.StationID == "" {
			errs = append(errs, fmt.Errorf("eta %s@%s: bad fields (%q, %q)", e.RunNumber, e.StationID, e.PredictedAt, e.ArrivalAt))
			continue
		}
		route, run, station := NormalizeRoute(string(e.Route)), string(e.RunNumber), string(e.StationID)
		ev := CtaPrediction{
			Envelope: m.envelope(TypeCtaPrediction, eventID(station, run, predictedAt.Format(time.RFC3339), arrivalAt.Format(time.RFC3339))),
			PolledAt: polledAt, StationID: station, StopID: string(e.StopID), Route: route, RunNumber: run,
			DirectionCode: string(e.Direction), DestinationName: string(e.DestinationName),
			PredictedAt: predictedAt, ArrivalAt: arrivalAt,
			IsApproaching: e.IsApproaching.Bool(), IsScheduled: e.IsScheduled.Bool(),
			IsDelayed: e.IsDelayed.Bool(), IsFault: e.IsFault.Bool(),
		}
		recs = append(recs, mustRecord(route+":"+run, ev))
	}
	return recs, errs
}

// eventID is deterministic: the same CTA reading always gets the same ID, so duplicates (from
// overlapping polls, retries or replays) can be removed downstream.
func eventID(parts ...string) string {
	sum := sha256.Sum256([]byte(strings.Join(parts, "|")))
	return hex.EncodeToString(sum[:])
}

func mustRecord(key string, v any) Record {
	b, err := json.Marshal(v)
	if err != nil {
		panic(err) // our own structs always marshal
	}
	return Record{PartitionKey: key, Data: b}
}

func optFloat(s cta.Str) *float64 {
	f, err := strconv.ParseFloat(strings.TrimSpace(string(s)), 64)
	if err != nil {
		return nil
	}
	return &f
}

func optInt(s cta.Str) *int {
	n, err := strconv.Atoi(strings.TrimSpace(string(s)))
	if err != nil {
		return nil
	}
	return &n
}
