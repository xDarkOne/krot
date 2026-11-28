package main

import (
	"github.com/xDarkOne/krot/internal/alerts"
	"github.com/xDarkOne/krot/internal/inventory"
	"github.com/xDarkOne/krot/internal/modexec"
	"github.com/xDarkOne/krot/internal/secrets"
	"path/filepath"
	"testing"

	"github.com/xDarkOne/krot/internal/wizard"
)

func TestPortableWizardSetup(t *testing.T) {
	w := WSetup{Topology: "cascade", Entry: WServer{Name: "ru", Host: "192.0.2.1"}, Exit: WServer{Name: "eu", Host: "192.0.2.2"}, Domain: "example.org", TunnelName: "es.example.org", SubName: "ru.example.org", WebName: "web.example.org", ExitName: "en.example.org", Portable: true}
	inv, err := w.build()
	if err != nil {
		t.Fatal(err)
	}
	for _, tc := range []struct {
		node, module string
		on           bool
	}{
		{"ru", "client-awg", true}, {"ru", "client-awg-legacy", true}, {"ru", "aivpn", true}, {"ru", "csqtt", true}, {"ru", "hysteria2", true}, {"ru", "vpn-bot", true}, {"ru", "vpn-panel", true}, {"eu", "exit-socks", true}, {"ru", "client-wireguard", false}, {"ru", "vk-turn-proxy", false},
	} {
		if got := wizard.Select("cascade", inv.Nodes[tc.node])[tc.module].On; got != tc.on {
			t.Errorf("%s/%s = %v", tc.node, tc.module, got)
		}
	}
	if inv.Nodes["eu"].Modules["cascade-awg0"]["reserve_transport"] != "xhttp" || inv.Nodes["ru"].Modules["hysteria2"]["per_client"] != true {
		t.Fatal("missing portable defaults")
	}
	if inv.Nodes["ru"].Modules["nginx-tls"]["tunnel_name"] != w.TunnelName || inv.Nodes["ru"].Modules["subscriptions"]["sub_name"] != w.SubName || inv.Nodes["ru"].Modules["mtproxy"]["web_name"] != w.WebName {
		t.Fatal("missing DNS names")
	}
	w.Choices = map[string]bool{"client-wireguard": true, "vk-turn-proxy": true, "aivpn": false}
	inv, err = w.build()
	if err != nil {
		t.Fatal(err)
	}
	choices := wizard.Select("cascade", inv.Nodes["ru"])
	if !choices["client-wireguard"].On || !choices["vk-turn-proxy"].On || choices["aivpn"].On {
		t.Fatal("explicit choices lost")
	}
}

func TestWizardStoresOwnerSecrets(t *testing.T) {
	t.Setenv("KROT_HOME", t.TempDir())
	for _, tc := range []struct {
		name     string
		portable bool
		token    string
	}{
		{"portable", true, "123456:abcdefghijklmnopqrstuvwxyzABCDEF"},
		{"mtproxy only", false, ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			dir := t.TempDir()
			w := WSetup{Topology: "cascade", Entry: WServer{Name: "ru", Host: "192.0.2.1"}, Exit: WServer{Name: "eu", Host: "192.0.2.2"}, Domain: "example.org", TunnelName: "es.example.org", SubName: "ru.example.org", WebName: "web.example.org", ExitName: "en.example.org", Portable: tc.portable, TelegramToken: tc.token, TelegramAdmins: "123456", MTProxyToken: "654321:abcdefghijklmnopqrstuvwxyzABCDEF", Dir: dir}
			a := &App{}
			if _, err := a.WCreate(w); err != nil {
				t.Fatal(err)
			}
			inv, err := inventory.Load(filepath.Join(dir, "inventory.yaml"))
			if err != nil {
				t.Fatal(err)
			}
			if inv.Nodes["ru"].Modules["mtproxy"]["tgbot_admin"] != "123456" {
				t.Fatal("MTProxy admin missing")
			}
			sec, err := secrets.Open(filepath.Join(dir, "secrets.age"))
			if err != nil {
				t.Fatal(err)
			}
			if got, _ := sec.Get(modexec.MTProxyBotTokenKey("ru")); got != w.MTProxyToken {
				t.Fatal("MTProxy token missing")
			}
			if tc.portable {
				if got, _ := sec.Get(alerts.TokenKey); got != tc.token {
					t.Fatal("VPN bot token missing")
				}
				if got, _ := sec.Get(alerts.ChatsKey); got != w.TelegramAdmins {
					t.Fatal("admin missing")
				}
			}
		})
	}
}
