package agent

import (
	"os/exec"
	"testing"
)

func TestGeminiDomainAllowlistFetcher(t *testing.T) {
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("python3 is needed to test Gemini allowlist")
	}
	script := `
import io, runpy

scope = runpy.run_path("gemini-route/files/gemini-domains.py")
fetch = scope["fetch_domains"]
static = scope["static_domains"]

class Reply:
    def __init__(self, text): self.text = text
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def read(self, size): return self.text.encode()

lists = {
    "google-deepmind": "domain:gemini.google.com\ninclude:deepmind-extra\nkeyword:must-not-pass\n",
    "deepmind-extra": "full:aistudio.google.com @cn\ninvalid value\n",
}
def opener(request, timeout):
    return Reply(lists[request.full_url.rsplit("/", 1)[1]])

result = fetch(opener)
assert result == sorted(set(static()) | {"gemini.google.com", "aistudio.google.com"}), result
assert static() == sorted(static())

try:
    fetch(lambda request, timeout: Reply("include:../../bad\n"))
except ValueError:
    pass
else:
    raise AssertionError("invalid include must fail closed")

try:
    fetch(lambda request, timeout: Reply("keyword:only\n"))
except ValueError:
    pass
else:
    raise AssertionError("empty upstream list must fail closed")
`
	out, err := exec.Command(python, "-B", "-c", script).CombinedOutput()
	if err != nil {
		t.Fatalf("Gemini allowlist test failed: %v\n%s", err, out)
	}
}
