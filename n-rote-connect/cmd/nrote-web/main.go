// Command nrote-web serves the test page of N-ROTE Connect: the state of the
// PROFINET connection, the 32 byte exchange, the files for TIA Portal and a
// report. It is an application of the local API and cannot delay PROFINET.
package main

import (
	"context"
	"crypto/rand"
	"crypto/subtle"
	"embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io/fs"
	"log"
	"net/http"
	"os"
	"os/exec"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/N-ROTEmechanical/n-rote-connect/gsdml"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/catalog"
	"github.com/N-ROTEmechanical/n-rote-connect/internal/testapp"
	"github.com/N-ROTEmechanical/n-rote-connect/plc"
)

//go:embed index.html
var page embed.FS

type settings struct {
	Listen   string `json:"listen"`
	Password string `json:"password"`
	Socket   string `json:"socket"`
	Record   string `json:"record"` // file; empty for none
	// Profinet is the configuration file that goes into the report.
	Profinet string `json:"profinet"`
}

func main() {
	path := flag.String("config", "/etc/nrote-connect/web.json", "configuration file")
	flag.Parse()
	s := settings{Listen: ":8088", Socket: "/run/nrote-connect/profinet.sock", Profinet: "/etc/nrote-connect/profinet.json",
		Record: "/var/lib/nrote-web/record.log"}
	b, err := os.ReadFile(*path)
	if err == nil {
		err = json.Unmarshal(b, &s)
	}
	if err == nil && len(s.Password) < 8 {
		err = errors.New("the password needs at least 8 characters")
	}
	if err != nil {
		log.Fatal(err)
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	rec := &recorder{path: s.Record}
	rec.add(testapp.Event{Time: time.Now(), Kind: "info", Text: "Testovací stránka spuštěná"})
	app := testapp.New(s.Socket, rec.add)
	done := make(chan struct{})
	go func() { app.Run(ctx); close(done) }()
	srv := &http.Server{Addr: s.Listen, Handler: newServer(s, app, rec), ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout: 10 * time.Second, WriteTimeout: 30 * time.Second, IdleTimeout: time.Minute, MaxHeaderBytes: 16 << 10}
	go func() {
		<-ctx.Done()
		sctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		_ = srv.Shutdown(sctx)
	}()
	log.Printf("test page on %s", s.Listen)
	if err := srv.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
	<-done
}

const (
	cookie      = "nrote_session"
	sessionTime = 12 * time.Hour
	maxFailures = 10 // per minute, for all clients together
)

type server struct {
	set      settings
	app      *testapp.App
	rec      *recorder
	mu       sync.Mutex
	sessions map[string]time.Time
	failures int
	window   time.Time
}

func newServer(s settings, app *testapp.App, rec *recorder) http.Handler {
	v := &server{set: s, app: app, rec: rec, sessions: map[string]time.Time{}}
	m := http.NewServeMux()
	m.HandleFunc("GET /{$}", func(w http.ResponseWriter, _ *http.Request) {
		b, _ := page.ReadFile("index.html")
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = w.Write(b)
	})
	m.HandleFunc("POST /api/login", v.login)
	m.HandleFunc("GET /api/state", v.auth(func(w http.ResponseWriter, _ *http.Request) { reply(w, http.StatusOK, app.State()) }))
	m.HandleFunc("POST /api/test-mode", v.auth(post(func(r struct{ On bool }) error { app.SetTestMode(r.On); return nil })))
	m.HandleFunc("POST /api/command", v.auth(post(func(r struct{ Code uint16 }) error { return app.Command(r.Code) })))
	m.HandleFunc("POST /api/values", v.auth(post(func(r struct {
		Real float32
		DInt int32
	}) error {
		return app.SetValues(r.Real, r.DInt)
	})))
	m.HandleFunc("GET /api/files", v.auth(func(w http.ResponseWriter, _ *http.Request) { reply(w, http.StatusOK, names()) }))
	m.HandleFunc("GET /files/{name}", v.auth(file))
	m.HandleFunc("GET /api/report", v.auth(v.report))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		h := w.Header()
		h.Set("Cache-Control", "no-store")
		h.Set("X-Content-Type-Options", "nosniff")
		h.Set("X-Frame-Options", "DENY")
		h.Set("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; frame-ancestors 'none'")
		m.ServeHTTP(w, r)
	})
}

func reply(w http.ResponseWriter, code int, v any) {
	b, err := json.Marshal(v)
	if err != nil {
		http.Error(w, err.Error(), http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(code)
	_, _ = w.Write(b)
}

func fail(w http.ResponseWriter, code int, text string) {
	reply(w, code, map[string]string{"error": text})
}

// decode reads a JSON request. The content type makes a browser ask before
// another site may send it.
func decode(w http.ResponseWriter, r *http.Request, v any) bool {
	if !strings.HasPrefix(r.Header.Get("Content-Type"), "application/json") {
		fail(w, http.StatusUnsupportedMediaType, "očekávám application/json")
		return false
	}
	if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096)).Decode(v); err != nil {
		fail(w, http.StatusBadRequest, "chybná hodnota")
		return false
	}
	return true
}

