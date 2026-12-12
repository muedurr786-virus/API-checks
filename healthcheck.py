#!/usr/bin/env python3
"""
healthcheck.py - check whether URLs and APIs are working properly.

Zero dependencies (Python 3.8+ standard library only).

Quick use:
    python healthcheck.py https://example.com https://api.github.com
    python healthcheck.py -f urls.txt                # one URL per line
    python healthcheck.py -c checks.json             # full API checks
    python healthcheck.py -c checks.json --watch 60  # repeat every 60s
    python healthcheck.py -c checks.json --json      # machine-readable output

Exit code is 0 if every check passes, 1 if any fail (handy for cron / CI).

Config file format (see checks.example.json):
{
  "defaults": {"timeout": 10, "retries": 1, "max_ms": 2000},
  "checks": [
    {
      "name": "Create user",
      "url": "https://api.example.com/users",
      "method": "POST",
      "headers": {"Authorization": "Bearer ${API_TOKEN}"},
      "json": {"name": "test"},
      "expect_status": [200, 201],
      "expect_text": "ok",
      "expect_json": {"data.id": "*", "status": "created"},
      "max_ms": 1500,
      "cert_warn_days": 14
    }
  ]
}
${ENV_VAR} placeholders in any string are replaced from the environment or
from a .env file (KEY=VALUE per line), so secrets never need to live in the
config file.
"""
import argparse
import json
import os
import re
import socket
import ssl
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from urllib.parse import urlparse

DEFAULTS = {
    "method": "GET",
    "timeout": 10,
    "retries": 1,          # extra attempts after the first failure
    "expect_status": None,  # None = any 2xx/3xx
    "max_ms": None,         # fail if slower than this
    "verify_ssl": True,
    "cert_warn_days": 14,   # fail if the TLS cert expires sooner than this
    "follow_redirects": True,
}


# ---------- helpers ----------

