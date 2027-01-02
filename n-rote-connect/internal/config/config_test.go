package config

import "testing"

func TestParse(t *testing.T) {
	c, err := Parse([]byte(`{"version":1,"interface":"eth1","slots":{"1":"DI_8"}}`))
	if err != nil || len(c.Slots) != 1 || c.Interface != "eth1" || c.AppTimeoutMS != 500 {
		t.Fatalf("%+v %v", c, err)
	}
	for name, s := range map[string]string{
		"unknown key": `{"version":1,"interfce":"eth0"}`,
		"version":     `{"version":2}`,
		"name":        `{"version":1,"station_name":"Panel_1"}`,
		"slot type":   `{"version":1,"slots":{"1":"DI_9"}}`,
		"slot number": `{"version":1,"slots":{"01":"DI_8"}}`,
		"ip":          `{"version":1,"ip":{"address":"192.168.0.1"}}`,
		"timeout":     `{"version":1,"app_timeout_ms":1}`,
		"on loss":     `{"version":1,"output_on_loss":"keep"}`,
		"truncated":   `{"version":1`,
	} {
		if _, err := Parse([]byte(s)); err == nil {
			t.Errorf("%s accepted", name)
		}
	}
}

func TestExampleFile(t *testing.T) {
	if _, err := Load("../../config/profinet.json"); err != nil {
		t.Fatal(err)
	}
}
