package agent

import (
	"os/exec"
	"testing"
)

func TestClientLifecycleFiltersAndRollback(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed to test client lifecycle")
	}
	script := `
import copy, runpy

scope = runpy.run_path("common/files/vpnkit-gen.py")
g = scope["set_client_enabled"].__globals__
u = {"vlessenc": {"decryption":"none", "encryption":"none"}, "clients": {
  "on": {"uuid":"on-id", "token":"a"*32, "hy2":"on-pass"},
  "off": {"uuid":"off-id", "token":"b"*32, "hy2":"off-pass", "disabled":True},
}}
x = {"XH_PORT":"1", "XH_PATH":"/x", "ENC_PORT":"2", "ENC_PATH":"/e", "SOCKS_PORT":"3", "CASCADE":"0"}
h = {"TUNNEL_NAME":"vpn.example", "HY2_PORT":"443", "HY2_PER_CLIENT":"1", "HY2_VLESS_PORT":"4"}
xc = scope["xray_config"](u, x, h)
assert [c["email"] for c in xc["inbounds"][0]["settings"]["clients"]] == ["on"]
sc = scope["singbox_config"](u, x, h)
assert [c["name"] for c in sc["inbounds"][0]["users"]] == ["on"]
assert sc["route"]["rules"] == [{"auth_user":["on"], "outbound":"hy2-user-on"}]

# A failed rebuild must restore the registry and reverse the local AWG change.
registry = {"clients":{"alice":{"uuid":"id", "amnezia":{"local_public":"pub"}}}}
calls, saved = [], []
g["local_awg_set"] = lambda name, public, enabled: calls.append((name, public, enabled))
g["save_users"] = lambda data: saved.append(copy.deepcopy(data))
attempts = [0]
def build(**_):
    attempts[0] += 1
    if attempts[0] == 1: raise SystemExit("reload failed")
g["build"] = build
try:
    g["set_client_enabled"]("alice", registry, False)
    raise AssertionError("expected rebuild failure")
except SystemExit:
    pass
assert "disabled" not in registry["clients"]["alice"]
assert calls == [("alice", "pub", False), ("alice", "pub", True)]
assert len(saved) == 2 and saved[-1] == {"clients":{"alice":{"uuid":"id", "amnezia":{"local_public":"pub"}}}}

# Disabled cards preserve the external-AWG limitation without returning stale links.
g["env"] = lambda _: None
card = scope["card"]("off", u)
assert card == {"name":"off", "disabled":True}
u["clients"]["off"]["amnezia"] = {"link":"vpn://fixture"}
assert scope["card"]("off", u)["awg_external"] is True
`
	out, err := exec.Command(python, "-B", "-c", script).CombinedOutput()
	if err != nil {
		t.Fatalf("client lifecycle tests: %v\n%s", err, out)
	}
}

func TestPanelProfileMetadataAndManagedAwgLimit(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed to test the Mini App profile controls")
	}
	script := `
import json, pathlib, runpy, tempfile
scope = runpy.run_path("vpn-panel/files/vpn-panel.py")
g = scope["profile_card"].__globals__
with tempfile.TemporaryDirectory() as work:
    g["DB"] = pathlib.Path(work) / "panel.db"
    g["command"] = lambda action, name, expect_json=False: {"name":name, "awg_managed":True}
    g["subprocess"].run = lambda *args, **kwargs: type("R", (), {"returncode":0, "stdout":json.dumps({"name":"alice", "down":25, "up":5})})()
    card = scope["profile_card"]("alice", "uuid-a")
    assert card["owner"] == card["device"] == ""
    assert card["awg_limit"] == {"down":25, "up":5}
    g["clients"] = lambda: {"alice":{"uuid":"uuid-a", "amnezia":{"local_public":"peer"}}}
    g["profile_card"] = lambda name, profile: {"name":name, "owner":"Owner", "device":"Phone"}
    scope["Handler"].action(object(), {"action":"meta", "name":"alice", "owner":" Owner ", "device":" Phone "}, 1)
    with scope["database"]() as db:
        assert db.execute("SELECT owner,device FROM profile_meta WHERE profile='uuid-a'").fetchone() == ("Owner", "Phone")
    calls = []
    def runner(args, **kwargs):
        calls.append(args)
        return type("R", (), {"returncode":0, "stdout":""})()
    g["subprocess"].run = runner
    scope["Handler"].action(object(), {"action":"limit", "name":"alice", "down":20, "up":0}, 1)
    assert calls == [[g["LIMITS"], "set", "alice", "20", "0"]]
`
	out, err := exec.Command(python, "-B", "-c", script).CombinedOutput()
	if err != nil {
		t.Fatalf("panel metadata/limit tests: %v\n%s", err, out)
	}
}