def load_dotenv(path=None):
    """Load KEY=VALUE lines from a .env file into os.environ.
    Real environment variables always win over the file."""
    candidates = [path] if path else [
        os.path.join(os.getcwd(), ".env"),
        os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"),
    ]
    for candidate in candidates:
        if not candidate or not os.path.isfile(candidate):
            continue
        with open(candidate, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip().removeprefix("export ").strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                os.environ.setdefault(key, value)
        return candidate
    return None


def expand_env(value):
    """Recursively replace ${VAR} with environment values."""
    if isinstance(value, str):
        return re.sub(r"\$\{(\w+)\}", lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: expand_env(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand_env(v) for v in value]
    return value


def json_lookup(data, path):
    """Dotted path lookup: 'data.items.0.id'. Raises on a missing key."""
    cur = data
    for part in path.split("."):
        if isinstance(cur, list):
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            cur = cur[part]
        else:
            raise KeyError(path)
    return cur


def cert_days_left(url, timeout):
    """Days until the server's TLS certificate expires (None if not applicable)."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    try:
        ctx = ssl.create_default_context()
        with socket.create_connection((parsed.hostname, parsed.port or 443), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=parsed.hostname) as tls:
                not_after = tls.getpeercert()["notAfter"]
        return (ssl.cert_time_to_seconds(not_after) - time.time()) / 86400
    except Exception:
        return None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


# ---------- a single attempt ----------

def attempt(check):
    """Make one request and return (ok, status, elapsed_ms, problems)."""
    problems = []
    headers = {"User-Agent": "healthcheck.py/1.0", **check.get("headers", {})}
    body = None
    if "json" in check:
        body = json.dumps(check["json"]).encode()
        headers.setdefault("Content-Type", "application/json")
    elif "body" in check:
        body = str(check["body"]).encode()

    req = urllib.request.Request(check["url"], data=body, headers=headers,
                                 method=check["method"].upper())

    handlers = []
    if not check["verify_ssl"]:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    if not check["follow_redirects"]:
        handlers.append(NoRedirect())
    opener = urllib.request.build_opener(*handlers)

    start = time.perf_counter()
    status, text = None, ""
    try:
        with opener.open(req, timeout=check["timeout"]) as resp:
            status = resp.status
            text = resp.read(5_000_000).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:   # 4xx/5xx still gives us a response
        status = e.code
        try:
            text = e.read(5_000_000).decode("utf-8", errors="replace")
        except Exception:
            pass
    except urllib.error.URLError as e:
        return False, None, (time.perf_counter() - start) * 1000, [f"connection failed: {e.reason}"]
    except (socket.timeout, TimeoutError):
        return False, None, (time.perf_counter() - start) * 1000, [f"timed out after {check['timeout']}s"]
    except Exception as e:
        return False, None, (time.perf_counter() - start) * 1000, [f"{type(e).__name__}: {e}"]
    elapsed = (time.perf_counter() - start) * 1000

    # status
    exp = check["expect_status"]
    if exp is None:
        if not (200 <= status < 400):
            problems.append(f"status {status}")
    else:
        allowed = exp if isinstance(exp, list) else [exp]
        if status not in allowed:
            problems.append(f"status {status}, expected {allowed}")

    # body text
    if check.get("expect_text") and check["expect_text"] not in text:
        problems.append(f"body missing text {check['expect_text']!r}")
    if check.get("expect_regex") and not re.search(check["expect_regex"], text):
        problems.append(f"body doesn't match /{check['expect_regex']}/")

    # JSON fields
    if check.get("expect_json"):
        try:
            data = json.loads(text)
        except ValueError:
            problems.append("response is not valid JSON")
        else:
            for path, want in check["expect_json"].items():
                try:
                    got = json_lookup(data, path)
                except (KeyError, IndexError, ValueError, TypeError):
                    problems.append(f"JSON field '{path}' missing")
                    continue
                if want != "*" and got != want:
                    problems.append(f"JSON '{path}' = {got!r}, expected {want!r}")

    # latency
    if check.get("max_ms") and elapsed > check["max_ms"]:
        problems.append(f"slow: {elapsed:.0f}ms > {check['max_ms']}ms")

    return not problems, status, elapsed, problems


# ---------- one check, with retries ----------

def run_check(check):
    result = {"name": check["name"], "url": check["url"]}
    attempts = check["retries"] + 1
    for n in range(attempts):
        ok, status, ms, problems = attempt(check)
        if ok:
            break
        if n < attempts - 1:
            time.sleep(0.5 * (2 ** n))   # simple backoff

    notes = list(problems)
    days = cert_days_left(check["url"], check["timeout"]) if check["verify_ssl"] else None
    if days is not None:
        result["cert_days_left"] = round(days, 1)
        if days < check["cert_warn_days"]:
            ok = False
            notes.append(f"TLS cert expires in {days:.0f} days")

    result.update(ok=ok, status=status, ms=round(ms), attempts=n + 1, problems=notes)
    return result


# ---------- loading checks ----------

def normalize(raw, defaults):
    check = {**DEFAULTS, **defaults, **raw}
    check = expand_env(check)
    check.setdefault("name", check["url"])
    return check


def load_checks(args):
    checks, defaults = [], {}
    if args.timeout is not None:
        defaults["timeout"] = args.timeout
    if args.retries is not None:
        defaults["retries"] = args.retries
    if args.max_ms is not None:
        defaults["max_ms"] = args.max_ms
    if args.insecure:
        defaults["verify_ssl"] = False

    for url in args.urls:
        checks.append(normalize({"url": url}, defaults))

    if args.file:
        with open(args.file) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    checks.append(normalize({"url": line}, defaults))

    if args.config:
        with open(args.config) as f:
            cfg = json.load(f)
        file_defaults = {**cfg.get("defaults", {}), **defaults}  # CLI flags win
        for raw in cfg.get("checks", []):
            checks.append(normalize(raw, file_defaults))

    for c in checks:
        if not urlparse(c["url"]).scheme:
            c["url"] = "https://" + c["url"]
    return checks


# ---------- output ----------

def paint(text, code):
    return f"\033[{code}m{text}\033[0m" if sys.stdout.isatty() else text


def print_report(results):
    width = max((len(r["name"]) for r in results), default=10)
    for r in results:
        mark = paint("PASS", "32") if r["ok"] else paint("FAIL", "31")
        status = r["status"] if r["status"] is not None else "---"
        line = f"{mark}  {r['name']:<{width}}  {status!s:>3}  {r['ms']:>5}ms"
        if r["attempts"] > 1:
            line += f"  (attempt {r['attempts']})"
        print(line)
        for p in r["problems"]:
            print(f"      {paint('-> ' + p, '33')}")
    failed = sum(not r["ok"] for r in results)
    summary = f"{len(results) - failed}/{len(results)} checks passed"
    print(paint(summary, "32" if not failed else "31"))


def run_all(checks, workers):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(run_check, checks))


def main():
    p = argparse.ArgumentParser(description="Check whether URLs and APIs are working.")
    p.add_argument("urls", nargs="*", help="URLs to check")
    p.add_argument("-f", "--file", help="text file with one URL per line")
    p.add_argument("-c", "--config", help="JSON file with detailed API checks")
    p.add_argument("-t", "--timeout", type=float, help="timeout in seconds (default 10)")
    p.add_argument("-r", "--retries", type=int, help="retries after a failure (default 1)")
    p.add_argument("--max-ms", type=int, dest="max_ms", help="fail if slower than this")
    p.add_argument("-k", "--insecure", action="store_true", help="skip TLS verification")
    p.add_argument("-w", "--workers", type=int, default=10, help="parallel checks (default 10)")
    p.add_argument("--watch", type=float, metavar="SECONDS", help="repeat every N seconds")
    p.add_argument("--json", action="store_true", help="print JSON instead of a table")
    p.add_argument("--env", help="path to a .env file (default: .env in the current or script folder)")
    args = p.parse_args()

    load_dotenv(args.env)

    try:
        checks = load_checks(args)
    except (OSError, ValueError, KeyError) as e:
        sys.exit(f"Could not load checks: {e}")
    if not checks:
        p.error("nothing to check: pass URLs, -f FILE, or -c CONFIG")

    try:
        while True:
            results = run_all(checks, args.workers)
            if args.json:
                print(json.dumps({"time": datetime.now().isoformat(timespec="seconds"),
                                  "results": results}, indent=2))
            else:
                if args.watch:
                    print(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}]")
                print_report(results)
            if not args.watch:
                sys.exit(0 if all(r["ok"] for r in results) else 1)
            time.sleep(args.watch)
    except KeyboardInterrupt:
        print()


if __name__ == "__main__":
    main()
