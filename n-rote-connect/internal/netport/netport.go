// Package netport wraps the raw Ethernet port for the adapter.
//
// It keeps the port alive while the interface is down: the PROFINET library
// stops reading for good after the first error.
//
// It also measures the intervals between the cyclic frames that arrive from
// the PLC. The time is taken in user space when the program reads the frame:
// it includes the scheduling delay of Linux, and is what the application
// experiences. Use a capture for the time on the wire.
package netport

import (
	"context"
	"encoding/binary"
	"errors"
	"net"
	"slices"
	"sync"
	"syscall"
	"time"

	"github.com/otfabric/go-profinet/ethernet"
	"github.com/otfabric/go-profinet/l2"
)

const (
	window = 8192
	// A longer pause is an interruption, not an interval.
	maxGap = time.Second
)

// Port wraps a Layer 2 port and watches the frames it receives.
type Port struct {
	l2.Port
	mu      sync.Mutex
	frameID uint16
	last    time.Time
	ring    []time.Duration
	next    int
	maxEver time.Duration
	total   uint64

	exists func() bool
	once   sync.Once
	failed chan struct{}
	err    error
}

// Wrap returns p as a Port. iface is the network interface behind it; when
// that is removed (a USB adapter) the port fails, since its socket does not
// move to the next one of that name. Empty for a virtual port.
func Wrap(p l2.Port, iface string) *Port {
	w := &Port{Port: p, exists: func() bool { return true }, failed: make(chan struct{})}
	if before, err := net.InterfaceByName(iface); err == nil {
		w.exists = func() bool {
			now, err := net.InterfaceByName(iface)
			return err == nil && now.Index == before.Index
		}
	}
	return w
}

// ReadFrame implements l2.Port. The kernel reports ENETDOWN once when the
// interface goes down and delivers frames again when it is back. Any other
// error is final and ends Failed.
func (p *Port) ReadFrame(ctx context.Context, b []byte) (int, error) {
	for {
		n, err := p.Port.ReadFrame(ctx, b)
		if err == nil {
			if id, ok := cyclicFrameID(b[:n]); ok {
				p.observe(id, time.Now())
			}
			return n, nil
		}
		if ctx.Err() != nil {
			return n, err
		}
		if !errors.Is(err, syscall.ENETDOWN) || !p.exists() {
			p.once.Do(func() { p.err = err; close(p.failed) })
			return n, err
		}
	}
}

// Failed is closed when the port stopped receiving for good; Err says why.
func (p *Port) Failed() <-chan struct{} { return p.failed }

// Err returns the error after Failed.
func (p *Port) Err() error { return p.err }

// JoinMulticast and LeaveMulticast implement l2.MulticastPort.
func (p *Port) JoinMulticast(g ethernet.MAC) error {
	if m, ok := p.Port.(l2.MulticastPort); ok {
		return m.JoinMulticast(g)
	}
	return nil
}

// LeaveMulticast implements l2.MulticastPort.
func (p *Port) LeaveMulticast(g ethernet.MAC) error {
	if m, ok := p.Port.(l2.MulticastPort); ok {
		return m.LeaveMulticast(g)
	}
	return nil
}

// LinkUp implements l2.LinkStater.
func (p *Port) LinkUp() bool {
	if l, ok := p.Port.(l2.LinkStater); ok {
		return l.LinkUp()
	}
	return true
}

func cyclicFrameID(b []byte) (uint16, bool) {
	o := 12
	if len(b) >= 18 && binary.BigEndian.Uint16(b[o:]) == 0x8100 {
		o += 4
	}
	if len(b) < o+4 || binary.BigEndian.Uint16(b[o:]) != 0x8892 {
		return 0, false
	}
	id := binary.BigEndian.Uint16(b[o+2:])
	return id, id >= 0x8000 && id <= 0xF7FF
}

func (p *Port) observe(id uint16, now time.Time) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if id != p.frameID {
		p.frameID, p.last = id, time.Time{}
	}
	if !p.last.IsZero() {
		if d := now.Sub(p.last); d < maxGap {
			if len(p.ring) < window {
				p.ring = append(p.ring, d)
			} else {
				p.ring[p.next] = d
				p.next = (p.next + 1) % window
			}
			p.maxEver = max(p.maxEver, d)
			p.total++
		}
	}
	p.last = now
}

// Reset starts a new measurement, for a new connection.
func (p *Port) Reset() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.last, p.ring, p.next, p.maxEver, p.total = time.Time{}, nil, 0, 0, 0
}

// Stats are the intervals of the current connection in microseconds. The
// percentiles cover the last 8192 frames, MaxEverUS the whole connection.
type Stats struct {
	Samples     uint64 `json:"samples"`
	MeanUS      int64  `json:"mean_us"`
	P50US       int64  `json:"p50_us"`
	P95US       int64  `json:"p95_us"`
	P99US       int64  `json:"p99_us"`
	MaxUS       int64  `json:"max_us"`
	MaxEverUS   int64  `json:"max_ever_us"`
	JitterP99US int64  `json:"jitter_p99_us"` // 99th percentile of |interval - nominal|
}

// Stats evaluates the measurement against the nominal cycle.
func (p *Port) Stats(nominal time.Duration) Stats {
	p.mu.Lock()
	d := slices.Clone(p.ring)
	s := Stats{Samples: p.total, MaxEverUS: p.maxEver.Microseconds()}
	p.mu.Unlock()
	if len(d) == 0 {
		return s
	}
	slices.Sort(d)
	var sum time.Duration
	dev := make([]time.Duration, len(d))
	for i, v := range d {
		sum += v
		dev[i] = (v - nominal).Abs()
	}
	slices.Sort(dev)
	s.MeanUS = (sum / time.Duration(len(d))).Microseconds()
	s.P50US, s.P95US, s.P99US = Percentile(d, 50), Percentile(d, 95), Percentile(d, 99)
	s.MaxUS = d[len(d)-1].Microseconds()
	s.JitterP99US = Percentile(dev, 99)
	return s
}

// Percentile returns the p-th percentile of sorted durations in microseconds
// (nearest rank).
func Percentile(sorted []time.Duration, p int) int64 {
	if len(sorted) == 0 {
		return 0
	}
	i := (len(sorted)*p+99)/100 - 1
	return sorted[max(i, 0)].Microseconds()
}
