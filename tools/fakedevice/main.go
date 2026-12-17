// Command fakedevice simulates TECHO5 devices (Echo Dot 2 "biscuit", Echo Dot 5 "cannoli", Echo Show 5
// "cronos") for testing the controller without hardware.
//
// The entity lists are the real ones: fixtures/<model>.json was dumped from echod's component registry
// (see fixtures/README.md), and is served with go-esphome-device, the same library echod uses. The mDNS
// advert and device_info follow echod/internal/feature/api (mdns.go, api.go).
package main

import (
	"context"
	"embed"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log/slog"
	"math/rand/v2"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"sync"
	"syscall"
	"time"

	esphome "github.com/ygelfand/go-esphome-device"
	"github.com/ygelfand/go-esphome-device/api"
	"github.com/ygelfand/go-esphome-device/mdns"
)

//go:embed fixtures/*.json
var fixtures embed.FS

// platform is what TECHO5 puts in the mDNS TXT (layout.Platform) and the controller keys discovery on.
const platform = "echolocal"

// esphomeCompat is the ESPHome release echod reports (feature/api/compat.go).
const esphomeCompat = "2026.5.1"

type fixtureEntity struct {
	Kind     string   `json:"kind"`
	ObjectID string   `json:"object_id"`
	Name     string   `json:"name"`
	Icon     string   `json:"icon"`
	Category int32    `json:"category"`
	Disabled bool     `json:"disabled_by_default"`
	DeviceID uint32   `json:"device_id"`
	Class    string   `json:"device_class"`
	Unit     string   `json:"unit"`
	Min      *float64 `json:"min"`
	Max      *float64 `json:"max"`
	Step     *float64 `json:"step"`
	Mode     int32    `json:"mode"`
	Options  []string `json:"options"`
	MinLen   uint32   `json:"min_length"`
	MaxLen   uint32   `json:"max_length"`
	Pattern  string   `json:"pattern"`
	Value    any      `json:"value"`
}

type fixture struct {
	Model        string          `json:"model"`
	Board        string          `json:"board"`
	Manufacturer string          `json:"manufacturer"`
	Entities     []fixtureEntity `json:"entities"`
	Actions      []string        `json:"actions"`
}

// event is one entry of the debug log: a command from a client, a button press, or a chaos change.
type event struct {
	Time  time.Time `json:"time"`
	Kind  string    `json:"kind"` // command | press | chaos | set
	Key   string    `json:"key"`
	Value any       `json:"value,omitempty"`
}

type sim struct {
	name, mac, model, version string
	port                      int
	fx                        fixture
	ents                      *esphome.Entities
	settable                  map[string]esphome.Entity // switch|number|select|text by object id

	mu  sync.Mutex
	log []event
}

func (s *sim) record(kind, key string, v any) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.log = append(s.log, event{time.Now(), kind, key, v})
	if len(s.log) > 2000 {
		s.log = s.log[len(s.log)-1000:]
	}
}

