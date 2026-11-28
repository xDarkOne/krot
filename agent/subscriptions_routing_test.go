package agent

import (
	"os/exec"
	"testing"
)

func TestSubscriptionRoutingPublishesINCYHeaderAndRollsBack(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed to test subscription routing")
	}
	script := `
import json, pathlib, runpy, tempfile

scope = runpy.run_path("common/files/vpnkit-gen.py")
settings = scope["routing"].__globals__
with tempfile.TemporaryDirectory() as work:
    root = pathlib.Path(work)
    cache = root / "cache"
    cache.mkdir()
    sample = {"DirectSites": ["example.ru"], "BlockSites": ["blocked.example"], "ProxySites": []}
    for app in ("happ", "incy"):
        (cache / (app + ".json")).write_text(json.dumps(sample))
    nginx = root / "nginx"
    nginx.mkdir()
    settings["ROUTING_CACHE"] = str(cache)
    settings["ROUTING_NGINX_DIR"] = str(nginx)
    settings["subprocess"].run = lambda *args, **kwargs: type("Result", (), {"returncode": 0, "stderr": ""})()
    sub = {"SUB_NAME": "vpn.example", "ROUTING": "1", "ROUTING_NAME": "My VPN"}
    scope["routing"](sub)
    routes = (nginx / "vpn.example-site-routing.conf").read_text()
    header = (nginx / "vpn.example-site-routing-header.conf").read_text()
    assert "location = /h" in routes and "location = /i" in routes, routes
    assert 'add_header routing "incy://routing/onadd/' in header, header
    import base64
    link = header.split('"')[1]
    assert json.loads(base64.b64decode(link.rsplit("/", 1)[1]))["Name"] == "My VPN"

    before_routes, before_header = routes, header
    settings["subprocess"].run = lambda *args, **kwargs: type("Result", (), {"returncode": 1, "stderr": "invalid"})()
    try:
        scope["routing"]({"SUB_NAME": "vpn.example", "ROUTING": "1", "ROUTING_NAME": "Changed"})
    except SystemExit:
        pass
    else:
        raise AssertionError("nginx validation failure must stop publication")
    assert (nginx / "vpn.example-site-routing.conf").read_text() == before_routes
    assert (nginx / "vpn.example-site-routing-header.conf").read_text() == before_header
`
	out, err := exec.Command(python, "-B", "-c", script).CombinedOutput()
	if err != nil {
		t.Fatalf("subscription routing test failed: %v\n%s", err, out)
	}
}
