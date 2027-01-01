package main

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/testapp"
)

type browser struct {
	t   *testing.T
	c   *http.Client
	url string
}

func (b browser) do(method, path, body string) (int, string) {
	b.t.Helper()
	r, _ := http.NewRequest(method, b.url+path, strings.NewReader(body))
	if method == "POST" {
		r.Header.Set("Content-Type", "application/json")
	}
	a, err := b.c.Do(r)
	if err != nil {
		b.t.Fatal(err)
	}
	defer func() { _ = a.Body.Close() }()
	d, _ := io.ReadAll(a.Body)
	return a.StatusCode, string(d)
}

func (b browser) want(code int, method, path, body string) string {
	b.t.Helper()
	c, d := b.do(method, path, body)
	if c != code {
		b.t.Fatalf("%s %s %s: %d %s, want %d", method, path, body, c, d, code)
	}
	return d
}

func (b browser) until(what string, f func(testapp.State) bool) {
	b.t.Helper()
	var d string
	for end := time.Now().Add(15 * time.Second); time.Now().Before(end); time.Sleep(20 * time.Millisecond) {
		var s struct {
			testapp.State
			ToPLC, FromPLC json.RawMessage // not decoded here
		}
		d = b.want(200, "GET", "/api/state", "")
		if err := json.Unmarshal([]byte(d), &s); err != nil {
			b.t.Fatal(err)
		}
		if f(s.State) {
			return
		}
	}
	b.t.Fatalf("%s: %s", what, d)
}

func open(t *testing.T, socket string) browser {
	ctx, cancel := context.WithCancel(context.Background())
	rec := &recorder{path: filepath.Join(t.TempDir(), "record")}
	app := testapp.New(socket, rec.add)
	done := make(chan struct{})
	go func() { app.Run(ctx); close(done) }()
	srv := httptest.NewServer(newServer(settings{Password: "zkusebni-heslo"}, app, rec))
	t.Cleanup(func() { srv.Close(); cancel(); <-done })
	jar, _ := cookiejar.New(nil)
	return browser{t, &http.Client{Jar: jar}, srv.URL}
}

func TestAccess(t *testing.T) {
	b := open(t, filepath.Join(t.TempDir(), "none"))
	b.want(200, "GET", "/", "")
	for _, p := range []string{"/api/state", "/api/files", "/api/report", "/files/NRC_Types.scl"} {
		b.want(401, "GET", p, "")
	}
	for _, p := range []string{"/api/command", "/api/values", "/api/test-mode"} {
		b.want(401, "POST", p, "{}")
	}
	b.want(401, "POST", "/api/login", `{"password":"jine"}`)
	r, err := b.c.Post(b.url+"/api/login", "text/plain", bytes.NewBufferString(`{"password":"zkusebni-heslo"}`))
	if err != nil || r.StatusCode != 415 {
		t.Fatal("a form of another site is accepted", err, r.StatusCode)
	}
	b.want(200, "POST", "/api/login", `{"password":"zkusebni-heslo"}`)
	var files []string
	_ = json.Unmarshal([]byte(b.want(200, "GET", "/api/files", "")), &files)
	if len(files) != 3 {
		t.Fatal(files)
	}
	for _, f := range files {
		b.want(200, "GET", "/files/"+f, "")
	}
	b.want(404, "GET", "/files/embed.go", "")
	if r := b.want(200, "GET", "/api/report", ""); strings.Contains(r, "zkusebni-heslo") {
		t.Fatal("the report contains the password")
	}
	for range maxFailures {
		b.do("POST", "/api/login", `{"password":"jine"}`)
	}
	b.want(429, "POST", "/api/login", `{"password":"zkusebni-heslo"}`)
}

// TestWithPLC runs the real adapter with the simulated PLC.
func TestWithPLC(t *testing.T) {
	dir := t.TempDir()
	bin, socket := filepath.Join(dir, "adapter"), filepath.Join(dir, "s")
	if out, err := exec.Command("go", "build", "-o", bin, "../nrote-profinet").CombinedOutput(); err != nil {
		t.Fatal(err, string(out))
	}
	start := func() func() {
		c := exec.Command(bin, "-sim", "-config", filepath.Join(dir, "none"), "-socket", socket)
		if testing.Verbose() {
			c.Stderr = os.Stderr
		}
		if err := c.Start(); err != nil {
			t.Fatal(err)
		}
		stopped := false
		stop := func() {
			if !stopped {
				stopped = true
				_ = c.Process.Kill()
				_ = c.Wait()
			}
		}
		t.Cleanup(stop)
		return stop
	}
	stop := start()
	b := open(t, socket)
	b.want(200, "POST", "/api/login", `{"password":"zkusebni-heslo"}`)
	b.until("exchange", func(s testapp.State) bool { return s.Connected && s.Run && s.Valid && s.EchoOK })

	// Nothing can be changed outside the test mode.
	b.want(409, "POST", "/api/command", `{"code":1}`)
	b.want(409, "POST", "/api/values", `{"real":1,"dint":2}`)
	b.want(200, "POST", "/api/test-mode", `{"on":true}`)
	b.want(409, "POST", "/api/command", `{"code":3}`)
	b.want(400, "POST", "/api/command", `{"code":-1}`)
	b.want(200, "POST", "/api/command", `{"code":1}`)
	b.until("command", func(s testapp.State) bool { return !s.Pending && s.Counters.Sent == 1 && s.Counters.Done == 1 })
	b.want(200, "POST", "/api/values", `{"real":-2.5,"dint":2147483647}`)
	b.until("values", func(s testapp.State) bool { return s.EchoOK })
	if d := b.want(200, "GET", "/api/state", ""); strings.Count(d, `"real":-2.5,"dint":2147483647`) != 2 {
		t.Fatal(d)
	}

	stop()
	b.until("outage", func(s testapp.State) bool { return !s.Adapter && !s.Connected && !s.Valid && s.Counters.Outages == 1 })
	b.want(409, "POST", "/api/command", `{"code":1}`)
	start()
	b.until("recovery", func(s testapp.State) bool { return s.Valid && s.EchoOK })
	time.Sleep(600 * time.Millisecond) // the timing is in the record
	b.until("no repeated command", func(s testapp.State) bool { return s.Counters.Sent == 1 && s.Counters.Done == 1 })
	b.want(200, "POST", "/api/test-mode", `{"on":false}`)
	b.want(409, "POST", "/api/command", `{"code":1}`)
	if r := b.want(200, "GET", "/api/report", ""); !strings.Contains(r, "Povel 1 provedlo PLC") || !strings.Contains(r, "výpadek trval") || strings.Count(r, "Povel 1 provedlo PLC") != 2 || !strings.Contains(r, "stat  cyklus 8000") {
		t.Fatal(r)
	}
}