// build registers every fixture entity. Writable kinds apply a command to their state and publish it
// (the library broadcasts to every connected client), after recording it.
func (s *sim) build() error {
	s.ents = esphome.NewEntities()
	s.settable = map[string]esphome.Entity{}
	var list []esphome.Entity
	for _, f := range s.fx.Entities {
		b := func() esphome.Base {
			return esphome.Base{ObjectID: f.ObjectID, Name: f.Name, Icon: f.Icon, Category: esphome.EntityCategory(f.Category), DisabledByDefault: f.Disabled, DeviceID: f.DeviceID}
		}
		id := f.ObjectID
		var e esphome.Entity
		switch f.Kind {
		case "switch":
			x := &esphome.Switch{Base: b(), DeviceClass: f.Class}
			x.Set(asBool(f.Value))
			x.OnCommand = func(v bool) { s.record("command", id, v); x.Set(v) }
			e = x
		case "number":
			x := &esphome.Number{Base: b(), Min: deref(f.Min), Max: deref(f.Max), Step: deref(f.Step), Unit: f.Unit, DeviceClass: f.Class, Mode: api.NumberMode(f.Mode)}
			x.Set(float32(clamp(asFloat(f.Value), x.Min, x.Max)))
			x.OnCommand = func(v float32) { s.record("command", id, v); x.Set(v) }
			e = x
		case "select":
			x := &esphome.Select{Base: b(), Options: f.Options}
			x.Set(firstOption(asString(f.Value), f.Options))
			x.OnCommand = func(v string) { s.record("command", id, v); x.Set(v) }
			e = x
		case "text":
			x := &esphome.Text{Base: b(), MinLength: f.MinLen, MaxLength: f.MaxLen, Pattern: f.Pattern, Mode: api.TextMode(f.Mode)}
			x.Set(asString(f.Value))
			x.OnCommand = func(v string) { s.record("command", id, v); x.Set(v) }
			e = x
		case "button":
			e = &esphome.Button{Base: b(), DeviceClass: f.Class, OnPress: func() { s.record("press", id, nil) }}
		case "sensor":
			x := &esphome.Sensor{Base: b(), Unit: f.Unit, DeviceClass: f.Class}
			x.Set(float32(asFloat(f.Value)))
			e = x
		case "binary_sensor":
			x := &esphome.BinarySensor{Base: b(), DeviceClass: f.Class}
			x.Set(asBool(f.Value))
			e = x
		case "text_sensor":
			x := &esphome.TextSensor{Base: b(), DeviceClass: f.Class}
			x.Set(asString(f.Value))
			e = x
		case "update":
			x := &esphome.Update{Base: b(), DeviceClass: f.Class}
			x.Set(esphome.UpdateState{CurrentVersion: s.version, LatestVersion: s.version, Title: "TECHO5"})
			x.OnCommand = func(c esphome.UpdateCommand) { s.record("press", id, int32(c)) }
			e = x
		case "light":
			e = &esphome.Light{Base: b(), SupportedColorModes: []esphome.ColorMode{esphome.ColorModeRGB}, Effects: f.Options}
		default:
			continue
		}
		switch f.Kind {
		case "switch", "number", "select", "text":
			s.settable[id] = e
		}
		list = append(list, e)
	}
	if err := s.ents.Add(list...); err != nil {
		return err
	}
	var acts []*esphome.Action
	for _, a := range s.fx.Actions {
		name := a
		acts = append(acts, &esphome.Action{Name: name, Run: func(esphome.Call) (any, error) { s.record("press", "action:"+name, nil); return nil, nil }})
	}
	acts = append(acts, s.wakeInstall())
	return s.ents.AddActions(acts...)
}

// wakeInstall is echod's wake_word_install (feature/setup/wakeactions.go): fetch the .json and the
// .tflite from the two addresses given and answer with the word's id and phrase.
func (s *sim) wakeInstall() *esphome.Action {
	return &esphome.Action{
		Name: "wake_word_install",
		Args: []esphome.Arg{{Name: "manifest_url", Type: esphome.ArgString}, {Name: "model_url", Type: esphome.ArgString}},
		Run: func(c esphome.Call) (any, error) {
			var sizes [2]int
			var manifest struct {
				WakeWord string `json:"wake_word"`
			}
			for i, u := range []string{c.String("manifest_url"), c.String("model_url")} {
				resp, err := http.Get(u)
				if err != nil {
					return nil, err
				}
				b, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20+1))
				resp.Body.Close()
				if err != nil || resp.StatusCode != http.StatusOK {
					return nil, fmt.Errorf("fetching %s: %s %v", u, resp.Status, err)
				}
				if i == 0 && json.Unmarshal(b, &manifest) != nil {
					return nil, errors.New("the .json could not be read")
				}
				sizes[i] = len(b)
			}
			id := strings.ToLower(strings.ReplaceAll(manifest.WakeWord, " ", "_"))
			s.record("press", "action:wake_word_install", map[string]any{"id": id, "manifest": sizes[0], "model": sizes[1]})
			return map[string]any{"id": id, "phrase": manifest.WakeWord}, nil
		},
		Answers: true,
	}
}

// value reads an entity's current state as JSON-friendly data.
func value(e esphome.Entity) any {
	switch x := e.(type) {
	case *esphome.Switch:
		return x.Get()
	case *esphome.Number:
		return x.Get()
	case *esphome.Select:
		return x.Get()
	case *esphome.Text:
		return x.Get()
	}
	return nil
}

// apply sets a settable entity as if by a local change, so every client sees it (an "HA changed a value"
// event). It reports an error for an unknown key or a value of the wrong type.
func (s *sim) apply(kind, key string, v any) error {
	e, ok := s.settable[key]
	if !ok {
		return fmt.Errorf("no settable entity %q", key)
	}
	switch x := e.(type) {
	case *esphome.Switch:
		x.Set(asBool(v))
	case *esphome.Number:
		x.Set(float32(asFloat(v)))
	case *esphome.Select:
		x.Set(asString(v))
	case *esphome.Text:
		x.Set(asString(v))
	}
	s.record(kind, key, value(e))
	return nil
}

