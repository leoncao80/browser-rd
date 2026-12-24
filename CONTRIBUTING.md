# Contributing

Thanks for helping improve browser-rd!

## Development setup

- Python 3.10+
- Linux X11 (for capture/input tests) or a headless X server such as Xvfb
- Dependencies: `pip install -r requirements.txt`

## Tests

```bash
python3 -m py_compile agent.py
python3 tests/test_security.py
python3 tests/test_files.py
python3 tests/test_display.py
python3 tests/test_config.py
python3 tests/test_wayland.py
python3 tests/test_access.py
python3 tests/test_ops.py
python3 tests/test_audio.py
python3 tests/test_repo.py
# live smoke test against a running agent (token from ~/.config/rd-agent/token or RD_TOKEN):
python3 tests/ws_test.py http://127.0.0.1:8797
```

`tests/test_security.py`, `tests/test_files.py`, `tests/test_display.py`, `tests/test_config.py`, `tests/test_wayland.py`, `tests/test_access.py`, `tests/test_ops.py`, and `tests/test_audio.py` do not need a display, X11, Wayland, or a sound card; they use dummy input backends and fake audio capture. `tests/test_repo.py` only checks repo files and docs.

## Code style and scope

- Keep `agent.py` runnable as a single file without a build step or node toolchain.
- Prefer Python standard library; new third-party dependencies need a clear reason and should be added to `requirements.txt` and `THIRD_PARTY_NOTICES.md`.
- Do not add telemetry, analytics, or calls to third-party services.
- Security-sensitive changes: keep `Origin` checks, constant-time token comparison, rate limiting, and safe static-file handling intact; add tests in `tests/test_security.py`.
- Please license contributions under AGPL-3.0-or-later (same as the project) and add SPDX headers to new source files.

## Pull requests

Describe the behavior changed, how you tested it (OS/browser/device), and any security implications. Screenshots should use a clean test desktop with no personal information.
