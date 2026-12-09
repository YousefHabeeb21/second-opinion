// Package heartbeat writes the ingest service's status to the DynamoDB pipeline_status table every
// minute. The dashboard's health panel reads it (via the processor), and on restart ingest reads its
// own last heartbeat to restore today's CTA call count.
package heartbeat

import (
	"context"
	"errors"
	"strconv"
	"time"

	"github.com/aws/aws-sdk-go-v2/aws"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb/types"
)

// Status is one component's row in pipeline_status.
type Status struct {
	Component           string
	State               string // running | stopped
	DataSource          string
	LastPollAt          time.Time
	CallsDay            string // Chicago date the call count belongs to
	CallsToday          int
	CallBudget          int
	RecordsPublished    int64
	RecordsDeadLettered int64
	UpdatedAt           time.Time
}

// DynamoAPI is the part of the DynamoDB client we use.
type DynamoAPI interface {
	PutItem(ctx context.Context, in *dynamodb.PutItemInput, opts ...func(*dynamodb.Options)) (*dynamodb.PutItemOutput, error)
	GetItem(ctx context.Context, in *dynamodb.GetItemInput, opts ...func(*dynamodb.Options)) (*dynamodb.GetItemOutput, error)
}

// Store reads and writes Status rows.
type Store struct {
	API   DynamoAPI
	Table string
}

func (s Store) Put(ctx context.Context, st Status) error {
	_, err := s.API.PutItem(ctx, &dynamodb.PutItemInput{TableName: aws.String(s.Table), Item: toItem(st)})
	return err
}

// Get returns the stored status; found=false if there is none yet.
func (s Store) Get(ctx context.Context, component string) (st Status, found bool, err error) {
	out, err := s.API.GetItem(ctx, &dynamodb.GetItemInput{
		TableName:      aws.String(s.Table),
		Key:            map[string]types.AttributeValue{"component": &types.AttributeValueMemberS{Value: component}},
		ConsistentRead: aws.Bool(true),
	})
	if err != nil || len(out.Item) == 0 {
		return Status{}, false, err
	}
	st, err = fromItem(out.Item)
	return st, err == nil, err
}

// Run writes snapshot() every `every` until ctx ends, then once more as "stopped".
func Run(ctx context.Context, every time.Duration, store Store, snapshot func() Status, onErr func(error)) {
	t := time.NewTicker(every)
	defer t.Stop()
	for {
		if err := store.Put(ctx, snapshot()); err != nil && ctx.Err() == nil {
			onErr(err)
		}
		select {
		case <-ctx.Done():
			final := snapshot()
			final.State = "stopped"
			// The main context is already cancelled, so use a fresh short one for the last write.
			c, cancel := context.WithTimeout(context.WithoutCancel(ctx), 3*time.Second)
			defer cancel()
			if err := store.Put(c, final); err != nil {
				onErr(err)
			}
			return
		case <-t.C:
		}
	}
}

func toItem(s Status) map[string]types.AttributeValue {
	str := func(v string) types.AttributeValue { return &types.AttributeValueMemberS{Value: v} }
	num := func(v int64) types.AttributeValue {
		return &types.AttributeValueMemberN{Value: strconv.FormatInt(v, 10)}
	}
	item := map[string]types.AttributeValue{
		"component":             str(s.Component),
		"state":                 str(s.State),
		"data_source":           str(s.DataSource),
		"calls_day":             str(s.CallsDay),
		"calls_today":           num(int64(s.CallsToday)),
		"call_budget":           num(int64(s.CallBudget)),
		"records_published":     num(s.RecordsPublished),
		"records_dead_lettered": num(s.RecordsDeadLettered),
		"updated_at":            str(s.UpdatedAt.UTC().Format(time.RFC3339)),
	}
	if !s.LastPollAt.IsZero() {
		item["last_poll_at"] = str(s.LastPollAt.UTC().Format(time.RFC3339))
	}
	return item
}

func fromItem(item map[string]types.AttributeValue) (Status, error) {
	s := func(k string) string {
		if v, ok := item[k].(*types.AttributeValueMemberS); ok {
			return v.Value
		}
		return ""
	}
	n := func(k string) int64 {
		if v, ok := item[k].(*types.AttributeValueMemberN); ok {
			x, _ := strconv.ParseInt(v.Value, 10, 64)
			return x
		}
		return 0
	}
	st := Status{
		Component: s("component"), State: s("state"), DataSource: s("data_source"), CallsDay: s("calls_day"),
		CallsToday: int(n("calls_today")), CallBudget: int(n("call_budget")),
		RecordsPublished: n("records_published"), RecordsDeadLettered: n("records_dead_lettered"),
	}
	if st.Component == "" {
		return st, errors.New("pipeline_status item has no component")
	}
	st.LastPollAt, _ = time.Parse(time.RFC3339, s("last_poll_at"))
	st.UpdatedAt, _ = time.Parse(time.RFC3339, s("updated_at"))
	return st, nil
}
