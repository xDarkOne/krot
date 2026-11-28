#!/usr/bin/env python3
"""Fetch the narrow Gemini domain allowlist used by gemini-route.

The caller must keep its previous file when this program fails: a partial or
unexpected upstream response must never widen the SOCKS allowlist.
"""
import argparse
import re
import sys
import urllib.request

SOURCE = "https://raw.githubusercontent.com/v2fly/domain-list-community/master/data"
ROOT = "google-deepmind"
MAX_DEPTH = 3
MAX_FILES = 32
MAX_BODY = 1024 * 1024
MAX_DOMAINS = 4096
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
DOMAIN_RE = re.compile(
    r"^(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$"
)


def static_domains():
    """Core Gemini endpoints and additions used before the first refresh."""
    return sorted({
        "gemini.google.com",
        "aistudio.google.com",
        "generativelanguage.googleapis.com",
        "notebooklm.google.com",
        "gemini.gstatic.com",
        "gemini.app.google",
        "assistant-s3-pa.googleapis.com",
        "signaler-pa.clients6.google.com",
        "aitestkitchen.withgoogle.com",
        "opal.withgoogle.com",
        "notebook-pa.googleapis.com",
    })


def _url(name):
    if not NAME_RE.fullmatch(name):
        raise ValueError(f"invalid include name: {name!r}")
    return f"{SOURCE}/{name}"


def _read(name, opener):
    request = urllib.request.Request(_url(name), headers={"User-Agent": "vpnkit-gemini-domains"})
    with opener(request, timeout=25) as response:
        body = response.read(MAX_BODY + 1)
    if len(body) > MAX_BODY:
        raise ValueError(f"{name}: response is too large")
    return body.decode("utf-8", "strict")


def _domain(line):
    line = line.split("@", 1)[0].strip()
    if line.startswith(("regexp:", "keyword:")):
        return None
    line = line.removeprefix("full:").removeprefix("domain:").split()[0]
    if not DOMAIN_RE.fullmatch(line):
        return None
    return line


def fetch_domains(opener=None):
    """Return upstream google-deepmind plus local seeds, or raise without a partial result."""
    opener = opener or urllib.request.urlopen
    domains, seen = set(), set()

    def expand(name, depth):
        if depth > MAX_DEPTH:
            raise ValueError("include nesting is too deep")
        if name in seen:
            return
        if len(seen) >= MAX_FILES:
            raise ValueError("too many included lists")
        seen.add(name)
        for raw in _read(name, opener).splitlines():
            line = raw.split("#", 1)[0].strip()
            if not line:
                continue
            if line.startswith("include:"):
                expand(line[len("include:"):].strip(), depth + 1)
                continue
            domain = _domain(line)
            if domain:
                domains.add(domain)
                if len(domains) > MAX_DOMAINS:
                    raise ValueError("too many domains")

    expand(ROOT, 0)
    if not domains:
        raise ValueError("upstream returned no usable Gemini domains")
    return sorted(domains.union(static_domains()))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--offline", action="store_true", help="print only the reviewed local seed")
    args = parser.parse_args()
    domains = static_domains() if args.offline else fetch_domains()
    print("\n".join(domains))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"gemini domains: {error}", file=sys.stderr)
        sys.exit(1)
