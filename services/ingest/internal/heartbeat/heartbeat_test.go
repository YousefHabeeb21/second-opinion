package heartbeat

import (
	"context"
	"testing"
	"time"

	"github.com/aws/aws-sdk-go-v2/service/dynamodb"
	"github.com/aws/aws-sdk-go-v2/service/dynamodb/types"
)

type fakeDynamo struct {
	item map[string]types.AttributeValue
}

func (f *fakeDynamo) PutItem(_ context.Context, in *dynamodb.PutItemInput, _ ...func(*dynamodb.Options)) (*dynamodb.PutItemOutput, error) {
	f.item = in.Item
	return &dynamodb.PutItemOutput{}, nil
}

func (f *fakeDynamo) GetItem(context.Context, *dynamodb.GetItemInput, ...func(*dynamodb.Options)) (*dynamodb.GetItemOutput, error) {
	return &dynamodb.GetItemOutput{Item: f.item}, nil
}

func TestStatusRoundTrip(t *testing.T) {
	store := Store{API: &fakeDynamo{}, Table: "pipeline_status"}
	want := Status{
		Component: "ingest", State: "running", DataSource: "live", CallsDay: "2026-12-08", CallsToday: 4321,
		CallBudget: 100000, RecordsPublished: 99, LastPollAt: time.Date(2026, 12, 8, 23, 0, 0, 0, time.UTC),
		UpdatedAt: time.Date(2026, 12, 8, 23, 0, 5, 0, time.UTC),
	}
	if err := store.Put(context.Background(), want); err != nil {
		t.Fatal(err)
	}
	got, found, err := store.Get(context.Background(), "ingest")
	if err != nil || !found || got != want {
		t.Errorf("round trip:\n got %+v\nwant %+v (found=%v err=%v)", got, want, found, err)
	}
}

func TestGetMissingIsNotAnError(t *testing.T) {
	_, found, err := Store{API: &fakeDynamo{}, Table: "t"}.Get(context.Background(), "ingest")
	if found || err != nil {
		t.Errorf("found=%v err=%v", found, err)
	}
}

func TestRunWritesStoppedOnShutdown(t *testing.T) {
	fd := &fakeDynamo{}
	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		Run(ctx, time.Hour, Store{API: fd, Table: "t"}, func() Status { return Status{Component: "ingest", State: "running"} }, func(error) {})
		close(done)
	}()
	time.Sleep(20 * time.Millisecond)
	cancel()
	<-done
	if v := fd.item["state"].(*types.AttributeValueMemberS).Value; v != "stopped" {
		t.Errorf("last write should say stopped, got %s", v)
	}
}
