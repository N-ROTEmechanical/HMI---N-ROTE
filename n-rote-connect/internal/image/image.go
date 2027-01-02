// Package image holds the process image between the applications and the
// PROFINET stack, and the rules that decide when data may be used.
//
// The rule against repeated commands: every change of the PLC connection and
// every change between RUN and STOP starts a new session. Data written for an
// earlier session are refused and never reach the PLC, so a command that was
// pending when the connection was lost or the PLC stopped is not executed
// when it returns.
package image

import (
	"errors"
	"fmt"
	"sync"
	"time"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/catalog"
)

// InterfaceVersion is the version of the STATUS module layout and of the
// meaning of the process data.
const InterfaceVersion = 1

// Bits of the STATUS module's flag octet.
const (
	FlagFresh    = 1 << 0
	FlagApp      = 1 << 1
	FlagPLCInRun = 1 << 2
)

// Error codes in the STATUS module.
const (
	ErrorNone  uint16 = 0
	ErrorNoApp uint16 = 1 // no application has written input data
	ErrorStale uint16 = 2 // an application stopped writing in time
)

// Errors of Write.
var (
	ErrStaleSession = errors.New("stale_session")
	ErrNotOwner     = errors.New("slot_in_use")
	ErrBadSlot      = errors.New("bad_slot")
	ErrBadLength    = errors.New("bad_length")
)

type slot struct {
	typ     catalog.ModuleType
	data    []byte
	good    bool
	owner   uint64
	written time.Time
	session uint64
}

// Image is the process image. Its methods are safe for concurrent use.
type Image struct {
	mu        sync.Mutex
	slots     map[int]*slot
	timeout   time.Duration
	hold      bool
	session   uint64
	conn      uint64 // identifies the PLC connection, 0 without one
	run       bool
	heartbeat uint16
	lastBeat  time.Time
}

// New creates an image. Sessions start at 1.
func New(slots map[int]string, timeout time.Duration, holdOutputs bool) (*Image, error) {
	im := &Image{slots: map[int]*slot{}, timeout: timeout, hold: holdOutputs, session: 1}
	for n, name := range slots {
		t, ok := catalog.ByName(name)
		if !ok {
			return nil, fmt.Errorf("slot %d: unknown module type %q", n, name)
		}
		im.slots[n] = &slot{typ: t, data: make([]byte, t.Bytes)}
	}
	return im, nil
}

// Write stores input data for several slots at once: all or none.
func (im *Image) Write(owner, session uint64, data map[int][]byte, now time.Time) error {
	im.mu.Lock()
	defer im.mu.Unlock()
	if session != im.session {
		return ErrStaleSession
	}
	for n, d := range data {
		s := im.slots[n]
		switch {
		case s == nil || s.typ.Dir != catalog.Input || s.typ.Name == catalog.StatusType:
			return fmt.Errorf("%w: slot %d", ErrBadSlot, n)
		case len(d) != s.typ.Bytes:
			return fmt.Errorf("%w: slot %d needs %d bytes, got %d", ErrBadLength, n, s.typ.Bytes, len(d))
		case s.owner != 0 && s.owner != owner:
			return fmt.Errorf("%w: slot %d", ErrNotOwner, n)
		}
	}
	for n, d := range data {
		s := im.slots[n]
		copy(s.data, d)
		s.owner, s.written, s.session = owner, now, session
	}
	return nil
}

// Release frees the slots of an application that disconnected; their data
// become invalid at once.
func (im *Image) Release(owner uint64) {
	im.mu.Lock()
	defer im.mu.Unlock()
	for _, s := range im.slots {
		if s.owner == owner {
			s.owner, s.session = 0, 0
			clear(s.data)
		}
	}
}

// SetConnection reports the PLC connection: a number that identifies it, or 0
// without one. A change starts a new session, also when one connection
// directly replaced another and when the PLC starts or stops.
func (im *Image) SetConnection(conn uint64, run bool) {
	im.mu.Lock()
	defer im.mu.Unlock()
	run = run && conn != 0
	if conn != im.conn || run != im.run {
		im.conn, im.run = conn, run
		im.session++
	}
	if !im.run {
		for _, s := range im.slots {
			if s.typ.Dir == catalog.Output {
				im.invalidate(s)
			}
		}
	}
}

func (im *Image) invalidate(s *slot) {
	s.good = false
	if !im.hold {
		clear(s.data)
	}
}

// SetOutput stores what the PLC sent for an output slot.
func (im *Image) SetOutput(n int, data []byte, good bool) {
	im.mu.Lock()
	defer im.mu.Unlock()
	s := im.slots[n]
	if s == nil || s.typ.Dir != catalog.Output {
		return
	}
	if !good || !im.run || len(data) != len(s.data) {
		im.invalidate(s)
		return
	}
	copy(s.data, data)
	s.good = true
}

// InputSlot is what the PROFINET stack sends to the PLC for one slot.
type InputSlot struct {
	Slot int
	Data []byte
	Good bool
}

// Inputs evaluates the freshness of every input slot and returns what may be
// sent. Without a connection nothing is fresh: the first frames of the next
// connection must not carry what an application wrote before it. Data that
// are not fresh are replaced by zeros and marked bad.
func (im *Image) Inputs(now time.Time) []InputSlot {
	im.mu.Lock()
	defer im.mu.Unlock()
	var out []InputSlot
	total, fresh, owned := 0, 0, 0
	var status []int
	for n, s := range im.slots {
		if s.typ.Dir != catalog.Input {
			continue
		}
		if s.typ.Name == catalog.StatusType {
			status = append(status, n)
			continue
		}
		total++
		if s.owner != 0 {
			owned++
		}
		s.good = im.conn != 0 && s.owner != 0 && s.session == im.session && now.Sub(s.written) <= im.timeout
		d := make([]byte, len(s.data))
		if s.good {
			fresh++
			copy(d, s.data)
		}
		out = append(out, InputSlot{n, d, s.good})
	}
	if now.Sub(im.lastBeat) >= 100*time.Millisecond {
		im.heartbeat++
		im.lastBeat = now
	}
	var flags byte
	code := ErrorNone
	switch {
	case total > 0 && owned == 0:
		code = ErrorNoApp
	case fresh < total:
		code = ErrorStale
	}
	if total > 0 && fresh == total {
		flags |= FlagFresh
	}
	if owned > 0 {
		flags |= FlagApp
	}
	if im.run {
		flags |= FlagPLCInRun
	}
	st := []byte{InterfaceVersion, flags, byte(im.heartbeat >> 8), byte(im.heartbeat), byte(code >> 8), byte(code), 0, 0}
	for _, n := range status {
		s := im.slots[n]
		copy(s.data, st)
		s.good = true
		out = append(out, InputSlot{n, append([]byte(nil), st...), true})
	}
	return out
}

// SlotView is one slot in a Snapshot.
type SlotView struct {
	Type  string
	Dir   catalog.Direction
	Data  []byte
	Valid bool
}

// Snapshot is a consistent copy of the whole image.
type Snapshot struct {
	Session   uint64
	Connected bool
	Run       bool
	Slots     map[int]SlotView
}

// Snapshot returns a consistent copy of the image.
func (im *Image) Snapshot() Snapshot {
	im.mu.Lock()
	defer im.mu.Unlock()
	s := Snapshot{Session: im.session, Connected: im.conn != 0, Run: im.run, Slots: map[int]SlotView{}}
	for n, v := range im.slots {
		s.Slots[n] = SlotView{v.typ.Name, v.typ.Dir, append([]byte(nil), v.data...), v.good}
	}
	return s
}