func post[T any](f func(T) error) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		var v T
		if !decode(w, r, &v) {
			return
		}
		if err := f(v); err != nil {
			fail(w, http.StatusConflict, err.Error())
			return
		}
		reply(w, http.StatusOK, map[string]bool{"ok": true})
	}
}

func (s *server) login(w http.ResponseWriter, r *http.Request) {
	var v struct{ Password string }
	if !decode(w, r, &v) {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	now := time.Now()
	if now.Sub(s.window) > time.Minute {
		s.window, s.failures = now, 0
	}
	if s.failures >= maxFailures {
		fail(w, http.StatusTooManyRequests, "příliš mnoho pokusů, počkejte minutu")
		return
	}
	if subtle.ConstantTimeCompare([]byte(v.Password), []byte(s.set.Password)) != 1 {
		s.failures++
		fail(w, http.StatusUnauthorized, "nesprávné heslo")
		return
	}
	b := make([]byte, 32)
	_, _ = rand.Read(b)
	id := hex.EncodeToString(b)
	for k, t := range s.sessions {
		if now.After(t) {
			delete(s.sessions, k)
		}
	}
	s.sessions[id] = now.Add(sessionTime)
	http.SetCookie(w, &http.Cookie{Name: cookie, Value: id, Path: "/", HttpOnly: true, SameSite: http.SameSiteStrictMode, MaxAge: int(sessionTime.Seconds())})
	reply(w, http.StatusOK, map[string]bool{"ok": true})
}

func (s *server) auth(f http.HandlerFunc) http.HandlerFunc {
	return func(w http.ResponseWriter, r *http.Request) {
		c, err := r.Cookie(cookie)
		if err == nil {
			s.mu.Lock()
			t, ok := s.sessions[c.Value]
			s.mu.Unlock()
			if ok && time.Now().Before(t) {
				f(w, r)
				return
			}
		}
		fail(w, http.StatusUnauthorized, "přihlaste se")
	}
}

var sources = []fs.FS{gsdml.Files, plc.Files}

func names() []string {
	var out []string
	for _, f := range sources {
		l, _ := fs.Glob(f, "*.*")
		out = append(out, l...)
	}
	return out
}

func file(w http.ResponseWriter, r *http.Request) {
	name := r.PathValue("name")
	for _, f := range sources {
		if b, err := fs.ReadFile(f, name); err == nil {
			w.Header().Set("Content-Type", "application/octet-stream")
			w.Header().Set("Content-Disposition", `attachment; filename="`+name+`"`)
			_, _ = w.Write(b)
			return
		}
	}
	http.NotFound(w, r)
}

// report collects what is needed to judge a test elsewhere. It holds no
// password.
func (s *server) report(w http.ResponseWriter, r *http.Request) {
	ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
	defer cancel()
	st := s.app.State()
	var b strings.Builder
	section := func(t string) { fmt.Fprintf(&b, "\n===== %s =====\n", t) }
	fmt.Fprintf(&b, "N-ROTE Connect %d.%d.%d, protokol o zkoušce, %s\n", catalog.VersionMajor, catalog.VersionMinor,
		catalog.VersionPatch, time.Now().Format(time.RFC3339))
	section("Zařízení")
	for _, p := range []string{"/proc/device-tree/model", "/etc/os-release"} {
		if d, err := os.ReadFile(p); err == nil {
			b.WriteString(strings.TrimRight(string(d), "\x00\n") + "\n")
		}
	}
	command(ctx, &b, "uname", "-a")
	section("Stav")
	ev := st.Events
	st.Events = nil
	j, _ := json.MarshalIndent(st, "", "  ")
	b.Write(j)
	b.WriteByte('\n')
	section("Události")
	for _, e := range ev {
		b.WriteString(line(e))
	}
	section("Záznam včetně předchozích spuštění")
	b.WriteString(s.rec.tail(1 << 20))
	section("profinet.json")
	if d, err := os.ReadFile(s.set.Profinet); err == nil {
		b.Write(d)
	} else {
		b.WriteString(err.Error() + "\n")
	}
	section("Síť")
	command(ctx, &b, "ip", "-br", "addr")
	command(ctx, &b, "ip", "route")
	section("Log služby")
	command(ctx, &b, "journalctl", "-u", "nrote-profinet", "-n", "1000", "--no-pager", "-o", "short-iso-precise")
	w.Header().Set("Content-Type", "text/plain; charset=utf-8")
	w.Header().Set("Content-Disposition", `attachment; filename="nrote-protokol-`+time.Now().Format("20060102-150405")+`.txt"`)
	_, _ = w.Write([]byte(b.String()))
}

func command(ctx context.Context, b *strings.Builder, name string, args ...string) {
	out, err := exec.CommandContext(ctx, name, args...).CombinedOutput()
	b.Write(out)
	if err != nil {
		fmt.Fprintf(b, "%s: %v\n", name, err)
	}
}
