package model

import (
	"encoding/json"
	"testing"
	"time"

	"github.com/YousefHabeeb21/second-opinion/services/ingest/internal/cta"
)

func TestParseCTATimeConvertsChicagoToUTC(t *testing.T) {
	cases := map[string]string{
		"2026-12-08T17:05:30": "2026-12-08T23:05:30Z", // winter: UTC-6
		"20260708 17:05:30":   "2026-07-08T22:05:30Z", // summer: UTC-5, other format
	}
	for in, want := range cases {
		got, err := ParseCTATime(in, time.Time{})
		if err != nil {
			t.Fatalf("%s: %v", in, err)
		}
		if got.Format(time.RFC3339) != want {
			t.Errorf("%s: got %s want %s", in, got.Format(time.RFC3339), want)
		}
	}
	if _, err := ParseCTATime("yesterday", time.Time{}); err == nil {
		t.Error("want error for garbage")
	}
}

func TestPositionRecords(t *testing.T) {
	body := `{"ctatt":{"tmst":"2026-12-08T17:05:30","errCd":"0","route":[{"@name":"red","train":[
	 {"rn":"812","destSt":"30173","destNm":"Howard","trDr":"1","nextStaId":"41400","nextStpId":"30269","nextStaNm":"Roosevelt",
	  "prdt":"2026-12-08T17:05:10","arrT":"2026-12-08T17:06:10","isApp":"1","isDly":"0","lat":"41.86","lon":"-87.62","heading":"358"},
	 {"rn":"813","prdt":"garbage","arrT":"2026-12-08T17:06:10"},
	 {"rn":"814","trDr":"5","prdt":"2026-12-08T17:05:10","arrT":"2026-12-08T17:06:10","lat":"","lon":"","heading":""}]}]}}`
	resp, err := cta.ParsePositions([]byte(body))
	if err != nil {
		t.Fatal(err)
	}
	emitted := time.Date(2026, 12, 8, 23, 5, 31, 0, time.UTC)
	recs, errs := PositionRecords(resp, Meta{FetchedAt: emitted, EmittedAt: emitted, Source: "live"})
	if len(recs) != 2 || len(errs) != 1 {
		t.Fatalf("want 2 records + 1 error, got %d + %d", len(recs), len(errs))
	}
	if recs[0].PartitionKey != "Red:812" {
		t.Errorf("partition key %q", recs[0].PartitionKey)
	}

	var got map[string]any
	if err := json.Unmarshal(recs[0].Data, &got); err != nil {
		t.Fatal(err)
	}
	checks := map[string]any{
		"type": "train_position", "schema_version": 1.0, "route": "Red", "next_station_id": "41400",
		"polled_at": "2026-12-08T23:05:30Z", "predicted_at": "2026-12-08T23:05:10Z", "is_approaching": true, "lat": 41.86,
		"source": "live",
	}
	for k, want := range checks {
		if got[k] != want {
			t.Errorf("%s: got %v want %v", k, got[k], want)
		}
	}

	var noPos map[string]any
	_ = json.Unmarshal(recs[1].Data, &noPos)
	if noPos["lat"] != nil || noPos["heading"] != nil {
		t.Errorf("empty lat/heading should be null, got %v %v", noPos["lat"], noPos["heading"])
	}
}

func TestEventIDIsStableAndIgnoresPollTime(t *testing.T) {
	mk := func(tmst string) string {
		body := `{"ctatt":{"tmst":"` + tmst + `","errCd":"0","eta":[{"staId":"40380","stpId":"30074","rn":"812","rt":"Red",
		 "prdt":"2026-12-08T17:05:10","arrT":"2026-12-08T17:09:10","isSch":"0"}]}}`
		resp, err := cta.ParseArrivals([]byte(body))
		if err != nil {
			t.Fatal(err)
		}
		recs, _ := PredictionRecords(resp, Meta{FetchedAt: time.Now(), EmittedAt: time.Now(), Source: "live"})
		var ev CtaPrediction
		_ = json.Unmarshal(recs[0].Data, &ev)
		return ev.EventID
	}
	// The same CTA prediction seen by two polls 60 s apart is one event: same ID.
	a, b := mk("2026-12-08T17:05:30"), mk("2026-12-08T17:06:30")
	if a != b || len(a) != 64 {
		t.Errorf("want same 64-char id, got %s vs %s", a, b)
	}
}

func TestParseCTATimeRepeatedNovemberHour(t *testing.T) {
	// 2026-11-01: clocks go back at 02:00 CDT, so 01:30 Chicago happens at 06:30 UTC and again at 07:30 UTC.
	first := time.Date(2026, 11, 1, 6, 35, 0, 0, time.UTC)
	second := time.Date(2026, 11, 1, 7, 35, 0, 0, time.UTC)
	cases := []struct {
		ref  time.Time
		want string
	}{
		{first, "2026-11-01T06:30:00Z"},
		{second, "2026-11-01T07:30:00Z"},
		{time.Time{}, "2026-11-01T06:30:00Z"}, // no reference: the first reading
	}
	for _, tc := range cases {
		got, err := ParseCTATime("2026-11-01T01:30:00", tc.ref)
		if err != nil {
			t.Fatal(err)
		}
		if got.Format(time.RFC3339) != tc.want {
			t.Errorf("ref %s: got %s want %s", tc.ref, got.Format(time.RFC3339), tc.want)
		}
	}
	// An ordinary time is never shifted, whatever the reference.
	got, _ := ParseCTATime("2026-12-08T17:05:30", time.Date(2026, 12, 8, 23, 59, 0, 0, time.UTC))
	if got.Format(time.RFC3339) != "2026-12-08T23:05:30Z" {
		t.Errorf("ordinary time shifted: %s", got)
	}
}
