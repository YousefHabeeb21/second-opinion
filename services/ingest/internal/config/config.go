// Package config reads every setting from environment variables into one validated Config.
//
// Nothing else in the ingest service reads the environment. If a setting is missing or wrong, the
// service refuses to start and lists *every* problem at once (not just the first).
package config

import (
	"errors"
	"fmt"
	"slices"
	"strconv"
	"strings"
	"time"
)

// ValidRoutes are the CTA "L" route codes (Train Tracker API docs).
var ValidRoutes = []string{"Red", "Blue", "Brn", "G", "Org", "P", "Pink", "Y"}

// Config is everything the ingest service needs. Fields map 1:1 to env vars (docs/design.md C8).
type Config struct {
	AppEnv         string        // APP_ENV: dev | hybrid | prod
	AWSRegion      string        // AWS_REGION
	AWSEndpointURL string        // AWS_ENDPOINT_URL: only shown in the banner; the AWS SDK reads it itself
	DataSource     string        // DATA_SOURCE: live | replay
	CTAAPIKey      string        // CTA_API_KEY: secret, required when live
	CTABaseURL     string        // CTA_API_BASE_URL
	Routes         []string      // CTA_ROUTES
	PositionsEvery time.Duration // POSITIONS_POLL_SECONDS
	ArrivalsEvery  time.Duration // ARRIVALS_POLL_SECONDS
	ScoredStations []string      // SCORED_STATIONS
	DailyCallLimit int           // CTA_DAILY_CALL_LIMIT
	ReplayPath     string        // REPLAY_PATH
	ReplaySpeed    float64       // REPLAY_SPEED
	RecordPath     string        // RECORD_PATH: empty = don't record raw CTA responses
	StreamName     string        // CTA_EVENTS_STREAM
	StatusTable    string        // STATUS_TABLE_NAME
	DeadLetterPath string        // DEAD_LETTER_PATH
	HealthPort     int           // HEALTH_PORT
}

// Load builds a Config from getenv (pass os.Getenv; tests pass a map lookup).
func Load(getenv func(string) string) (Config, error) {
	var errs []error
	req := func(name string) string {
		v := strings.TrimSpace(getenv(name))
		if v == "" {
			errs = append(errs, fmt.Errorf("%s is required", name))
		}
		return v
	}
	num := func(name string) int {
		raw := req(name)
		if raw == "" {
			return 0
		}
		n, err := strconv.Atoi(raw)
		if err != nil || n <= 0 {
			errs = append(errs, fmt.Errorf("%s must be a positive whole number, got %q", name, raw))
		}
		return n
	}

	c := Config{
		AppEnv:         req("APP_ENV"),
		AWSRegion:      req("AWS_REGION"),
		AWSEndpointURL: strings.TrimSpace(getenv("AWS_ENDPOINT_URL")),
		DataSource:     req("DATA_SOURCE"),
		CTAAPIKey:      strings.TrimSpace(getenv("CTA_API_KEY")),
		CTABaseURL:     strings.TrimRight(req("CTA_API_BASE_URL"), "/"),
		Routes:         splitList(req("CTA_ROUTES")),
		PositionsEvery: time.Duration(num("POSITIONS_POLL_SECONDS")) * time.Second,
		ArrivalsEvery:  time.Duration(num("ARRIVALS_POLL_SECONDS")) * time.Second,
		ScoredStations: splitList(getenv("SCORED_STATIONS")),
		DailyCallLimit: num("CTA_DAILY_CALL_LIMIT"),
		ReplayPath:     strings.TrimSpace(getenv("REPLAY_PATH")),
		RecordPath:     strings.TrimSpace(getenv("RECORD_PATH")),
		StreamName:     req("CTA_EVENTS_STREAM"),
		StatusTable:    req("STATUS_TABLE_NAME"),
		DeadLetterPath: req("DEAD_LETTER_PATH"),
		HealthPort:     num("HEALTH_PORT"),
	}

	if c.AppEnv != "" && !slices.Contains([]string{"dev", "hybrid", "prod"}, c.AppEnv) {
		errs = append(errs, fmt.Errorf("APP_ENV must be dev, hybrid or prod, got %q", c.AppEnv))
	}
	for _, r := range c.Routes {
		if !slices.Contains(ValidRoutes, r) {
			errs = append(errs, fmt.Errorf("CTA_ROUTES: unknown route %q (valid: %s)", r, strings.Join(ValidRoutes, ",")))
		}
	}
	if len(c.Routes) > 8 {
		errs = append(errs, errors.New("CTA_ROUTES: the Locations API takes at most 8 routes per call"))
	}
	for _, s := range c.ScoredStations {
		if n, err := strconv.Atoi(s); err != nil || n < 40000 || n > 49999 {
			errs = append(errs, fmt.Errorf("SCORED_STATIONS: %q is not a station ID (40000-49999)", s))
		}
	}
	if c.HealthPort > 65535 {
		errs = append(errs, fmt.Errorf("HEALTH_PORT must be 1-65535, got %d", c.HealthPort))
	}

	switch c.DataSource {
	case "live":
		if c.CTAAPIKey == "" {
			errs = append(errs, errors.New("CTA_API_KEY is required when DATA_SOURCE=live (put it in .env.dev.local)"))
		}
	case "replay":
		if c.ReplayPath == "" {
			errs = append(errs, errors.New("REPLAY_PATH is required when DATA_SOURCE=replay"))
		}
		raw := strings.TrimSpace(getenv("REPLAY_SPEED"))
		speed, err := strconv.ParseFloat(raw, 64)
		if err != nil || speed <= 0 {
			errs = append(errs, fmt.Errorf("REPLAY_SPEED must be a number above 0, got %q", raw))
		}
		c.ReplaySpeed = speed
	case "":
	default:
		errs = append(errs, fmt.Errorf("DATA_SOURCE must be live or replay, got %q", c.DataSource))
	}

	// errors.Join returns nil when errs is empty.
	return c, errors.Join(errs...)
}

// Banner is the one-line startup summary. The CTA key is masked.
func (c Config) Banner() string {
	endpoint := c.AWSEndpointURL
	if endpoint == "" {
		endpoint = "AWS " + c.AWSRegion
	}
	src := c.DataSource
	if c.DataSource == "replay" {
		src = fmt.Sprintf("replay(%s @ %gx)", c.ReplayPath, c.ReplaySpeed)
	}
	rec := "off"
	if c.RecordPath != "" {
		rec = c.RecordPath
	}
	return fmt.Sprintf("[ingest] APP_ENV=%s | source=%s | key=%s | routes=%d | stations=%d | stream=%s @ %s | record=%s",
		c.AppEnv, src, Mask(c.CTAAPIKey), len(c.Routes), len(c.ScoredStations), c.StreamName, endpoint, rec)
}

// Mask hides a secret but shows enough to recognise which key is loaded.
func Mask(secret string) string {
	switch {
	case secret == "":
		return "(none)"
	case len(secret) <= 6:
		return "***"
	default:
		return secret[:2] + "***" + secret[len(secret)-2:]
	}
}

func splitList(s string) []string {
	var out []string
	for _, part := range strings.Split(s, ",") {
		if p := strings.TrimSpace(part); p != "" {
			out = append(out, p)
		}
	}
	return out
}
