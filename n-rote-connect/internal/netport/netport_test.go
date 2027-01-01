package netport

import (
	"context"
	"errors"
	"fmt"
	"syscall"
	"testing"
	"time"

	"github.com/otfabric/go-profinet/l2"
)

type fakePort struct {
	l2.Port
	errs []error
}

func (f *fakePort) ReadFrame(context.Context, []byte) (int, error) {
	err := f.errs[0]
	f.errs = f.errs[1:]
	return 7, err
}

func TestInterfaceDownIsNotFinal(t *testing.T) {
	down := fmt.Errorf("read eth0: %w", syscall.ENETDOWN)
	p := Wrap(&fakePort{errs: []error{down, down, nil, errors.New("broken")}}, "")
	if n, err := p.ReadFrame(context.Background(), make([]byte, 60)); n != 7 || err != nil {
		t.Fatalf("%d %v", n, err)
	}
	select {
	case <-p.Failed():
		t.Fatal("failed after ENETDOWN")
	default:
	}
	_, err := p.ReadFrame(context.Background(), make([]byte, 60))
	<-p.Failed()
	if err == nil || p.Err() != err {
		t.Fatalf("%v %v", err, p.Err())
	}
	p = Wrap(&fakePort{errs: []error{down}}, "")
	p.exists = func() bool { return false }
	if _, err := p.ReadFrame(context.Background(), nil); !errors.Is(err, syscall.ENETDOWN) {
		t.Fatalf("removed interface: %v", err)
	}
}

func TestStats(t *testing.T) {
	p := &Port{}
	now := time.Unix(0, 0)
	p.observe(0x8001, now)
	for i := 0; i < 100; i++ {
		d := 8 * time.Millisecond
		if i >= 98 {
			d = 20 * time.Millisecond
		}
		now = now.Add(d)
		p.observe(0x8001, now)
	}
	now = now.Add(5 * time.Second) // interruption
	p.observe(0x8001, now)
	s := p.Stats(8 * time.Millisecond)
	if s.Samples != 100 || s.P95US != 8000 || s.P99US != 20000 || s.MaxUS != 20000 || s.JitterP99US != 12000 || s.MeanUS != 8240 {
		t.Fatalf("%+v", s)
	}
}

func TestCyclicFrameID(t *testing.T) {
	plain := append(make([]byte, 12), 0x88, 0x92, 0x80, 0x01)
	tagged := append(make([]byte, 12), 0x81, 0x00, 0xC0, 0x00, 0x88, 0x92, 0xC0, 0x02)
	dcp := append(make([]byte, 12), 0x88, 0x92, 0xFE, 0xFE)
	for _, c := range []struct {
		b  []byte
		id uint16
		ok bool
	}{{plain, 0x8001, true}, {tagged, 0xC002, true}, {dcp, 0, false}, {plain[:13], 0, false}} {
		if id, ok := cyclicFrameID(c.b); ok != c.ok || (ok && id != c.id) {
			t.Errorf("% x: %x %v", c.b, id, ok)
		}
	}
}
