// Package sdnotify reports readiness and liveness to systemd.
package sdnotify

import (
	"net"
	"os"
	"strconv"
	"time"
)

// Send sends a state such as "READY=1"; without systemd it does nothing.
func Send(state string) {
	path := os.Getenv("NOTIFY_SOCKET")
	if path == "" {
		return
	}
	c, err := net.DialUnix("unixgram", nil, &net.UnixAddr{Name: path, Net: "unixgram"})
	if err != nil {
		return
	}
	defer func() { _ = c.Close() }()
	_, _ = c.Write([]byte(state))
}

// WatchdogInterval returns how often to send "WATCHDOG=1", 0 for never.
func WatchdogInterval() time.Duration {
	us, err := strconv.ParseInt(os.Getenv("WATCHDOG_USEC"), 10, 64)
	if err != nil || us <= 0 {
		return 0
	}
	return time.Duration(us) * time.Microsecond / 3
}
