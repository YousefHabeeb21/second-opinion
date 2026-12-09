// Package cta talks to the CTA Train Tracker API and decodes its JSON.
//
// Fetching and parsing are separate on purpose: the raw response bytes can be recorded to disk and
// later replayed through exactly the same parser.
package cta

import (
	"bytes"
	"encoding/json"
	"fmt"
	"strconv"
)

// Str is a JSON value CTA may send as a string, a number or null. It always decodes to a string.
type Str string

// UnmarshalJSON is called by encoding/json for every Str field: that's how a type customises decoding.
func (s *Str) UnmarshalJSON(b []byte) error {
	b = bytes.TrimSpace(b)
	switch {
	case bytes.Equal(b, []byte("null")):
		*s = ""
	case len(b) > 0 && b[0] == '"':
		var v string
		if err := json.Unmarshal(b, &v); err != nil {
			return err
		}
		*s = Str(v)
	default: // a bare number or boolean
		*s = Str(b)
	}
	return nil
}

// Bool reports CTA's "1"/"0" flags as true/false.
func (s Str) Bool() bool { return s == "1" || s == "true" }

// OneOrMany decodes either a single JSON object or an array of them into a slice. XML-to-JSON APIs
// like CTA's often send one item as a bare object.
type OneOrMany[T any] []T

func (o *OneOrMany[T]) UnmarshalJSON(b []byte) error {
	b = bytes.TrimSpace(b)
	if len(b) == 0 || bytes.Equal(b, []byte("null")) {
		*o = nil
		return nil
	}
	if b[0] == '[' {
		var many []T
		if err := json.Unmarshal(b, &many); err != nil {
			return err
		}
		*o = many
		return nil
	}
	var one T
	if err := json.Unmarshal(b, &one); err != nil {
		return err
	}
	*o = []T{one}
	return nil
}

// Train is one train in a Locations (ttpositions) response.
type Train struct {
	RunNumber         Str `json:"rn"`
	DestinationStopID Str `json:"destSt"`
	DestinationName   Str `json:"destNm"`
	Direction         Str `json:"trDr"`
	NextStationID     Str `json:"nextStaId"`
	NextStopID        Str `json:"nextStpId"`
	NextStationName   Str `json:"nextStaNm"`
	PredictedAt       Str `json:"prdt"`
	ArrivalAt         Str `json:"arrT"`
	IsApproaching     Str `json:"isApp"`
	IsDelayed         Str `json:"isDly"`
	Lat               Str `json:"lat"`
	Lon               Str `json:"lon"`
	Heading           Str `json:"heading"`
}

// RouteTrains is one route's block in a Locations response.
type RouteTrains struct {
	Name   Str              `json:"@name"`
	Trains OneOrMany[Train] `json:"train"`
}

// PositionsResponse is the whole Locations response.
type PositionsResponse struct {
	CTATT struct {
		Timestamp Str                    `json:"tmst"`
		ErrCode   Str                    `json:"errCd"`
		ErrName   Str                    `json:"errNm"`
		Routes    OneOrMany[RouteTrains] `json:"route"`
	} `json:"ctatt"`
}

// ETA is one prediction in an Arrivals (ttarrivals) response.
type ETA struct {
	StationID         Str `json:"staId"`
	StopID            Str `json:"stpId"`
	StationName       Str `json:"staNm"`
	StopDescription   Str `json:"stpDe"`
	RunNumber         Str `json:"rn"`
	Route             Str `json:"rt"`
	DestinationStopID Str `json:"destSt"`
	DestinationName   Str `json:"destNm"`
	Direction         Str `json:"trDr"`
	PredictedAt       Str `json:"prdt"`
	ArrivalAt         Str `json:"arrT"`
	IsApproaching     Str `json:"isApp"`
	IsScheduled       Str `json:"isSch"`
	IsDelayed         Str `json:"isDly"`
	IsFault           Str `json:"isFlt"`
	Lat               Str `json:"lat"`
	Lon               Str `json:"lon"`
	Heading           Str `json:"heading"`
}

// ArrivalsResponse is the whole Arrivals response.
type ArrivalsResponse struct {
	CTATT struct {
		Timestamp Str            `json:"tmst"`
		ErrCode   Str            `json:"errCd"`
		ErrName   Str            `json:"errNm"`
		ETAs      OneOrMany[ETA] `json:"eta"`
	} `json:"ctatt"`
}

// APIError is CTA saying no (errCd other than 0).
type APIError struct {
	Code int
	Name string
}

func (e *APIError) Error() string { return fmt.Sprintf("cta error %d: %s", e.Code, e.Name) }

// Codes from the Train Tracker docs that change what ingest does.
const (
	ErrInvalidKey    = 101 // stop: the key is wrong or inactive
	ErrDailyLimitHit = 102 // pause until midnight Chicago time
)

func checkErr(code, name Str) error {
	if code == "" || code == "0" {
		return nil
	}
	n, err := strconv.Atoi(string(code))
	if err != nil {
		n = -1
	}
	return &APIError{Code: n, Name: string(name)}
}

// ParsePositions decodes a Locations body. A CTA error code comes back as *APIError.
func ParsePositions(body []byte) (PositionsResponse, error) {
	var r PositionsResponse
	if err := json.Unmarshal(body, &r); err != nil {
		return r, fmt.Errorf("decode positions: %w", err)
	}
	return r, checkErr(r.CTATT.ErrCode, r.CTATT.ErrName)
}

// ParseArrivals decodes an Arrivals body. A CTA error code comes back as *APIError.
func ParseArrivals(body []byte) (ArrivalsResponse, error) {
	var r ArrivalsResponse
	if err := json.Unmarshal(body, &r); err != nil {
		return r, fmt.Errorf("decode arrivals: %w", err)
	}
	return r, checkErr(r.CTATT.ErrCode, r.CTATT.ErrName)
}
