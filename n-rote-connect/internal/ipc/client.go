package ipc

import (
	"bufio"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"strconv"
	"time"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/catalog"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/image"
)

// Client is a connection to the local API for one goroutine.
type Client struct {
	c net.Conn
	r *bufio.Reader
	// Session is the session of the next Write. Write updates it when it
	// returns image.ErrStaleSession.
	Session uint64
}

// Dial connects to the adapter.
func Dial(path string) (*Client, error) {
	c, err := net.DialTimeout("unix", path, time.Second)
	if err != nil {
		return nil, err
	}
	cl := &Client{c: c, r: bufio.NewReader(c)}
	m, err := cl.receive()
	if err == nil && (m.Event != "hello" || m.Version != ProtocolVersion) {
		err = fmt.Errorf("unexpected greeting %q, version %d", m.Event, m.Version)
	}
	if err != nil {
		_ = c.Close()
		return nil, err
	}
	cl.Session = m.Session
	return cl, nil
}

// Close ends the connection.
func (c *Client) Close() { _ = c.c.Close() }

type answer struct {
	message
	Status json.RawMessage `json:"status"`
}

func (c *Client) receive() (a answer, err error) {
	_ = c.c.SetReadDeadline(time.Now().Add(2 * time.Second))
	line, err := c.r.ReadBytes('\n')
	if err != nil {
		return a, err
	}
	return a, json.Unmarshal(line, &a)
}

func (c *Client) do(r request) (answer, error) {
	b, err := json.Marshal(r)
	if err != nil {
		return answer{}, err
	}
	_ = c.c.SetWriteDeadline(time.Now().Add(2 * time.Second))
	if _, err := c.c.Write(append(b, '\n')); err != nil {
		return answer{}, err
	}
	a, err := c.receive()
	if err != nil || a.Event != "error" {
		return a, err
	}
	if a.Code == image.ErrStaleSession.Error() {
		c.Session = a.Session
		return a, image.ErrStaleSession
	}
	return a, errors.New(a.Code + ": " + a.Message)
}

// Read returns the process image.
func (c *Client) Read() (image.Snapshot, error) {
	a, err := c.do(request{Op: "read"})
	if err != nil {
		return image.Snapshot{}, err
	}
	if a.Connected == nil || a.Run == nil {
		return image.Snapshot{}, errors.New("incomplete snapshot")
	}
	s := image.Snapshot{Session: a.Session, Connected: *a.Connected, Run: *a.Run, Slots: map[int]image.SlotView{}}
	for k, v := range a.Slots {
		n, err := strconv.Atoi(k)
		if err != nil {
			return s, err
		}
		d, err := hex.DecodeString(v.Data)
		if err != nil {
			return s, err
		}
		s.Slots[n] = image.SlotView{Type: v.Type, Dir: catalog.Direction(v.Dir), Valid: v.Valid, Data: d}
	}
	return s, nil
}

// Write writes one input slot.
func (c *Client) Write(slot int, data []byte) error {
	_, err := c.do(request{Op: "write", Session: c.Session, Data: map[string]string{strconv.Itoa(slot): hex.EncodeToString(data)}})
	return err
}

// Status returns the diagnostics as JSON.
func (c *Client) Status() (json.RawMessage, error) {
	a, err := c.do(request{Op: "status"})
	return a.Status, err
}
