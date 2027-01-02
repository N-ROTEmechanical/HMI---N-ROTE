// Package ipc serves the process image to local applications over a Unix
// socket. The protocol is JSON Lines; docs/api.md describes it.
//
// No client can delay the PROFINET exchange: each has its own goroutines, and
// a slow reader skips intermediate snapshots.
package ipc

import (
	"bufio"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"os"
	"strconv"
	"sync"
	"time"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/image"
)

// ProtocolVersion is the version of the messages.
const ProtocolVersion = 1

const (
	maxClients   = 16
	maxLine      = 64 * 1024
	writeTimeout = 2 * time.Second
)

// Backend is what the server needs from the adapter.
type Backend interface {
	Snapshot() image.Snapshot
	Write(owner, session uint64, data map[int][]byte) error
	Release(owner uint64)
	Status() any
}

type request struct {
	Op         string            `json:"op"`
	ID         json.RawMessage   `json:"id,omitempty"`
	Session    uint64            `json:"session"`
	Data       map[string]string `json:"data"`
	IntervalMS int               `json:"interval_ms"`
}

type slotMsg struct {
	Type  string `json:"type"`
	Dir   string `json:"dir"`
	Valid bool   `json:"valid"`
	Data  string `json:"data"`
}

type message struct {
	Event     string             `json:"ev"`
	ID        json.RawMessage    `json:"id,omitempty"`
	Version   int                `json:"version,omitempty"`
	Session   uint64             `json:"session,omitempty"`
	Connected *bool              `json:"connected,omitempty"`
	Run       *bool              `json:"run,omitempty"`
	Slots     map[string]slotMsg `json:"slots,omitempty"`
	Status    any                `json:"status,omitempty"`
	Code      string             `json:"code,omitempty"`
	Message   string             `json:"message,omitempty"`
}

// Server is the local API.
type Server struct {
	b       Backend
	l       net.Listener
	mu      sync.Mutex
	clients map[uint64]*client
	nextID  uint64
	wg      sync.WaitGroup
}

type client struct {
	id   uint64
	c    net.Conn
	wmu  sync.Mutex
	wake chan struct{}
	sub  chan time.Duration
	done chan struct{}
}

// Listen creates the socket. An old socket file is replaced, unless a server
// still answers on it.
func Listen(path string, b Backend) (*Server, error) {
	if fi, err := os.Stat(path); err == nil {
		if fi.Mode()&os.ModeSocket == 0 {
			return nil, fmt.Errorf("%s exists and is no socket", path)
		}
		if c, err := net.DialTimeout("unix", path, time.Second); err == nil {
			_ = c.Close()
			return nil, fmt.Errorf("another instance serves %s", path)
		}
		if err := os.Remove(path); err != nil {
			return nil, err
		}
	}
	l, err := net.Listen("unix", path)
	if err != nil {
		return nil, err
	}
	if err := os.Chmod(path, 0o660); err != nil {
		_ = l.Close()
		return nil, err
	}
	s := &Server{b: b, l: l, clients: map[uint64]*client{}}
	s.wg.Add(1)
	go s.accept()
	return s, nil
}

func (s *Server) accept() {
	defer s.wg.Done()
	for {
		c, err := s.l.Accept()
		if errors.Is(err, net.ErrClosed) {
			return
		}
		if err != nil {
			time.Sleep(100 * time.Millisecond) // for example out of descriptors
			continue
		}
		s.mu.Lock()
		if len(s.clients) >= maxClients {
			s.mu.Unlock()
			_ = c.Close()
			continue
		}
		s.nextID++
		cl := &client{id: s.nextID, c: c, wake: make(chan struct{}, 1), sub: make(chan time.Duration, 1), done: make(chan struct{})}
		s.clients[cl.id] = cl
		s.wg.Add(2)
		s.mu.Unlock()
		go s.read(cl)
		go s.publish(cl)
	}
}

// Notify tells the subscribers that the image changed. It never blocks.
func (s *Server) Notify() {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, c := range s.clients {
		select {
		case c.wake <- struct{}{}:
		default:
		}
	}
}

// Close ends all connections and removes the socket.
func (s *Server) Close() {
	_ = s.l.Close()
	s.mu.Lock()
	for _, c := range s.clients {
		_ = c.c.Close()
	}
	s.mu.Unlock()
	s.wg.Wait()
}

