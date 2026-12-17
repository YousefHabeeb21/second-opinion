package cta

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

// Client calls the Train Tracker API. One http.Client is reused so TCP/TLS connections are kept open
// between polls instead of being set up again every 15 seconds.
type Client struct {
	baseURL string
	key     string
	http    *http.Client
}

// NewClient makes a Client. timeout caps each whole request (docs/design.md C6.1: 10 s).
func NewClient(baseURL, key string, timeout time.Duration) *Client {
	return &Client{baseURL: strings.TrimRight(baseURL, "/"), key: key, http: &http.Client{Timeout: timeout}}
}

// Positions fetches every train on the given routes in one call (the API allows up to 8 routes).
// It returns the raw body; parse it with ParsePositions.
func (c *Client) Positions(ctx context.Context, routes []string) ([]byte, error) {
	q := url.Values{"rt": {strings.Join(routes, ",")}}
	return c.get(ctx, "ttpositions.aspx", q)
}

// Arrivals fetches CTA's predictions for up to 4 stations in one call.
func (c *Client) Arrivals(ctx context.Context, stationIDs []string) ([]byte, error) {
	if len(stationIDs) == 0 || len(stationIDs) > 4 {
		return nil, fmt.Errorf("arrivals takes 1-4 stations per call, got %d", len(stationIDs))
	}
	return c.get(ctx, "ttarrivals.aspx", url.Values{"mapid": stationIDs})
}

func (c *Client) get(ctx context.Context, path string, q url.Values) ([]byte, error) {
	q.Set("key", c.key)
	q.Set("outputType", "JSON")
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+"/"+path+"?"+q.Encode(), nil)
	if err != nil {
		return nil, err
	}
	resp, err := c.http.Do(req)
	if err != nil {
		// Strip the URL from the error: it contains the API key.
		return nil, fmt.Errorf("GET %s: %w", path, redact(err, c.key))
	}
	// defer runs when this function returns, whichever return it is: the body is always closed.
	defer func() { _ = resp.Body.Close() }() // read-only: a close error changes nothing
	body, err := io.ReadAll(io.LimitReader(resp.Body, 20<<20))
	if err != nil {
		return nil, fmt.Errorf("read %s: %w", path, err)
	}
	if resp.StatusCode != http.StatusOK {
		return nil, fmt.Errorf("GET %s: HTTP %d", path, resp.StatusCode)
	}
	return body, nil
}

type redactedError struct{ msg string }

func (e redactedError) Error() string { return e.msg }

func redact(err error, key string) error {
	if key == "" {
		return err
	}
	return redactedError{strings.ReplaceAll(err.Error(), key, "***")}
}
