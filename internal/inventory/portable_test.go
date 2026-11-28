package inventory

import "testing"

func TestPortableReserveDefaults(t *testing.T) {
	for _, tc := range []struct {
		name     string
		names    []string
		settings map[string]any
		want     any
	}{
		{"named exit", []string{"en.example.org"}, nil, "xhttp"},
		{"no exit name", nil, nil, nil},
		{"explicit none", []string{"en.example.org"}, map[string]any{"reserve_transport": "none"}, "none"},
		{"explicit reality", []string{"en.example.org"}, map[string]any{"reality_server_name": "example.net"}, nil},
	} {
		t.Run(tc.name, func(t *testing.T) {
			inv := NewCascade("ru", "192.0.2.1", "eu", "192.0.2.2", "/keys", nil, tc.names)
			inv.Nodes["eu"].Modules["cascade-awg0"] = tc.settings
			inv.ApplyPortableCascade()
			if got := inv.Nodes["eu"].Modules["cascade-awg0"]["reserve_transport"]; got != tc.want {
				t.Errorf("reserve_transport = %v, want %v", got, tc.want)
			}
		})
	}
}
