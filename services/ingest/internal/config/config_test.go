package config

import (
	"strings"
	"testing"
	"time"
)

func devEnv() map[string]string {
	return map[string]string{
		"APP_ENV": "dev", "AWS_REGION": "us-east-2", "AWS_ENDPOINT_URL": "http://floci:4566",
		"DATA_SOURCE": "replay", "CTA_API_BASE_URL": "https://lapi.transitchicago.com/api/1.0/",
		"CTA_ROUTES": "Red,Blue,Brn,G,Org,P,Pink,Y", "POSITIONS_POLL_SECONDS": "15", "ARRIVALS_POLL_SECONDS": "60",
		"SCORED_STATIONS": "40380, 41400", "CTA_DAILY_CALL_LIMIT": "100000", "REPLAY_PATH": "fixtures/recordings",
		"REPLAY_SPEED": "10", "CTA_EVENTS_STREAM": "cta-events", "STATUS_TABLE_NAME": "pipeline_status",
		"DEAD_LETTER_PATH": "data/deadletter", "HEALTH_PORT": "8081",
	}
}

func load(env map[string]string) (Config, error) {
	return Load(func(k string) string { return env[k] })
}

func TestLoadValidDev(t *testing.T) {
	c, err := load(devEnv())
	if err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if c.PositionsEvery != 15*time.Second || len(c.Routes) != 8 || c.ScoredStations[1] != "41400" {
		t.Errorf("parsed wrong: %+v", c)
	}
	if c.CTABaseURL != "https://lapi.transitchicago.com/api/1.0" {
		t.Errorf("trailing slash not trimmed: %q", c.CTABaseURL)
	}
}

// Table-driven test: each row is one broken setting and the message we expect.
func TestLoadRejects(t *testing.T) {
	cases := []struct {
		name, key, value, want string
	}{
		{"live needs key", "DATA_SOURCE", "live", "CTA_API_KEY is required"},
		{"bad source", "DATA_SOURCE", "kafka", "DATA_SOURCE must be live or replay"},
		{"bad route", "CTA_ROUTES", "Red,Silver", `unknown route "Silver"`},
		{"bad station", "SCORED_STATIONS", "40380,30174", `"30174" is not a station ID`},
		{"zero poll", "POSITIONS_POLL_SECONDS", "0", "POSITIONS_POLL_SECONDS must be a positive"},
		{"bad env", "APP_ENV", "staging", "APP_ENV must be dev, hybrid or prod"},
		{"missing stream", "CTA_EVENTS_STREAM", "", "CTA_EVENTS_STREAM is required"},
		{"bad speed", "REPLAY_SPEED", "fast", "REPLAY_SPEED must be a number"},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			env := devEnv()
			env[tc.key] = tc.value
			_, err := load(env)
			if err == nil || !strings.Contains(err.Error(), tc.want) {
				t.Fatalf("want error containing %q, got %v", tc.want, err)
			}
		})
	}
}

func TestLoadReportsAllProblems(t *testing.T) {
	env := devEnv()
	env["CTA_EVENTS_STREAM"] = ""
	env["HEALTH_PORT"] = "abc"
	_, err := load(env)
	if err == nil || !strings.Contains(err.Error(), "CTA_EVENTS_STREAM") || !strings.Contains(err.Error(), "HEALTH_PORT") {
		t.Fatalf("want both problems listed, got %v", err)
	}
}

func TestBannerMasksKey(t *testing.T) {
	env := devEnv()
	env["DATA_SOURCE"] = "live"
	env["CTA_API_KEY"] = "abcdef1234567890"
	c, err := load(env)
	if err != nil {
		t.Fatal(err)
	}
	b := c.Banner()
	if strings.Contains(b, "abcdef1234567890") || !strings.Contains(b, "ab***90") {
		t.Errorf("key not masked: %s", b)
	}
}