// flip changes one random setting to a different value that is valid for it.
func (s *sim) flip() {
	keys := make([]string, 0, len(s.settable))
	for k, e := range s.settable {
		switch x := e.(type) {
		case *esphome.Select:
			if len(x.Options) < 2 {
				continue
			}
		case *esphome.Text:
			continue
		}
		keys = append(keys, k)
	}
	if len(keys) == 0 {
		return
	}
	k := keys[rand.IntN(len(keys))]
	switch x := s.settable[k].(type) {
	case *esphome.Switch:
		_ = s.apply("chaos", k, !x.Get())
	case *esphome.Select:
		cur := x.Get()
		for range 10 {
			if o := x.Options[rand.IntN(len(x.Options))]; o != cur {
				_ = s.apply("chaos", k, o)
				return
			}
		}
	case *esphome.Number:
		step := x.Step
		if step <= 0 {
			step = 1
		}
		n := int((x.Max-x.Min)/step) + 1
		if n < 2 {
			return
		}
		cur := float64(x.Get())
		for range 10 {
			if v := x.Min + float64(rand.IntN(n))*step; v != cur {
				_ = s.apply("chaos", k, v)
				return
			}
		}
	}
}

func (s *sim) debugHandler() http.Handler {
	mux := http.NewServeMux()
	reply := func(w http.ResponseWriter, v any) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(v)
	}
	// GET /state: every settable entity's current value, by object id.
	mux.HandleFunc("GET /state", func(w http.ResponseWriter, _ *http.Request) {
		vals := map[string]any{}
		for k, e := range s.settable {
			vals[k] = value(e)
		}
		reply(w, map[string]any{"name": s.name, "mac": s.mac, "model": s.model, "version": s.version, "port": s.port, "values": vals})
	})
	// GET /log: what clients wrote (command), pressed (press) and what chaos or /set changed.
	mux.HandleFunc("GET /log", func(w http.ResponseWriter, _ *http.Request) {
		s.mu.Lock()
		defer s.mu.Unlock()
		reply(w, s.log)
	})
	// POST /set?key=speaker_volume&value=30: simulate Home Assistant (or the screen) changing a value.
	mux.HandleFunc("POST /set", func(w http.ResponseWriter, r *http.Request) {
		key, raw := r.URL.Query().Get("key"), r.URL.Query().Get("value")
		var v any = raw
		var j any
		if json.Unmarshal([]byte(raw), &j) == nil {
			v = j
		}
		if err := s.apply("set", key, v); err != nil {
			http.Error(w, err.Error(), http.StatusNotFound)
			return
		}
		reply(w, map[string]any{"ok": true, "value": value(s.settable[key])})
	})
	// POST /flip: one chaos change now.
	mux.HandleFunc("POST /flip", func(w http.ResponseWriter, _ *http.Request) { s.flip(); reply(w, map[string]any{"ok": true}) })
	return mux
}

func (s *sim) run(ctx context.Context, psk *esphome.PSK, advertise bool, chaos time.Duration) error {
	info := esphome.Info{
		Name:           s.name,
		FriendlyName:   s.name,
		MACAddress:     s.mac,
		Manufacturer:   s.fx.Manufacturer,
		Model:          s.fx.Model,
		ProjectName:    s.fx.Manufacturer + "." + s.fx.Model,
		Version:        s.version,
		ESPHomeVersion: esphomeCompat,
		WebserverPort:  8181,
	}
	srv := &esphome.Server{Info: info, PSK: psk, Addr: fmt.Sprintf(":%d", s.port), Handler: s.ents, WriteTimeout: 10 * time.Second}
	if advertise {
		adv, err := mdns.Advertise(mdns.Config{
			Name: s.name, FriendlyName: s.name, Port: s.port, MACAddress: s.mac, Version: esphomeCompat,
			Platform: platform, Board: s.fx.Board, Encrypted: psk != nil, Provisionable: false,
		})
		if err != nil {
			slog.Warn("mdns advertise failed", "name", s.name, "err", err)
		} else {
			defer adv.Close()
		}
	}
	dbg := &http.Server{Addr: fmt.Sprintf(":%d", s.port+1000), Handler: s.debugHandler()}
	go func() { _ = dbg.ListenAndServe() }()
	defer dbg.Close()
	if chaos > 0 {
		go func() {
			t := time.NewTicker(chaos)
			defer t.Stop()
			for {
				select {
				case <-ctx.Done():
					return
				case <-t.C:
					s.flip()
				}
			}
		}()
	}
	slog.Info("device up", "name", s.name, "model", s.fx.Model, "board", s.fx.Board, "port", s.port, "debug", s.port+1000, "mac", s.mac, "entities", len(s.fx.Entities))
	return srv.ListenAndServe(ctx)
}

