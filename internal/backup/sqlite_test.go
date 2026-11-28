package backup

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"

	"filippo.io/age"
)

func TestSQLiteSnapshotRestoresExactPath(t *testing.T) {
	for _, name := range []string{"bash", "python3", "sqlite3"} {
		if _, err := exec.LookPath(name); err != nil {
			t.Skipf("%s unavailable", name)
		}
	}
	backupScript, err := os.ReadFile("../../agent/backup/files/vpnkit-backup.sh")
	if err != nil {
		t.Fatal(err)
	}
	restoreScript, err := os.ReadFile("../../agent/backup/files/vpnkit-restore.sh")
	if err != nil {
		t.Fatal(err)
	}
	between := func(s, a, b string) string {
		t.Helper()
		i := strings.Index(s, a)
		j := strings.Index(s, b)
		if i < 0 || j <= i {
			t.Fatalf("script section missing: %s", a)
		}
		return s[i:j]
	}
	dir := t.TempDir()
	db := filepath.Join(dir, "with_under", "state_file.db")
	if err := os.MkdirAll(filepath.Dir(db), 0700); err != nil {
		t.Fatal(err)
	}
	cmd := exec.Command("sqlite3", db, "create table sample (v text); insert into sample values ('saved');")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("create: %s: %v", out, err)
	}
	snapshot := between(string(backupScript), "mkdir -p \"$tmp/sqlite\"", "# 1а.")
	restore := between(string(restoreScript), "  restore_db() {", "\nfi\n\nAWG_SRC=")
	script := "set -euo pipefail\nlog() { :; }\nfail() { echo \"$*\" >&2; exit 1; }\n" + snapshot + "\nrm -- \"$SQLITE\"\nSTAGE=$tmp\n" + restore
	cmd = exec.Command("bash", "-c", script)
	cmd.Env = append(os.Environ(), "tmp="+dir, "SQLITE="+db)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("snapshot/restore: %s: %v", out, err)
	}
	cmd = exec.Command("sqlite3", db, "select v from sample;")
	if out, err := cmd.CombinedOutput(); err != nil || strings.TrimSpace(string(out)) != "saved" {
		t.Fatalf("restored data: %s: %v", out, err)
	}
}

func TestBackupExpandsPathPatterns(t *testing.T) {
	script, err := os.ReadFile("../../agent/backup/files/vpnkit-backup.sh")
	if err != nil {
		t.Fatal(err)
	}
	s := string(script)
	start, end := strings.Index(s, "set -f\nlist=()"), strings.Index(s, "# 3. архив")
	if start < 0 || end <= start {
		t.Fatal("path selection section missing")
	}
	dir := t.TempDir()
	for _, name := range []string{"amneziawg-1", "amneziawg-2"} {
		if err := os.Mkdir(filepath.Join(dir, name), 0700); err != nil {
			t.Fatal(err)
		}
	}
	cmd := exec.Command("bash", "-c", s[start:end]+"\nprintf '%s\\n' \"${list[@]}\"")
	cmd.Env = append(os.Environ(), "PATHS="+filepath.Join(dir, "amneziawg-*"), "EXCLUDES=*.log")
	out, err := cmd.CombinedOutput()
	if err != nil || len(strings.Fields(string(out))) != 2 {
		t.Fatalf("path expansion: %s: %v", out, err)
	}
}

