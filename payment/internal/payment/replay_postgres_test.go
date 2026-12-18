package payment

import (
	"context"
	"database/sql"
	"errors"
	"os"
	"strings"
	"testing"
	"time"

	_ "github.com/lib/pq"
)

func TestRebuildProjectionPostgres(t *testing.T) {
	dsn := os.Getenv("UNIR_PAYMENT_REPLAY_TEST_DATABASE_URL")
	if dsn == "" {
		t.Skip("set UNIR_PAYMENT_REPLAY_TEST_DATABASE_URL for an isolated, empty PostgreSQL database")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	db, err := sql.Open("postgres", dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer func() { _ = db.Close() }()
	var existing bool
	if err := db.QueryRowContext(ctx, "SELECT to_regclass('charge_projections') IS NOT NULL").Scan(&existing); err != nil || existing {
		t.Fatalf("replay requires an empty database: existing=%t err=%v", existing, err)
	}
	if err := Migrate(ctx, db); err != nil {
		t.Fatal(err)
	}
	store := NewStore(db, SimulatedPixProvider{})
	store.now = func() time.Time { return time.Date(2026, 11, 16, 15, 1, 0, 0, time.UTC) }
	originalID := "550e8400-e29b-41d4-a716-446655440002"
	secondID := "550e8400-e29b-41d4-a716-446655440012"
	secondRequest := strings.NewReplacer(originalID, secondID, "550e8400-e29b-41d4-a716-446655440001",
		"550e8400-e29b-41d4-a716-446655440011").Replace(validEnvelopeJSON)
	for _, body := range []string{validEnvelopeJSON, validEnvelopeJSON, secondRequest} {
		if err := store.Process(ctx, []byte(body)); err != nil {
			t.Fatal(err)
		}
	}
	snapshot := func(query string) string {
		t.Helper()
		var result string
		if err := db.QueryRowContext(ctx, query).Scan(&result); err != nil {
			t.Fatal(err)
		}
		return result
	}
	const projection = "SELECT jsonb_agg(to_jsonb(c) ORDER BY reference_id)::text FROM charge_projections c"
	const history = "SELECT string_agg(event_type, ',' ORDER BY aggregate_version, event_type) FROM payment_events"
	t.Run("refused_attempt_preserves_pending_charge", func(t *testing.T) {
		const payer = "keycloak-subject-123"
		const outbox = "SELECT count(*)::text FROM payment_outbox"
		before, events, messages := snapshot(projection), snapshot(history), snapshot(outbox)
		if err := store.DeclineSimulatedPaymentForUser(ctx, originalID, "another-user"); !errors.Is(err, ErrChargeForbidden) {
			t.Fatalf("expected owner check, got %v", err)
		}
		for attempt := 0; attempt < 2; attempt++ {
			if err := store.DeclineSimulatedPaymentForUser(ctx, originalID, payer); !errors.Is(err, ErrPaymentDeclined) {
				t.Fatalf("expected a refusal on attempt %d, got %v", attempt+1, err)
			}
		}
		if snapshot(projection) != before || snapshot(history) != events || snapshot(outbox) != messages {
			t.Fatal("a refusal must preserve the charge, event history and Outbox")
		}
	})
	if _, err := store.ConfirmSimulatedPayment(ctx, originalID, store.now()); err != nil {
		t.Fatal(err)
	}
	before := snapshot(projection)
	events := snapshot(history)
	if events != "ChargeCreated,ChargeCreated,PaymentConfirmed" {
		t.Fatalf("unexpected history after duplicate delivery: %s", events)
	}
	if err := store.RebuildProjection(ctx); err != nil {
		t.Fatal(err)
	}
	if after := snapshot(projection); after != before {
		t.Fatalf("projection differs after replay\nbefore: %s\nafter: %s", before, after)
	}
	if after := snapshot(history); after != events {
		t.Fatalf("event history changed during replay: %s", after)
	}
	t.Logf("replayed full projections for PENDING and PAID from %s", events)

	checkReplay := func(status string) {
		t.Helper()
		got := snapshot("SELECT string_agg(status, ',' ORDER BY status) FROM charge_projections")
		if !strings.Contains(","+got+",", ","+status+",") {
			t.Fatalf("expected %s before replay, got %s", status, got)
		}
		before, events := snapshot(projection), snapshot(history)
		if err := store.RebuildProjection(ctx); err != nil {
			t.Fatal(err)
		}
		if after := snapshot(projection); after != before || snapshot(history) != events {
			t.Fatalf("state changed after replay for %s\nbefore: %s\nafter: %s", status, before, after)
		}
		t.Logf("replayed %s with unchanged projections and event history", status)
	}
	cancelRequest := func(id string) []byte {
		return []byte(strings.NewReplacer("8e871c70-cf63-45eb-a80a-a71a7098f1ed", id,
			"86f552a1-2979-4ce0-a816-8e8f2dc3d2d1", "550e8400-e29b-41d4-a716-446655440003",
			"cf63b6b3-6d0f-4a3f-b58a-7334f4aa39dd", id).Replace(validRegistrationCancelledByEventEnvelopeJSON))
	}
	if err := store.ProcessRegistrationCancelledByEvent(ctx, cancelRequest(secondID)); err != nil {
		t.Fatal(err)
	}
	checkReplay(cancelledStatus)

	// The provider runs after the refund intent is committed, so the pending
	// state can be read and rebuilt before an outcome is recorded.
	providerFailure := errors.New("simulated provider outage")
	store.provider = replayRefundProvider{refund: func() error {
		checkReplay(refundPendingStatus)
		return providerFailure
	}}
	if err := store.ProcessRegistrationCancelledByEvent(ctx, cancelRequest(originalID)); !errors.Is(err, providerFailure) {
		t.Fatalf("expected provider failure, got %v", err)
	}
	checkReplay(refundFailedStatus)
	store.provider = SimulatedPixProvider{}
	if err := store.ProcessRegistrationCancelledByEvent(ctx, cancelRequest(originalID)); err != nil {
		t.Fatal(err)
	}
	checkReplay(refundedStatus)

	store.now = func() time.Time { return time.Date(2026, 11, 16, 15, 16, 0, 0, time.UTC) }
	expiredRequest := strings.NewReplacer(originalID, "550e8400-e29b-41d4-a716-446655440022",
		"550e8400-e29b-41d4-a716-446655440001", "550e8400-e29b-41d4-a716-446655440021").Replace(validEnvelopeJSON)
	if err := store.Process(ctx, []byte(expiredRequest)); err != nil {
		t.Fatal(err)
	}
	checkReplay(expiredStatus)
}

type replayRefundProvider struct {
	SimulatedPixProvider
	refund func() error
}

func (p replayRefundProvider) Refund(context.Context, string, ProviderRefundRequest) (ProviderRefund, error) {
	return ProviderRefund{}, p.refund()
}
