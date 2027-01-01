# Contributing

Issues, bug reports and pull requests are welcome.

- Keep a change small and say what it fixes. Add or adjust a test in `tests/`. (They run offline against the fake
  CLIs: `cd tests && PYTHONPATH=../src ../.venv/bin/python -m unittest discover -s .`.)
- Anything the Bot says to users goes through `tr("中文", …)` with an English entry in
  `src/coding_wand/i18n_en.py`; `tests/test_i18n.py` checks both.
- Don't put credentials, real session records or real conversations in tests or samples.

## The console

Run its tests from the repository's root, with the same `.venv` as the Bot's. (The console's own code needs only the
standard library; its tests also load the Bot.)

- **Unit suite**: `cd console && ../.venv/bin/python -m unittest discover -s tests -t .`
- **Deploy suite** (the installer and admin scripts, offline):
  `.venv/bin/python -m unittest discover -s deploy/console -p 'test_deploy_console*.py'`
- **The page's rules in Node** (22 or later): `node --test "console/pagedev/tests/*.test.mjs"`
- **Browser suites**, against `console/pagedev/mock_server.py` in headless Chromium. They need an installed Playwright
  with its Chromium, named by `PLAYWRIGHT_DIR` (the `playwright` package directory; `BROWSER_LIBS` is an optional
  `LD_LIBRARY_PATH` for the browser, `PYTHON` the interpreter for the mock):
  `PLAYWRIGHT_DIR=/path/to/node_modules/playwright node console/pagedev/tests/e2e.cjs`, and the same for `e2e2.cjs`,
  `asks_e2e.cjs`, `boards_e2e.cjs`, `extras_e2e.cjs`, `en_e2e.cjs`.
- **Together** (the service with the real Bot and the Bot's fake CLIs, a few minutes):
  `cd console && ../.venv/bin/python -m unittest discover -s together -t .`. Its browser half is
  `PLAYWRIGHT_DIR=... PYTHON=.venv/bin/python node console/together/page_e2e.cjs`.

Where things are:

- `console/zcb_console/`: the service (HTTP API, store, the link to its Bot, admin commands). `static/` is the page.
- `console/zcb_auth/`: the login module (accounts, TOTP, devices, its own pages).
- `console/tests/`: the unit suite.
- `console/pagedev/`: `mock_server.py`, a mock of the service for working on the page. `tests/` has the Node and
  browser tests.
- `console/together/`: the service and a real Bot run together. `local.py` starts such a pair to try by hand.
- `deploy/console/`: the server install (`install.sh`, `uninstall.sh`, `release.sh`, `console-admin`, the unit and
  nginx templates) and its tests.
- `deploy/console-desktop/`: the Windows and Mac way (`console_desktop.py`, the login-start installers).
- `android-console/`: the Android app around the page. Its tests need no phone and no Android tools:
  `python3 -m unittest discover -s android-console/tests`.

## Licensing of contributions

This project is distributed under the PolyForm Noncommercial License 1.0.0, and the maintainers
also offer commercial licenses to companies. So that this stays possible, by submitting a
contribution you agree that it is licensed to the maintainers under the terms of the
[Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0), which lets it be included in
both the noncommercial and the commercial editions. You keep the copyright to your work.

---

# 参与贡献（中文）

欢迎提 issue、报 bug 和提 pull request。

- 一次改动尽量小，说明它修的是什么；在 `tests/` 里加或改一条测试（测试离线跑，对着假 CLI：
  `cd tests && PYTHONPATH=../src ../.venv/bin/python -m unittest discover -s .`）。
- Bot 对用户说的每一句话都走 `tr("中文", …)`，并在 `src/coding_wand/i18n_en.py` 里有英文；
  `tests/test_i18n.py` 两边都查。
- 测试和样例里不要放凭据、真实的会话记录或真实对话。

## 贡献的许可

本项目按 PolyForm Noncommercial License 1.0.0 发布，维护者同时向公司提供商业授权。为了让这件事可行，
你提交贡献即表示同意：这份贡献按 [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0) 的条款
授权给维护者，可以同时放进非商业版和商业版。你保留自己作品的版权。
