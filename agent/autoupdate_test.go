package agent

import (
	"os/exec"
	"testing"
)

func TestAutoupdateSelectsAgedReleaseAndRecoversInterruptedSwap(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python is needed for the autoupdate simulation")
	}
	script := `
import datetime as dt
import pathlib
import runpy
import tempfile

m = runpy.run_path("autoupdate/files/autoupdate.py")
g = m["update_component"].__globals__
now = dt.datetime(2026, 1, 15, tzinfo=dt.timezone.utc)
def release(tag, days, prerelease=False):
    return dict(tag_name=tag, published_at=(now - dt.timedelta(days=days)).isoformat(),
                draft=False, prerelease=prerelease)
releases = [release("v1.14.8", 5), release("v1.14.9", 3), release("v1.14.10", 2),
            release("v1.14.11", 8, True), release("v1.15.1", 8)]
select = m["select_release"]
assert select(releases, (1,14,6),4,True,[],now)["tag_name"] == "v1.14.8"
assert select(releases, (1,14,6),3,True,[],now)["tag_name"] == "v1.14.9"
assert select(releases, (1,14,6),3,False,[],now)["tag_name"] == "v1.15.1"
assert not select(releases, (1,14,6),4,True,["v1.14.8"],now)
with tempfile.TemporaryDirectory() as t:
    state = pathlib.Path(t)
    g["STATE"] = state
    actions = []
    g["restart"] = lambda units: actions.append(units)
    g["notify"] = lambda message: None
    target = state / "binary"
    target.write_bytes(b"candidate")
    snap = state / "xray.snapshot-test"
    snap.mkdir()
    (snap / "0").write_bytes(b"previous")
    meta = {"targets": [str(target)], "units": ["app"], "name": "xray", "snapshot": snap.name}
    m["save"]("pending.json", meta)
    m["recover_pending"]()
    assert target.read_bytes() == b"previous" and actions == [["app"]]
    assert not (state / "pending.json").exists() and not snap.exists()
    target.write_bytes(b"installed")
    m["save"]("pending.json", meta)
    m["save"]("versions.json", {"xray": {"last_transaction": snap.name}})
    m["recover_pending"]()
    assert target.read_bytes() == b"installed" and actions == [["app"]]
    assert not (state / "pending.json").exists()
`
	out, err := exec.Command(python, "-B", "-c", script).CombinedOutput()
	if err != nil {
		t.Fatalf("autoupdate simulation: %v\n%s", err, out)
	}
}
