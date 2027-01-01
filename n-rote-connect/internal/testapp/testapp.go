// Package testapp is the application behind the test page: it exchanges the
// 32 byte telegram with the PLC block NRC_Demo32 and records what happens.
package testapp

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"sync"
	"time"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/catalog"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/demo32"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/image"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/ipc"
)

const (
	period       = 10 * time.Millisecond
	ackTimeout   = 2 * time.Second
	settle       = time.Second // values must be echoed this long after a change
	maxEvents    = 500
	testModeTime = 10 * time.Minute
)

// Errors of the operator's requests.
var (
	ErrTestModeOff = errors.New("nejdřív zapněte testovací režim")
	ErrNoPLC       = errors.New("PLC není připojené nebo neposílá platná data")
	ErrPending     = errors.New("předchozí povel ještě čeká na potvrzení")
	ErrBadCommand  = errors.New("neznámý povel")
)

// Event is an entry of the record.
type Event struct {
	Time time.Time `json:"time"`
	Kind string    `json:"kind"` // ok, info, warn, error
	Text string    `json:"text"`
}

// Counters summarize the test.
type Counters struct {
	Sent        int `json:"sent"`
	Done        int `json:"done"`
	NotExecuted int `json:"not_executed"`
	Lost        int `json:"lost"` // no answer, or the connection ended
	Outages     int `json:"outages"`
}

// Number is a REAL; JSON has no form for NaN and infinity, which a wrong
// address in the PLC easily produces.
type Number float32

// MarshalJSON implements json.Marshaler.
func (n Number) MarshalJSON() ([]byte, error) {
	if f := float64(n); math.IsNaN(f) || math.IsInf(f, 0) {
		return []byte("null"), nil
	}
	return json.Marshal(float32(n))
}

// Telegram is one direction of the exchange for display.
type Telegram struct {
	Life uint16 `json:"life"`
	Seq  uint16 `json:"seq"`
	Real Number `json:"real"`
	DInt int32  `json:"dint"`
	Hex  string `json:"hex"` // the whole telegram
}

// State is what the page shows.
type State struct {
	Adapter   bool            `json:"adapter"` // the service answers
	Error     string          `json:"error,omitempty"`
	Connected bool            `json:"connected"`
	Run       bool            `json:"run"`
	Valid     bool            `json:"valid"`
	EchoOK    bool            `json:"echo_ok"`
	TestMode  bool            `json:"test_mode"`
	TestUntil *time.Time      `json:"test_until,omitempty"`
	Pending   bool            `json:"pending"`
	ToPLC     Telegram        `json:"to_plc"`
	FromPLC   Telegram        `json:"from_plc"`
	Counters  Counters        `json:"counters"`
	Status    json.RawMessage `json:"status,omitempty"`
	Events    []Event         `json:"events"`
	Now       time.Time       `json:"now"`
}

// App is the test application.
type App struct {
	socket string

	mu   sync.Mutex
	to   demo32.ToPLC
	from demo32.ToPi
	s    State

	seq     uint16
	code    uint16
	since   time.Time // of the pending command
	changed time.Time // of the values
	until   time.Time // end of the test mode
	lostAt  time.Time
	summary time.Time
	differs bool // reported: the PLC returns other values
	record  func(Event)
}

// New creates the application for the socket of the adapter.
// record receives every event, for a permanent record; nil drops them.
func New(socket string, record func(Event)) *App {
	if record == nil {
		record = func(Event) {}
	}
	a := &App{socket: socket, changed: time.Now(), record: record}
	a.to = demo32.ToPLC{Version: demo32.Version, Real: 21.5, DInt: -123456}
	for i := range a.to.Bytes {
		a.to.Bytes[i] = byte(i)
	}
	return a
}

// State returns a copy of the state.
func (a *App) State() State {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.expire(time.Now())
	s := a.s
	s.Now = time.Now()
	s.Events = append([]Event{}, a.s.Events...)
	s.ToPLC = Telegram{a.to.Life, a.to.CmdSeq, Number(a.to.Real), a.to.DInt, hex.EncodeToString(a.to.Encode())}
	s.FromPLC = Telegram{a.from.Life, a.from.AckSeq, Number(a.from.Real), a.from.DInt, hex.EncodeToString(a.from.Encode())}
	if s.TestMode {
		t := a.until
		s.TestUntil = &t
	}
	return s
}

