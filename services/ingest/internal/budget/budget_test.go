package budget

import (
	"testing"
	"time"
)

var chicago, _ = time.LoadLocation("America/Chicago")

func TestPlannedDailyMatchesPlanTable(t *testing.T) {
	// docs/design.md C3: positions every 15 s (5,760) + 20 stations in 5 calls every 60 s (7,200) = 12,960.
	if got := PlannedDaily(15*time.Second, 60*time.Second, 20); got != 12960 {
		t.Errorf("got %d want 12960", got)
	}
	if got := PlannedDaily(15*time.Second, 60*time.Second, 21); got != 5760+1440*6 {
		t.Errorf("21 stations need 6 calls per tick, got %d", got)
	}
}

func TestCheckPlan(t *testing.T) {
	if err := CheckPlan(12960, 100000); err != nil {
		t.Errorf("normal plan refused: %v", err)
	}
	// Positions every 1 s would be 86,400/day: over 90%.
	if err := CheckPlan(PlannedDaily(time.Second, 60*time.Second, 20), 100000); err == nil {
		t.Error("want refusal above 90%")
	}
}

func TestGuardStopsAt95PercentAndResetsAtChicagoMidnight(t *testing.T) {
	now := time.Date(2026, 12, 8, 23, 59, 0, 0, chicago)
	g := NewGuard(100, chicago, func() time.Time { return now })

	for i := 0; i < 95; i++ {
		if !g.Take(1) {
			t.Fatalf("call %d refused too early", i+1)
		}
	}
	if g.Take(1) {
		t.Fatal("call 96 should be refused (95% of 100)")
	}

	// 23:59 + 2 min = 00:01 on Dec 9 in Chicago: a new day.
	now = now.Add(2 * time.Minute)
	if !g.Take(1) {
		t.Fatal("new Chicago day should reset the count")
	}
	if day, calls, _ := g.Snapshot(); day != "2026-12-09" || calls != 1 {
		t.Errorf("got %s/%d", day, calls)
	}
}

func TestGuardRestoreOnlySameDay(t *testing.T) {
	now := time.Date(2026, 12, 8, 12, 0, 0, 0, chicago)
	g := NewGuard(1000, chicago, func() time.Time { return now })
	g.Restore("2026-12-07", 900) // yesterday: ignored
	if _, calls, _ := g.Snapshot(); calls != 0 {
		t.Errorf("yesterday's count leaked in: %d", calls)
	}
	g.Restore("2026-12-08", 900)
	if _, calls, _ := g.Snapshot(); calls != 900 {
		t.Errorf("today's count not restored: %d", calls)
	}
	g.Exhaust()
	if g.Take(1) {
		t.Error("exhausted guard should refuse")
	}
}