func main() {
	name := flag.String("name", "", "device name (default <model>-sim); with --count N a -1..-N suffix is added")
	mac := flag.String("mac", "", "MAC address AA:BB:CC:DD:EE:FF (default derived from the name); incremented per device")
	model := flag.String("model", "biscuit", "biscuit | cannoli | cronos; with --count, cycles through all three from this one")
	port := flag.Int("port", 6053, "ESPHome API port; device i uses port+i; the debug HTTP endpoint is on port+1000")
	pskFlag := flag.String("psk", "", "Noise PSK, base64 of 32 bytes (empty: plaintext)")
	count := flag.Int("count", 1, "number of devices, on consecutive ports")
	chaos := flag.Duration("chaos", 0, "flip a random setting on every device each interval (e.g. 20s), simulating Home Assistant changing values")
	version := flag.String("version", "v1.6.21", "project version reported in device_info")
	noMDNS := flag.Bool("no-mdns", false, "do not advertise _esphomelib._tcp")
	flag.Parse()

	var psk *esphome.PSK
	if *pskFlag != "" {
		p, err := esphome.ParsePSK(*pskFlag)
		if err != nil {
			fatal(err)
		}
		psk = &p
	}
	models := []string{"biscuit", "cannoli", "cronos"}
	start := -1
	for i, m := range models {
		if m == *model {
			start = i
		}
	}
	if start < 0 || *count < 1 {
		fatal(fmt.Errorf("unknown model %q or bad --count", *model))
	}

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	var wg sync.WaitGroup
	for i := 0; i < *count; i++ {
		m := models[(start+i)%len(models)]
		raw, err := fixtures.ReadFile("fixtures/" + m + ".json")
		if err != nil {
			fatal(err)
		}
		var fx fixture
		if err := json.Unmarshal(raw, &fx); err != nil {
			fatal(err)
		}
		n := *name
		switch {
		case n == "":
			n = m + "-sim"
			if *count > 1 {
				n = fmt.Sprintf("%s-sim-%d", m, i+1)
			}
		case *count > 1:
			n = fmt.Sprintf("%s-%d", n, i+1)
		}
		s := &sim{name: n, mac: macFor(*mac, n, i), model: m, version: *version, port: *port + i, fx: fx}
		if err := s.build(); err != nil {
			fatal(err)
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			if err := s.run(ctx, psk, !*noMDNS, *chaos); err != nil && ctx.Err() == nil {
				slog.Error("device stopped", "name", s.name, "err", err)
				stop()
			}
		}()
	}
	wg.Wait()
}

// macFor is the given MAC plus i, or a stable locally administered one derived from the name.
func macFor(given, name string, i int) string {
	var b [6]byte
	if given != "" {
		hw, err := net.ParseMAC(given)
		if err != nil || len(hw) != 6 {
			fatal(fmt.Errorf("bad --mac %q", given))
		}
		copy(b[:], hw)
		b[5] += byte(i)
	} else {
		var h uint32 = 2166136261
		for _, c := range []byte(name) {
			h = (h ^ uint32(c)) * 16777619
		}
		b = [6]byte{0x02, 0x7e, 0xc0, byte(h >> 16), byte(h >> 8), byte(h)}
	}
	return strings.ToUpper(net.HardwareAddr(b[:]).String())
}

func fatal(err error) { fmt.Fprintln(os.Stderr, "fakedevice:", err); os.Exit(1) }

// clamp keeps a dumped value (a registry read before the device has restored its state, so usually zero)
// inside the entity's range.
func clamp(v, lo, hi float64) float64 {
	if hi > lo {
		return min(max(v, lo), hi)
	}
	return v
}

// firstOption is v if it is one of options, else the first option (a select never reports a value it
// does not list).
func firstOption(v string, options []string) string {
	for _, o := range options {
		if o == v {
			return v
		}
	}
	if len(options) > 0 {
		return options[0]
	}
	return v
}

func deref(p *float64) float64 {
	if p == nil {
		return 0
	}
	return *p
}

func asBool(v any) bool {
	switch x := v.(type) {
	case bool:
		return x
	case string:
		return x == "true" || x == "on" || x == "1"
	case float64:
		return x != 0
	}
	return false
}

func asFloat(v any) float64 {
	switch x := v.(type) {
	case float64:
		return x
	case float32:
		return float64(x)
	case bool:
		if x {
			return 1
		}
	case string:
		var f float64
		_, _ = fmt.Sscan(x, &f)
		return f
	}
	return 0
}

func asString(v any) string {
	if s, ok := v.(string); ok {
		return s
	}
	if v == nil {
		return ""
	}
	return fmt.Sprint(v)
}