// SetTestMode allows or forbids commands and changed values. It ends by
// itself after ten minutes.
func (a *App) SetTestMode(on bool) {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.until = time.Now().Add(testModeTime)
	if on != a.s.TestMode {
		a.s.TestMode = on
		if on {
			a.event("warn", "Testovací režim zapnutý")
		} else {
			a.event("info", "Testovací režim vypnutý")
		}
	}
}

func (a *App) expire(now time.Time) {
	if a.s.TestMode && now.After(a.until) {
		a.s.TestMode = false
		a.event("info", "Testovací režim se po 10 minutách sám vypnul")
	}
}

// Command sends a command once.
func (a *App) Command(code uint16) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	now := time.Now()
	a.expire(now)
	switch {
	case code != 1 && code != 2:
		return ErrBadCommand
	case !a.s.TestMode:
		return ErrTestModeOff
	case !a.s.Valid:
		return ErrNoPLC
	case a.s.Pending:
		return ErrPending
	}
	a.seq = a.seq%65535 + 1
	a.code, a.since, a.s.Pending = code, now, true
	a.s.Counters.Sent++
	return nil
}

// SetValues changes the values the PLC has to echo.
func (a *App) SetValues(r float32, d int32) error {
	a.mu.Lock()
	defer a.mu.Unlock()
	a.expire(time.Now())
	if !a.s.TestMode {
		return ErrTestModeOff
	}
	a.to.Real, a.to.DInt, a.changed = r, d, time.Now()
	a.s.EchoOK, a.differs = false, false // until the PLC returns the new values
	a.event("info", fmt.Sprintf("Posílám REAL %g a DINT %d", r, d))
	return nil
}

func (a *App) event(kind, text string) {
	e := Event{time.Now(), kind, text}
	a.record(e)
	a.s.Events = append(a.s.Events, e)
	if n := len(a.s.Events) - maxEvents; n > 0 {
		a.s.Events = append([]Event{}, a.s.Events[n:]...)
	}
}

// Run exchanges telegrams until ctx ends and reconnects to the adapter.
func (a *App) Run(ctx context.Context) {
	for ctx.Err() == nil {
		err := a.exchange(ctx)
		if ctx.Err() != nil {
			return
		}
		a.mu.Lock()
		if a.s.Adapter || a.s.Error != err.Error() {
			a.event("error", "Služba PROFINET neodpovídá: "+err.Error())
		}
		a.setConnection(image.Snapshot{}, "")
		a.drop("Povel %d zahozen: služba PROFINET neodpovídá")
		a.s.Adapter, a.s.Error, a.s.Status = false, err.Error(), nil
		a.mu.Unlock()
		select {
		case <-ctx.Done():
		case <-time.After(time.Second):
		}
	}
}

func (a *App) exchange(ctx context.Context) error {
	c, err := ipc.Dial(a.socket)
	if err != nil {
		return err
	}
	defer c.Close()
	t := time.NewTicker(period)
	defer t.Stop()
	var statusAt time.Time
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-t.C:
		}
		sn, err := c.Read()
		if err != nil {
			return err
		}
		var status json.RawMessage
		if time.Since(statusAt) > 500*time.Millisecond || sn.Connected != a.connected() {
			statusAt = time.Now()
			if status, err = c.Status(); err != nil {
				return err
			}
		}
		slot, data, err := a.step(sn, status)
		if err != nil {
			return err
		}
		switch err := c.Write(slot, data); {
		case errors.Is(err, image.ErrStaleSession):
			a.mu.Lock()
			a.drop("Povel %d zahozen: PLC se odpojilo nebo přepnulo RUN/STOP")
			a.mu.Unlock()
		case err != nil:
			return err
		}
	}
}

func (a *App) connected() bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.s.Connected
}

// drop discards the pending command; text contains a verb for its code.
func (a *App) drop(text string) {
	if a.s.Pending {
		a.s.Pending = false
		a.s.Counters.Lost++
		a.event("warn", fmt.Sprintf(text, a.code))
	}
}

func (a *App) setConnection(sn image.Snapshot, reason string) {
	now := time.Now()
	switch {
	case sn.Connected && !a.s.Connected:
		text := "PLC připojeno"
		if !a.lostAt.IsZero() {
			text = fmt.Sprintf("PLC připojeno, výpadek trval %.1f s", now.Sub(a.lostAt).Seconds())
		}
		a.event("ok", text)
	case !sn.Connected && a.s.Connected:
		a.lostAt = now
		a.s.Counters.Outages++
		if reason != "" {
			reason = " (" + reason + ")"
		}
		a.event("error", "Spojení s PLC přerušeno"+reason)
	}
	if sn.Connected && sn.Run != a.s.Run {
		if sn.Run {
			a.event("ok", "PLC je v RUN")
		} else {
			a.event("warn", "PLC je ve STOP")
		}
	}
	a.s.Connected, a.s.Run = sn.Connected, sn.Connected && sn.Run
	if !a.s.Run {
		a.s.Valid, a.s.EchoOK = false, false
	}
}

