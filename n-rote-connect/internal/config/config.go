// Package config loads the configuration file of the PROFINET adapter.
package config

import (
	"bytes"
	"encoding/json"
	"fmt"
	"net/netip"
	"os"
	"regexp"
	"strconv"

	"github.com/N-ROTEmechanical/n-rote-connect/internal/catalog"
)

// Config is the content of /etc/nrote-connect/profinet.json.
type Config struct {
	// Version of the file format.
	Version int `json:"version"`
	// Interface is the Ethernet port connected to the PROFINET network.
	Interface string `json:"interface"`
	// StationName is the factory station name. Empty is normal: TIA Portal
	// assigns the name, and the assigned name is stored in StateDir.
	StationName string `json:"station_name"`
	// ManageIP lets TIA Portal and the PLC change the address of Interface.
	// When false, a DCP Set of another address is refused.
	ManageIP bool `json:"manage_ip"`
	// IP is the factory address, used until one was assigned permanently.
	// Empty keeps the address the interface has.
	IP IPConfig `json:"ip"`
	// Slots maps slot numbers to module types; it must match the
	// configuration in TIA Portal.
	Slots map[string]string `json:"slots"`
	// AppTimeoutMS is the longest time between two writes of an input slot
	// before its data count as stale.
	AppTimeoutMS int `json:"app_timeout_ms"`
	// OutputOnLoss is what applications see in output slots without a valid
	// connection: "zero" or "hold". They are marked invalid either way.
	OutputOnLoss string `json:"output_on_loss"`
	Socket       string `json:"socket"`
	StateDir     string `json:"state_dir"`
}

// IPConfig is a static IPv4 configuration.
type IPConfig struct {
	Address string `json:"address"` // CIDR notation, 192.168.0.20/24
	Gateway string `json:"gateway"`
}

// Default returns the configuration used for values the file leaves out.
func Default() Config {
	c := Config{Version: 1, Interface: "eth0", ManageIP: true, Slots: map[string]string{},
		AppTimeoutMS: 500, OutputOnLoss: "zero",
		Socket: "/run/nrote-connect/profinet.sock", StateDir: "/var/lib/nrote-connect"}
	for n, t := range catalog.DefaultSlots() {
		c.Slots[strconv.Itoa(n)] = t
	}
	return c
}

// Load reads and validates a file. Unknown keys are errors, so that a typing
// mistake cannot silently leave a default in force.
func Load(path string) (Config, error) {
	b, err := os.ReadFile(path)
	if err != nil {
		return Config{}, err
	}
	return Parse(b)
}

// Parse reads and validates a configuration.
func Parse(b []byte) (Config, error) {
	c := Default()
	def := c.Slots
	c.Slots = nil // maps would be merged with the default
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if err := d.Decode(&c); err != nil {
		return Config{}, fmt.Errorf("configuration: %w", err)
	}
	if c.Slots == nil {
		c.Slots = def
	}
	return c, c.Validate()
}

var stationName = regexp.MustCompile(`^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)*$`)

// Validate checks the configuration.
func (c Config) Validate() error {
	switch {
	case c.Version != 1:
		return fmt.Errorf("configuration: version %d is not supported", c.Version)
	case c.Interface == "":
		return fmt.Errorf("configuration: interface is missing")
	case c.StationName != "" && (len(c.StationName) > 240 || !stationName.MatchString(c.StationName)):
		return fmt.Errorf("configuration: station_name %q: use lower case letters, digits, '-' and '.'", c.StationName)
	case c.AppTimeoutMS < 20 || c.AppTimeoutMS > 60000:
		return fmt.Errorf("configuration: app_timeout_ms must be 20..60000")
	case c.OutputOnLoss != "zero" && c.OutputOnLoss != "hold":
		return fmt.Errorf("configuration: output_on_loss must be \"zero\" or \"hold\"")
	}
	if c.IP.Address != "" {
		p, err := netip.ParsePrefix(c.IP.Address)
		if err != nil || !p.Addr().Is4() {
			return fmt.Errorf("configuration: ip.address %q is no IPv4 address with a prefix length", c.IP.Address)
		}
	}
	if c.IP.Gateway != "" {
		if a, err := netip.ParseAddr(c.IP.Gateway); err != nil || !a.Is4() {
			return fmt.Errorf("configuration: ip.gateway %q is no IPv4 address", c.IP.Gateway)
		}
	}
	s, err := c.SlotMap()
	if err != nil {
		return err
	}
	_, err = catalog.Model(s, "0")
	return err
}

// SlotMap returns Slots with numeric keys.
func (c Config) SlotMap() (map[int]string, error) {
	m := map[int]string{}
	for k, v := range c.Slots {
		n, err := strconv.Atoi(k)
		if err != nil || strconv.Itoa(n) != k {
			return nil, fmt.Errorf("configuration: slot %q is no number", k)
		}
		m[n] = v
	}
	return m, nil
}