func (c *client) send(m message) error {
	b, err := json.Marshal(m)
	if err != nil {
		return err
	}
	c.wmu.Lock()
	defer c.wmu.Unlock()
	_ = c.c.SetWriteDeadline(time.Now().Add(writeTimeout))
	if _, err = c.c.Write(append(b, '\n')); err != nil {
		_ = c.c.Close() // a partial line cannot be continued
	}
	return err
}

func (s *Server) snapshot(ev string, id json.RawMessage) message {
	sn := s.b.Snapshot()
	m := message{Event: ev, ID: id, Session: sn.Session, Connected: &sn.Connected, Run: &sn.Run, Slots: map[string]slotMsg{}}
	for n, v := range sn.Slots {
		m.Slots[strconv.Itoa(n)] = slotMsg{v.Type, string(v.Dir), v.Valid, hex.EncodeToString(v.Data)}
	}
	return m
}

func (s *Server) read(c *client) {
	defer s.wg.Done()
	defer func() {
		close(c.done)
		_ = c.c.Close()
		s.b.Release(c.id)
		s.mu.Lock()
		delete(s.clients, c.id)
		s.mu.Unlock()
	}()
	hello := s.snapshot("hello", nil)
	hello.Version = ProtocolVersion
	if c.send(hello) != nil {
		return
	}
	sc := bufio.NewScanner(c.c)
	sc.Buffer(make([]byte, 4096), maxLine)
	for sc.Scan() {
		if len(sc.Bytes()) == 0 {
			continue
		}
		var r request
		if err := json.Unmarshal(sc.Bytes(), &r); err != nil {
			if c.send(message{Event: "error", Code: "bad_request", Message: err.Error()}) != nil {
				return
			}
			continue
		}
		if c.send(s.handle(c, r)) != nil {
			return
		}
	}
}

func (s *Server) handle(c *client, r request) message {
	fail := func(code string, err error) message {
		return message{Event: "error", ID: r.ID, Code: code, Message: err.Error(), Session: s.b.Snapshot().Session}
	}
	switch r.Op {
	case "read":
		return s.snapshot("snapshot", r.ID)
	case "status":
		return message{Event: "status", ID: r.ID, Status: s.b.Status()}
	case "subscribe":
		if r.IntervalMS < 0 || r.IntervalMS > 60000 {
			return fail("bad_request", errors.New("interval_ms must be 0..60000"))
		}
		select { // the newest request wins
		case <-c.sub:
		default:
		}
		c.sub <- time.Duration(r.IntervalMS) * time.Millisecond
		return message{Event: "ok", ID: r.ID}
	case "write":
		if len(r.Data) == 0 {
			return fail("bad_request", errors.New("data is missing"))
		}
		data := map[int][]byte{}
		for k, v := range r.Data {
			n, err := strconv.Atoi(k)
			if err != nil {
				return fail("bad_request", fmt.Errorf("slot %q is no number", k))
			}
			if data[n], err = hex.DecodeString(v); err != nil {
				return fail("bad_request", fmt.Errorf("slot %d: %w", n, err))
			}
		}
		if err := s.b.Write(c.id, r.Session, data); err != nil {
			for _, e := range []error{image.ErrStaleSession, image.ErrNotOwner, image.ErrBadSlot, image.ErrBadLength} {
				if errors.Is(err, e) {
					return fail(e.Error(), err)
				}
			}
			return fail("internal", err)
		}
		return message{Event: "ok", ID: r.ID}
	}
	return fail("bad_request", fmt.Errorf("unknown op %q", r.Op))
}

// publish sends snapshots to a subscriber: on every change and, with an
// interval, at least that often.
func (s *Server) publish(c *client) {
	defer s.wg.Done()
	subscribed := false
	var tick <-chan time.Time
	var ticker *time.Ticker
	defer func() {
		if ticker != nil {
			ticker.Stop()
		}
	}()
	for {
		select {
		case <-c.done:
			return
		case d := <-c.sub:
			subscribed = true
			if ticker != nil {
				ticker.Stop()
				ticker, tick = nil, nil
			}
			if d > 0 {
				ticker = time.NewTicker(d)
				tick = ticker.C
			}
		case <-c.wake:
		case <-tick:
		}
		if subscribed && c.send(s.snapshot("snapshot", nil)) != nil {
			return
		}
	}
}
