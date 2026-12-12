# healthcheck

Checks whether URLs and APIs are up and responding correctly. Python 3.8+, no packages to install.

## Files
| File | Purpose |
|---|---|
| `healthcheck.py` | The tool |
| `checks.json` | Your checks (edit this) |
| `.env` | Secrets and settings, e.g. `API_TOKEN` (never share or commit) |
| `.env.example` | Template for `.env` |
| `urls.txt` | Simple list of URLs, one per line |
| `run.bat` / `run.sh` | One-click run for Windows / Mac-Linux |

## Setup
1. Install Python from python.org (tick "Add Python to PATH").
2. Edit `.env` with your real values.
3. Edit `checks.json` with your URLs (`${NAME}` is replaced from `.env`).

## Run
```
python healthcheck.py https://example.com        # one or more URLs
python healthcheck.py -f urls.txt                # URLs from a file
python healthcheck.py -c checks.json             # full API checks
python healthcheck.py -c checks.json --watch 60  # repeat every 60 seconds
python healthcheck.py -c checks.json --json      # JSON output
```
On Mac/Linux use `python3`. Exit code is 0 if everything passes, 1 if anything fails.

## In Visual Studio / VS Code
Open the folder, open the terminal (View > Terminal) and run the commands above.
In Visual Studio you can also set `-c checks.json` under Debug > Properties > Script Arguments.

## Check options (in checks.json)
`url`, `name`, `method`, `headers`, `json`, `body`, `expect_status`, `expect_text`,
`expect_regex`, `expect_json` (dotted paths, `"*"` = must exist), `max_ms`, `timeout`,
`retries`, `verify_ssl`, `follow_redirects`, `cert_warn_days`.