// summarize records the timing once a minute, for tests over hours. The page
// does not list it.
func (a *App) summarize(now time.Time, status json.RawMessage) {
	if now.Sub(a.summary) < time.Minute {
		return
	}
	var s struct {
		Cycle    int64  `json:"cycle_us"`
		Losses   uint64 `json:"losses"`
		Received uint64 `json:"frames_received"`
		Interval struct {
			N   uint64 `json:"samples"`
			P50 int64  `json:"p50_us"`
			P99 int64  `json:"p99_us"`
			Max int64  `json:"max_ever_us"`
		} `json:"rx_interval"`
	}
	if json.Unmarshal(status, &s) != nil || !a.s.Connected || s.Interval.N == 0 {
		return
	}
	a.summary = now
	a.record(Event{now, "stat", fmt.Sprintf("cyklus %d us, interval medián %d, P99 %d, nejdelší %d us, přijato %d, výpadky %d",
		s.Cycle, s.Interval.P50, s.Interval.P99, s.Interval.Max, s.Received, s.Losses)})
}

func find(sn image.Snapshot, name string) int {
	best := 0
	for n, s := range sn.Slots {
		if s.Type == name && (best == 0 || n < best) {
			best = n
		}
	}
	return best
}

// step evaluates a snapshot and returns the next telegram.
func (a *App) step(sn image.Snapshot, status json.RawMessage) (int, []byte, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	now := time.Now()
	in, out := find(sn, "IN_32B"), find(sn, "OUT_32B")
	if in == 0 || out == 0 {
		return 0, nil, errors.New("v profinet.json chybí modul IN_32B nebo OUT_32B")
	}
	a.expire(now)
	if !a.s.Adapter {
		a.event("ok", "Služba PROFINET běží")
	}
	a.s.Adapter, a.s.Error = true, ""
	var info struct {
		Reason string `json:"last_lost_reason"`
	}
	if status != nil {
		a.s.Status = status
		a.summarize(now, status)
		_ = json.Unmarshal(status, &info)
	}
	a.setConnection(sn, info.Reason)
	o := sn.Slots[out]
	t := &a.to
	if o.Valid && o.Dir == catalog.Output && len(o.Data) == demo32.Size {
		p := demo32.DecodeToPi(o.Data)
		valid := p.Version == demo32.Version
		if valid && !a.s.Valid {
			a.event("ok", "Blok NRC_Demo32 v PLC odpovídá")
			a.changed, a.differs = now, false
		}
		a.s.Valid, a.from = valid, p
		echo := valid && p.Real == t.Real && p.DInt == t.DInt && p.Bytes == t.Bytes && t.Life-p.LifeEcho < 100
		switch {
		case echo && !a.s.EchoOK:
			a.differs = false
			a.event("ok", "PLC vrátilo stejné hodnoty, data souhlasí")
		case valid && !echo && !a.differs && now.Sub(a.changed) > settle:
			a.differs = true
			a.event("error", "PLC vrací jiné hodnoty, než posíláme")
		}
		a.s.EchoOK = echo
		if a.s.Pending && p.AckSeq == a.seq {
			a.s.Pending = false
			switch p.AckResult {
			case demo32.ResultOK:
				a.s.Counters.Done++
				a.event("ok", fmt.Sprintf("Povel %d provedlo PLC za %d ms", a.code, now.Sub(a.since).Milliseconds()))
			case demo32.ResultNotExecuted:
				a.s.Counters.NotExecuted++
				a.event("warn", fmt.Sprintf("Povel %d PLC neprovedlo: přišel s obnovením spojení", a.code))
			default:
				a.event("error", fmt.Sprintf("Povel %d PLC odmítlo, výsledek %d", a.code, p.AckResult))
			}
		}
	} else {
		a.s.Valid, a.s.EchoOK = false, false
	}
	if a.s.Pending && now.Sub(a.since) > ackTimeout {
		a.drop("Na povel %d PLC neodpovědělo")
	}
	t.Life++
	t.LifeEcho, t.CmdSeq, t.CmdCode = a.from.Life, a.seq, 0
	if a.s.Pending {
		t.CmdCode = a.code
	}
	return in, t.Encode(), nil
}
