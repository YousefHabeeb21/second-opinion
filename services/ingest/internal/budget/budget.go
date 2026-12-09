// Package budget keeps ingest under CTA's daily API limit (100,000 calls/day).
//
// Two layers:
//  1. Before starting, CheckPlan refuses a polling schedule that would use more than 90% of the limit.
//  2. While running, Guard counts every call and stops calling at 95%, until midnight in Chicago
//     (when CTA resets the count). The count is saved in the heartbeat, so a restart doesn't reset it.
package budget

import (
	"fmt"
	"math"
	"sync"
	"time"
)

const (
	PlanMaxShare            = 0.90 // refuse to start above this share of the limit
	StopShare               = 0.95 // stop calling for the day at this share
	StationsPerArrivalsCall = 4
)

// PlannedDaily is how many calls a day the schedule makes: one Locations call per positions tick
// (all routes in one call) plus ceil(stations/4) Arrivals calls per arrivals tick.
func PlannedDaily(positionsEvery, arrivalsEvery time.Duration, stations int) int {
	day := 24 * time.Hour
	positions := int(day / positionsEvery)
	arrivalCalls := int(math.Ceil(float64(stations) / StationsPerArrivalsCall))
	return positions + int(day/arrivalsEvery)*arrivalCalls
}

// CheckPlan returns an error if the planned calls exceed 90% of the limit.
func CheckPlan(planned, limit int) error {
	if float64(planned) > PlanMaxShare*float64(limit) {
		return fmt.Errorf("polling plan needs %d calls/day, over %.0f%% of the %d limit: slow the polling or score fewer stations",
			planned, PlanMaxShare*100, limit)
	}
	return nil
}

// Guard counts calls per Chicago day. It is safe to use from several goroutines.
type Guard struct {
	mu    sync.Mutex // protects the fields below
	limit int
	day   string
	calls int
	loc   *time.Location
	now   func() time.Time
}

// NewGuard makes a Guard. loc is CTA's timezone; now is time.Now (tests pass a fake clock).
func NewGuard(limit int, loc *time.Location, now func() time.Time) *Guard {
	return &Guard{limit: limit, loc: loc, now: now}
}

// Take reserves n calls. It returns false, and reserves nothing, if that would pass 95% of the limit.
func (g *Guard) Take(n int) bool {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.roll()
	if float64(g.calls+n) > StopShare*float64(g.limit) {
		return false
	}
	g.calls += n
	return true
}

// Exhaust marks today's budget as used up (CTA told us the limit was hit).
func (g *Guard) Exhaust() {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.roll()
	g.calls = g.limit
}

// Restore loads a saved count. It only applies if the saved day is today.
func (g *Guard) Restore(day string, calls int) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.roll()
	if day == g.day && calls > g.calls {
		g.calls = calls
	}
}

// Snapshot returns the current Chicago day and calls used so far.
func (g *Guard) Snapshot() (day string, calls, limit int) {
	g.mu.Lock()
	defer g.mu.Unlock()
	g.roll()
	return g.day, g.calls, g.limit
}

// roll starts a new count when the Chicago date changes. Callers must hold g.mu.
func (g *Guard) roll() {
	today := g.now().In(g.loc).Format("2006-01-02")
	if today != g.day {
		g.day, g.calls = today, 0
	}
}
