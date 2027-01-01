package adapter

import (
	"testing"
	"time"
)

func TestTxCheck(t *testing.T) {
	var c txCheck
	now := time.Now()
	step := func(d time.Duration, conn, sent uint64, want bool) {
		t.Helper()
		now = now.Add(d)
		if got := c.alive(conn, sent, now); got != want {
			t.Fatalf("connection %d, sent %d: %v", conn, sent, got)
		}
	}
	step(0, 0, 0, true)
	step(time.Hour, 0, 0, true) // no PLC
	step(time.Second, 1, 10, true)
	step(time.Second, 1, 10, true)
	step(2*time.Second, 1, 10, false) // connected, nothing leaves
	step(time.Second, 1, 11, true)
	step(3*time.Second, 2, 11, true) // new connection
	step(3*time.Second, 2, 11, false)
	step(time.Second, 0, 11, true)
}
