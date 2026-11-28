package backup

import (
	"os/exec"
	"testing"
)

// Use a real TCP connection so peer address checks, EOF and short reads behave as on the tunnel.
func TestMirrorTransfer(t *testing.T) {
	script := `
import hashlib, importlib.util, json, pathlib, socket, threading, tempfile
spec = importlib.util.spec_from_file_location("mirror", "../../agent/backup/files/backup-mirror.py")
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
with tempfile.TemporaryDirectory() as tmp:
    m.LOCAL = pathlib.Path(tmp) / "local"
    m.MIRROR = pathlib.Path(tmp) / "peer"
    m.LOCAL.mkdir()
    cfg = dict(node="exit", peer="exit", key="test", peer_ip="127.0.0.1", keep=2)
    def transfer(client_cfg=cfg, serve=m.serve):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1",0))
            listener.listen()
            def reply():
                s, _ = listener.accept()
                with s: serve(s, cfg)
            t = threading.Thread(target=reply)
            t.start()
            try:
                with socket.create_connection(listener.getsockname(), timeout=3) as s: m.receive(s,client_cfg)
            finally: t.join(5)
    for i in range(3):
        base = f"exit-20260101-00000{i}"
        data = str(i).encode() * 150000
        archive = m.LOCAL / (base + ".tar.gz.age")
        archive.write_bytes(data)
        checksum = m.LOCAL / (base + ".sha256")
        checksum.write_text(hashlib.sha256(data).hexdigest())
        transfer()
        assert (m.MIRROR / archive.name).read_bytes() == data
    transfer()
    assert len(list(m.MIRROR.iterdir())) == 2
    def serve_incomplete(conn, config):
        with conn.makefile("rb") as stream:
            assert stream.readline() == config["key"].encode() + b"\n"
            header = ["exit-20260101-000003.tar.gz.age", len(data), hashlib.sha256(data).hexdigest()]
            conn.sendall(json.dumps(header).encode() + b"\n")
            assert stream.read(1) == b"Y"
            conn.sendall(data[:100])
    try: transfer(serve=serve_incomplete)
    except ValueError as error: assert "incomplete archive" in str(error)
    else: raise AssertionError("accepted an incomplete archive")
    assert (m.MIRROR / archive.name).read_bytes() == data
    assert len(list(m.MIRROR.iterdir())) == 2
    checksum.write_text("0" * 64)
    for config in (cfg, dict(cfg,key="wrong")):
        try: transfer(config)
        except ValueError: pass
        else: raise AssertionError("accepted bad checksum or peer key")
        assert (m.MIRROR / archive.name).read_bytes() == data
    assert len(list(m.MIRROR.iterdir())) == 2
`
	cmd := exec.Command("python3", "-B", "-c", script)
	if output, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("mirror: %v\n%s", err, output)
	}
}
