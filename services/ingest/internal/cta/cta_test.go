package cta

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

const positionsBody = `{"ctatt":{"tmst":"2026-12-08T17:05:30","errCd":"0","errNm":null,"route":[
 {"@name":"red","train":[
  {"rn":"812","destSt":"30173","destNm":"Howard","trDr":"1","nextStaId":"41400","nextStpId":"30269",
   "nextStaNm":"Roosevelt","prdt":"2026-12-08T17:05:10","arrT":"2026-12-08T17:06:10","isApp":"0","isDly":"0",
   "flags":null,"lat":"41.86","lon":"-87.62","heading":"358"},
  {"rn":"813","destSt":"30089","destNm":"95th/Dan Ryan","trDr":5,"nextStaId":"41000","nextStpId":"30193",
   "nextStaNm":"Cermak-Chinatown","prdt":"20261208 17:05:20","arrT":"20261208 17:07:00","isApp":"1","isDly":"0",
   "flags":null,"lat":"","lon":"","heading":""}]},
 {"@name":"y","train":{"rn":"601","destSt":"30106","destNm":"Skokie","trDr":"1","nextStaId":"41680",
   "nextStpId":"30297","nextStaNm":"Oakton-Skokie","prdt":"2026-12-08T17:05:00","arrT":"2026-12-08T17:08:00",
   "isApp":"0","isDly":"1","lat":"42.02","lon":"-87.74","heading":"300"}},
 {"@name":"p"}]}}`

func TestParsePositionsHandlesOddShapes(t *testing.T) {
	r, err := ParsePositions([]byte(positionsBody))
	if err != nil {
		t.Fatal(err)
	}
	routes := r.CTATT.Routes
	if len(routes) != 3 {
		t.Fatalf("want 3 routes, got %d", len(routes))
	}
	if n := len(routes[0].Trains); n != 2 {
		t.Errorf("red: want 2 trains, got %d", n)
	}
	if n := len(routes[1].Trains); n != 1 {
		t.Errorf("yellow sent one train as an object: want 1, got %d", n)
	}
	if n := len(routes[2].Trains); n != 0 {
		t.Errorf("purple has no trains: want 0, got %d", n)
	}
	if got := routes[0].Trains[1].Direction; got != "5" {
		t.Errorf("numeric trDr should decode to string \"5\", got %q", got)
	}
	if !routes[1].Trains[0].IsDelayed.Bool() {
		t.Error(`isDly "1" should be true`)
	}
}

func TestParseReturnsAPIError(t *testing.T) {
	_, err := ParseArrivals([]byte(`{"ctatt":{"tmst":"2026-12-08T17:05:30","errCd":"102","errNm":"Maximum Daily CTA Train Tracker API usage exceeded."}}`))
	var apiErr *APIError // errors.As finds an error of this type anywhere in the wrap chain
	if !errors.As(err, &apiErr) || apiErr.Code != ErrDailyLimitHit {
		t.Fatalf("want APIError 102, got %v", err)
	}
}

func TestClientSendsBatchedStationsAndKey(t *testing.T) {
	var gotQuery map[string][]string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/ttarrivals.aspx" {
			t.Errorf("path %s", r.URL.Path)
		}
		gotQuery = r.URL.Query()
		_, _ = w.Write([]byte(`{"ctatt":{"errCd":"0","eta":[]}}`))
	}))
	defer srv.Close()

	c := NewClient(srv.URL+"/", "secret-key", time.Second)
	if _, err := c.Arrivals(context.Background(), []string{"40380", "41400", "41220", "41320"}); err != nil {
		t.Fatal(err)
	}
	if len(gotQuery["mapid"]) != 4 || gotQuery["key"][0] != "secret-key" || gotQuery["outputType"][0] != "JSON" {
		t.Errorf("bad query: %v", gotQuery)
	}
	if _, err := c.Arrivals(context.Background(), []string{"1", "2", "3", "4", "5"}); err == nil {
		t.Error("5 stations should be refused")
	}
}

func TestClientTimeoutDoesNotLeakKey(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		time.Sleep(200 * time.Millisecond)
	}))
	defer srv.Close()

	c := NewClient(srv.URL, "secret-key", 50*time.Millisecond)
	_, err := c.Positions(context.Background(), []string{"Red"})
	if err == nil {
		t.Fatal("want timeout error")
	}
	if strings.Contains(err.Error(), "secret-key") {
		t.Errorf("error leaks the key: %v", err)
	}
}
