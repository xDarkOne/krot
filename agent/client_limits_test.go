package agent

import (
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestClientLimitsPlansOnlyOwnedQdiscs(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is required to test the limit planner")
	}
	path := filepath.Join("client-awg", "files", "vpnkit-client-limits")
	const test = `
import contextlib, io, json, pathlib, runpy, sys, tempfile
m = runpy.run_path(sys.argv[1])
g = m["apply"].__globals__
state = pathlib.Path(tempfile.mkdtemp()) / "client-limits.json"
g["STATE"] = state
state.write_text(json.dumps({"limits": {"phone": {"down": 20, "up": 5}}, "applied": {}}))
calls = []
def tc(*args, capture=False):
    calls.append(args)
    if args[:4] == ("qdisc", "show", "dev", "awg2"):
        return "qdisc noqueue 0: root refcnt 2\n"
    return ""
m["apply"].__globals__["command"] = tc
m["apply"].__globals__["managed_interfaces"] = lambda: iter([("awg2", {"phone": "10.9.2.10"})])
m["apply"]()
assert ("qdisc", "replace", "dev", "awg2", "root", "handle", "1a2b:", "htb", "default", "0") in calls
assert any(c[:5] == ("filter", "add", "dev", "awg2", "parent") and "src" in c for c in calls)

g["apply"] = lambda: None
m["set_limit"]("phone", "0", "5")
assert json.loads(state.read_text())["limits"]["phone"] == {"down": 0.0, "up": 5.0}
m["set_limit"]("phone", "0", "0")
assert "phone" not in json.loads(state.read_text())["limits"]
with contextlib.redirect_stdout(io.StringIO()) as output:
    m["show"]("missing")
assert json.loads(output.getvalue()) == {"name": "missing", "down": 0.0, "up": 0.0}
g["apply"] = m["apply"]

state.write_text(json.dumps({"limits": {"phone": {"down": 20, "up": 0}}, "applied": {}}))
calls.clear()
def foreign(*args, capture=False):
    calls.append(args)
    if args[:4] == ("qdisc", "show", "dev", "awg2"):
        return "qdisc fq_codel 0: root refcnt 2\n"
    return ""
m["apply"].__globals__["command"] = foreign
try:
    m["apply"]()
except RuntimeError as error:
    assert "refusing to replace" in str(error)
else:
    raise AssertionError("foreign root qdisc was accepted")
assert not any(c[:2] == ("qdisc", "replace") for c in calls)
`
	cmd := exec.Command(python, "-c", test, path)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("client limit planner failed: %v\n%s", err, out)
	}
	if strings.Contains(string(out), "Traceback") {
		t.Fatalf("unexpected Python traceback:\n%s", out)
	}
}