func TestBackupAndRestoreDryRun(t *testing.T) {
	if _, err := exec.LookPath("go"); err != nil {
		t.Skip(err)
	}
	dir := t.TempDir()
	helper := `package main
import ("io"; "os"; "strings"; "filippo.io/age")
func main() {
 fail := func(err error) { if err != nil { panic(err) } }
 if os.Args[1] == "-R" {
  b,e:=os.ReadFile(os.Args[2]); fail(e); r,e:=age.ParseX25519Recipient(strings.TrimSpace(string(b))); fail(e)
  f,e:=os.Create(os.Args[4]); fail(e); w,e:=age.Encrypt(f,r); fail(e); _,e=io.Copy(w,os.Stdin); fail(e); fail(w.Close()); fail(f.Close())
 } else {
  b,e:=os.ReadFile(os.Args[3]); fail(e); id,e:=age.ParseX25519Identity(strings.TrimSpace(string(b))); fail(e)
  f,e:=os.Open(os.Args[4]); fail(e); r,e:=age.Decrypt(f,id); fail(e); _,e=io.Copy(os.Stdout,r); fail(e)
 }
}`
	source := filepath.Join(dir, "age.go")
	if err := os.WriteFile(source, []byte(helper), 0600); err != nil {
		t.Fatal(err)
	}
	ageBin := filepath.Join(dir, "age")
	cmd := exec.Command("go", "build", "-o", ageBin, source)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build age helper: %s: %v", out, err)
	}
	id, err := age.GenerateX25519Identity()
	if err != nil {
		t.Fatal(err)
	}
	key, rcpt := filepath.Join(dir, "age.key"), filepath.Join(dir, "recipients")
	if err := os.WriteFile(key, []byte(id.String()), 0600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(rcpt, []byte(id.Recipient().String()), 0600); err != nil {
		t.Fatal(err)
	}
	payload := filepath.Join(dir, "data")
	if err := os.WriteFile(payload, []byte("test"), 0600); err != nil {
		t.Fatal(err)
	}
	// cloud images may have no /etc/network/interfaces. The backup records the
	// running interface, address and default route as the restore source.
	ip := `#!/bin/sh
case "$*" in
  '-br a') echo 'ens3 UP 192.0.2.40/24 2001:db8::40/64' ;;
  '-4 route show') echo 'default via 192.0.2.1 dev ens3 proto dhcp' ;;
esac
`
	if err := os.WriteFile(filepath.Join(dir, "ip"), []byte(ip), 0700); err != nil {
		t.Fatal(err)
	}
	conf, outDir, peerDir := filepath.Join(dir, "backup.conf"), filepath.Join(dir, "out"), filepath.Join(dir, "peer")
	if err := os.WriteFile(conf, []byte("NODE=test\nPATHS="+payload+"\nKEEP=7\nPEER=\n"), 0600); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile("../../agent/backup/files/vpnkit-backup.sh")
	if err != nil {
		t.Fatal(err)
	}
	s := strings.NewReplacer("export PATH=/usr/sbin:/usr/bin:/sbin:/bin", "export PATH="+dir+":/usr/sbin:/usr/bin:/sbin:/bin", "CONF=/etc/vpnkit/backup.conf", "CONF="+conf, "RCPT=/etc/vpnkit/backup.recipients", "RCPT="+rcpt, "OUT=/var/backups/vpnkit", "OUT="+outDir, "PEER_DIR=/var/backups/vpnkit-peer", "PEER_DIR="+peerDir).Replace(string(raw))
	cmd = exec.Command("bash", "-c", s)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("backup: %s: %v", out, err)
	}
	archives, err := filepath.Glob(filepath.Join(outDir, "*.tar.gz.age"))
	if err != nil || len(archives) != 1 {
		t.Fatalf("archive: %v, %v", archives, err)
	}
	raw, err = os.ReadFile("../../agent/backup/files/vpnkit-restore.sh")
	if err != nil {
		t.Fatal(err)
	}
	s = strings.Replace(string(raw), "export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "export PATH="+dir+":/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", 1)
	restore := filepath.Join(dir, "restore.sh")
	if err := os.WriteFile(restore, []byte(s), 0700); err != nil {
		t.Fatal(err)
	}
	cmd = exec.Command("bash", restore, archives[0], key, "--dry-run")
	if out, err := cmd.CombinedOutput(); err != nil || !strings.Contains(string(out), "DRY-RUN завершён") ||
		!strings.Contains(string(out), "192.0.2.40 (gw 192.0.2.1, iface ens3)") {
		t.Fatalf("restore: %s: %v", out, err)
	}
	// A failing age must not publish an archive, and the script must report the failure.
	if err := os.WriteFile(ageBin, []byte("#!/bin/sh\nexit 42\n"), 0700); err != nil {
		t.Fatal(err)
	}
	backup := strings.NewReplacer("export PATH=/usr/sbin:/usr/bin:/sbin:/bin", "export PATH="+dir+":/usr/sbin:/usr/bin:/sbin:/bin", "CONF=/etc/vpnkit/backup.conf", "CONF="+conf, "RCPT=/etc/vpnkit/backup.recipients", "RCPT="+rcpt, "OUT=/var/backups/vpnkit", "OUT="+outDir, "PEER_DIR=/var/backups/vpnkit-peer", "PEER_DIR="+peerDir).Replace(string(mustRead(t, "../../agent/backup/files/vpnkit-backup.sh")))
	cmd = exec.Command("bash", "-c", backup)
	result, err := cmd.CombinedOutput()
	if err == nil || !strings.Contains(string(result), "age завершился с кодом 42") {
		t.Fatalf("age failure: %s: %v", result, err)
	}
}

func mustRead(t *testing.T, path string) []byte {
	t.Helper()
	b, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	return b
}
