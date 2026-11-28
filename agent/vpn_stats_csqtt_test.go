package agent

import (
	"os/exec"
	"path/filepath"
	"testing"
)

func TestVPNStatsCollectsCSQTTCounters(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is required to test CSQTT statistics")
	}
	const test = `
import json, pathlib, runpy, sqlite3, sys, tempfile
m = runpy.run_path(sys.argv[1]); g = m["collect_csqtt"].__globals__
db = sqlite3.connect(":memory:")
db.executescript("CREATE TABLE traffic(ts INTEGER, peer TEXT, rx INTEGER, tx INTEGER); CREATE TABLE last_peer(peer TEXT PRIMARY KEY, rx INTEGER, tx INTEGER)")
g["csqtt_config"] = lambda: ("server-secret", 46002)
samples = [[
  {"name": "Alice\nPhone", "password": "client-secret", "up": 20, "down": 30},
  {"name": "Владелец", "password": "owner", "up": 90, "down": 90},
  {"name": "main", "password": "server-secret", "up": 90, "down": 90},
], [{"name": "Alice\nPhone", "password": "client-secret", "up": 26, "down": 39}]]
class Response:
  def __init__(self, value): self.value = value
  def __enter__(self): return self
  def __exit__(self, *unused): pass
  def read(self): return json.dumps(self.value).encode()
def open_url(request, timeout, context):
  assert request.get_header("X-api-key") == "server-secret"
  return Response(samples.pop(0))
g["ssl"].create_default_context = lambda cafile: object()
g["urllib"].request.urlopen = open_url
m["collect_csqtt"](db, 100)
assert db.execute("SELECT COUNT(*) FROM traffic").fetchone()[0] == 0
m["collect_csqtt"](db, 200)
assert db.execute("SELECT peer,rx,tx FROM traffic").fetchall() == [("CSQTT · Alice Phone", 6, 9)]
`
	path := filepath.Join("vpn-bot", "files", "vpn-stats.py")
	cmd := exec.Command(python, "-c", test, path)
	out, err := cmd.CombinedOutput()
	if err != nil {
		t.Fatalf("CSQTT collector test failed: %v\n%s", err, out)
	}
}
