package agent

import (
	"os/exec"
	"strings"
	"testing"
)

func TestMonitoringInstallsConntrackOnlyOnExit(t *testing.T) {
	bash, err := exec.LookPath("bash")
	if err != nil {
		t.Skip("bash is required to test the installer")
	}
	install, ok := Step("monitoring", "install")
	if !ok {
		t.Fatal("monitoring install step is missing")
	}
	const setup = `
set -euo pipefail
VK_RUN=$1
VK_ROLE=$2
VK_NODE=test-node
VK_EXIT_IP= VK_PEER_NAME= VK_PEER_TUN= VK_PEER_PUBLIC= VK_PEER_TCP=
VK_SERVICES_EXTRA= VK_TG_TOKEN= VK_TG_CHATS=
command mkdir -p "$VK_RUN/src"
for file in vpnkit-watch.sh vpnkit-load.py vpnkit-versions.sh vpnkit-conntrack vpnkit-conntrack.service vpnkit-conntrack.timer; do
  printf 'fixture\n' > "$VK_RUN/src/$file"
done
apt_install() { printf 'apt %s\n' "$*"; }
mkdir() { :; }
chmod() { :; }
put() { cat >/dev/null; printf 'put %s\n' "$1"; }
systemctl() { printf 'systemctl %s\n' "$*"; }
say() { :; }
die() { echo "$*" >&2; exit 1; }
`
	for _, role := range []string{"exit", "entry", "solo"} {
		t.Run(role, func(t *testing.T) {
			cmd := exec.Command(bash, "-s", "--", t.TempDir(), role)
			cmd.Stdin = strings.NewReader(setup + "\n" + install)
			out, err := cmd.CombinedOutput()
			if err != nil {
				t.Fatalf("installer failed: %v\n%s", err, out)
			}
			got := string(out)
			if role == "exit" {
				for _, want := range []string{
					"apt conntrack", "put /usr/local/sbin/vpnkit-conntrack",
					"put /etc/systemd/system/vpnkit-conntrack.service",
					"put /etc/systemd/system/vpnkit-conntrack.timer",
					"systemctl enable -q --now vpnkit-conntrack.timer",
				} {
					if !strings.Contains(got, want) {
						t.Errorf("exit installer output missing %q:\n%s", want, got)
					}
				}
			} else if strings.Contains(got, "vpnkit-conntrack") || strings.Contains(got, "apt conntrack") {
				t.Errorf("%s installer unexpectedly configured conntrack:\n%s", role, got)
			}
		})
	}
}
