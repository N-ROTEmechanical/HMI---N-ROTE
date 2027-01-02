package main

import (
	"fmt"
	"log"
	"os"
	"sync"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/testapp"
)

// maxRecord keeps about a month of a test with one line a minute. One older
// file is kept.
const maxRecord = 4 << 20

// recorder appends events to a file that outlives a power failure; the log
// of Raspberry Pi OS does not. An error is logged once and never stops the
// test.
type recorder struct {
	path   string
	mu     sync.Mutex
	failed bool
}

func (r *recorder) add(e testapp.Event) {
	if r.path == "" {
		return
	}
	r.mu.Lock()
	defer r.mu.Unlock()
	if s, err := os.Stat(r.path); err == nil && s.Size() > maxRecord {
		_ = os.Rename(r.path, r.path+".1")
	}
	f, err := os.OpenFile(r.path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o640)
	if err == nil {
		_, err = f.WriteString(line(e))
		if e := f.Close(); err == nil {
			err = e
		}
	}
	if err != nil && !r.failed {
		log.Printf("the record cannot be written: %v", err)
	}
	r.failed = err != nil
}

// tail returns the last n bytes of the record.
func (r *recorder) tail(n int) string {
	r.mu.Lock()
	defer r.mu.Unlock()
	old, _ := os.ReadFile(r.path + ".1")
	now, _ := os.ReadFile(r.path)
	all := append(old, now...)
	if len(all) > n {
		all = all[len(all)-n:]
		return "...\n" + string(all)
	}
	return string(all)
}

func line(e testapp.Event) string {
	return fmt.Sprintf("%s  %-5s %s\n", e.Time.Format("2006-01-02 15:04:05.000"), e.Kind, e.Text)
}
