package image

import (
	"bytes"
	"errors"
	"testing"
	"time"
)

var (
	t0    = time.Unix(1000, 0)
	start = bytes.Repeat([]byte{1}, 8)
)

func setup(t *testing.T, hold bool) *Image {
	t.Helper()
	im, err := New(map[int]string{1: "STATUS", 2: "IN_8B", 3: "OUT_8B", 4: "DI_8"}, 100*time.Millisecond, hold)
	if err != nil {
		t.Fatal(err)
	}
	return im
}

// connect returns the new session.
func connect(im *Image, conn uint64) uint64 {
	im.SetConnection(conn, true)
	return im.Snapshot().Session
}

func in(im *Image, n int, at time.Time) InputSlot {
	for _, s := range im.Inputs(at) {
		if s.Slot == n {
			return s
		}
	}
	return InputSlot{}
}

func TestStaleDataAreReplaced(t *testing.T) {
	im := setup(t, false)
	se := connect(im, 1)
	if in(im, 2, t0).Good {
		t.Fatal("good before the first write")
	}
	if err := im.Write(7, se, map[int][]byte{2: start}, t0); err != nil {
		t.Fatal(err)
	}
	if s := in(im, 2, t0.Add(100*time.Millisecond)); !s.Good || !bytes.Equal(s.Data, start) {
		t.Fatalf("fresh data not sent: %+v", s)
	}
	if s := in(im, 2, t0.Add(101*time.Millisecond)); s.Good || !bytes.Equal(s.Data, make([]byte, 8)) {
		t.Fatalf("stale data sent: %+v", s)
	}
}

func TestPendingCommandIsNotRepeatedAfterReconnect(t *testing.T) {
	im := setup(t, false)
	im.SetConnection(1, true)
	s1 := im.Snapshot().Session
	if err := im.Write(7, s1, map[int][]byte{2: start}, t0); err != nil {
		t.Fatal(err)
	}
	im.SetConnection(0, false)
	// The application has not noticed yet and keeps writing the command.
	if err := im.Write(7, s1, map[int][]byte{2: start}, t0); !errors.Is(err, ErrStaleSession) {
		t.Fatalf("write for the old session: %v", err)
	}
	im.SetConnection(1, true)
	if s := in(im, 2, t0); s.Good || !bytes.Equal(s.Data, make([]byte, 8)) {
		t.Fatalf("old command reached the PLC: %+v", s)
	}
	s3 := im.Snapshot().Session
	if s3 != s1+2 {
		t.Fatalf("session %d after %d", s3, s1)
	}
	if err := im.Write(7, s3, map[int][]byte{2: make([]byte, 8)}, t0); err != nil || !in(im, 2, t0).Good {
		t.Fatalf("new session does not work: %v", err)
	}
}

func TestWriteIsAtomicAndOwned(t *testing.T) {
	im := setup(t, false)
	se := connect(im, 1)
	err := im.Write(7, se, map[int][]byte{2: start, 4: {1, 2}}, t0)
	if !errors.Is(err, ErrBadLength) || in(im, 2, t0).Good {
		t.Fatalf("partial write: %v", err)
	}
	for _, n := range []int{1, 3, 9} { // status, output and missing slot
		if err := im.Write(7, se, map[int][]byte{n: start}, t0); !errors.Is(err, ErrBadSlot) {
			t.Errorf("slot %d: %v", n, err)
		}
	}
	if err := im.Write(7, se, map[int][]byte{2: start}, t0); err != nil {
		t.Fatal(err)
	}
	if err := im.Write(8, se, map[int][]byte{2: start}, t0); !errors.Is(err, ErrNotOwner) {
		t.Fatalf("second writer: %v", err)
	}
	im.Release(7)
	if in(im, 2, t0).Good {
		t.Fatal("data of a closed application still good")
	}
	if err := im.Write(8, se, map[int][]byte{2: start}, t0); err != nil {
		t.Fatal(err)
	}
}

func TestOutputsOnLossAndStop(t *testing.T) {
	for _, hold := range []bool{false, true} {
		im := setup(t, hold)
		im.SetOutput(3, start, true)
		if im.Snapshot().Slots[3].Valid {
			t.Fatal("valid without a connection")
		}
		for _, lost := range []uint64{0, 1} { // link lost, PLC in STOP
			im.SetConnection(1, true)
			im.SetOutput(3, start, true)
			if s := im.Snapshot().Slots[3]; !s.Valid || !bytes.Equal(s.Data, start) {
				t.Fatalf("output: %+v", s)
			}
			im.SetConnection(lost, false)
			s := im.Snapshot().Slots[3]
			if s.Valid || bytes.Equal(s.Data, start) != hold {
				t.Fatalf("hold=%v conn %d: %+v", hold, lost, s)
			}
		}
	}
}

func TestStatusModule(t *testing.T) {
	im := setup(t, false)
	s := in(im, 1, t0)
	if !s.Good || s.Data[0] != InterfaceVersion || s.Data[1] != 0 || s.Data[5] != byte(ErrorNoApp) {
		t.Fatalf("no application: % x", s.Data)
	}
	se := connect(im, 1)
	_ = im.Write(7, se, map[int][]byte{2: start}, t0)
	if s = in(im, 1, t0); s.Data[1] != FlagApp|FlagPLCInRun || s.Data[5] != byte(ErrorStale) {
		t.Fatalf("slot 4 missing: % x", s.Data)
	}
	_ = im.Write(7, se, map[int][]byte{4: {1}}, t0)
	beat := s.Data[3]
	if s = in(im, 1, t0.Add(100*time.Millisecond)); s.Data[1] != FlagApp|FlagFresh|FlagPLCInRun || s.Data[5] != 0 || s.Data[3] != beat+1 {
		t.Fatalf("all fresh: % x", s.Data)
	}
}

func TestConnectionReplacedWithoutGap(t *testing.T) {
	im := setup(t, false)
	se := connect(im, 1)
	if err := im.Write(7, se, map[int][]byte{2: start}, t0); err != nil {
		t.Fatal(err)
	}
	if connect(im, 2) == se || in(im, 2, t0).Good {
		t.Fatal("data of the replaced connection still sent")
	}
}

func TestNothingIsSentWithoutConnection(t *testing.T) {
	im := setup(t, false)
	if err := im.Write(7, 1, map[int][]byte{2: start}, t0); err != nil {
		t.Fatal(err)
	}
	if s := in(im, 2, t0); s.Good || !bytes.Equal(s.Data, make([]byte, 8)) {
		t.Fatalf("offline data prepared for the next connection: %+v", s)
	}
}
