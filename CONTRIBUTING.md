# Contributing to SongFilm

Thanks for your interest in improving SongFilm! This guide covers local setup, the checks every pull request must pass, and the conventions the codebase follows.

## Ways to contribute

- **Report bugs** with the [bug report template](https://github.com/songfilm-ai/songfilm/issues/new/choose).
- **Suggest features** with the feature request template. For large changes, please open an issue first so we can agree on the approach before you write code.
- **Improve the docs.** Typos, unclear steps, and missing explanations are all worth a PR.
- **Send code** for bugs or accepted feature requests.

If the problem is in planning, ComfyUI bindings, QC scoring, or assembly, it probably belongs in [`mvdirector`](https://github.com/songfilm-ai/mvdirector) rather than here.

## Development setup

Follow the [Quick start](README.md#quick-start-demo-mode) to clone `songfilm`, `mvdirector`, and `weaveshift` side by side and install both apps. In short:

**macOS / Linux:**

```bash
# Backend
cd backend
python3 -m venv .venv
.venv/bin/pip install -e ../../mvdirector -e ../../weaveshift -e ".[dev]"
.venv/bin/uvicorn songfilm_api.main:app --reload

# Frontend (second terminal)
cd frontend
npm install
npm run dev
```

**Windows (PowerShell):**

```powershell
# Backend
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -e ..\..\mvdirector -e ..\..\weaveshift -e ".[dev]"
.\.venv\Scripts\uvicorn songfilm_api.main:app --reload

# Frontend (second terminal)
cd frontend
npm install
npm run dev
```

Demo Mode needs no GPU, ComfyUI server, or API keys, so you can develop and test the whole pipeline offline. Configuration is described in [docs/configuration.md](docs/configuration.md).

## Checks before opening a pull request

CI runs all of these, and every one must pass:

```bash
# Backend (on Windows PowerShell, use .\.venv\Scripts\...)
cd backend
.venv/bin/pytest -n auto   # heavy audio DSP and ComfyUI probes are stubbed by default
.venv/bin/pytest -n auto --real-audio   # optional: full mvdirector DSP (CI runs this nightly)
.venv/bin/ruff check . ../scripts
.venv/bin/ruff format --check . ../scripts
.venv/bin/mypy && .venv/bin/mypy ../scripts
cd ..
python3 scripts/check_oss_model_agnostic.py
python3 scripts/check_prompt_writers.py

# Frontend (same on macOS, Linux, and Windows)
cd frontend
npm run typecheck
npm test
npm run build
```

## Conventions

### General

- **Keep it simple (YAGNI, DRY, KISS).** Build what the change needs, reuse existing helpers, and prefer plain control flow over clever abstractions.
- **No hardcoded environment values.** Hosts, ports, paths, secrets, and limits belong in [`config.py`](backend/src/songfilm_api/config.py) (backend) or `vite.config.ts` / `import.meta.env` (frontend). Document every new variable in [docs/configuration.md](docs/configuration.md) and the matching `.env.example`.
- **Keep the frontend and backend separate.** They only talk over the REST contract in [`schemas.py`](backend/src/songfilm_api/schemas.py) ↔ [`types.ts`](frontend/src/types.ts). When you change one side, update the other in the same PR.

### Backend

- Routers (`routers/*.py`) validate input and delegate. Business logic and stage gates live in `service.py` (with audio mix orchestration in `mix_service.py`, Shorts in `shorts.py`, and audio mastering in `audio_polish.py`), and Co-Director logic lives in `assistant.py`.
- Call `mvdirector` through its public `mvdirector.api` functions wherever possible.
- Validate every identifier that ends up in a filesystem path with `_require_safe_id` / `validate_safe_id`, and resolve project files through `Project.path()`.
- Add or extend a test in `backend/tests/` for every behavior change. Tests run in Demo Mode against a temporary data directory.

### Frontend

- All HTTP calls go through [`api.ts`](frontend/src/api.ts). Don't call `fetch` from components.
- The TypeScript config is strict (`noUnusedLocals`, `noUnusedParameters`). Keep it that way.

### Commits and pull requests

- Use [Conventional Commits](https://www.conventionalcommits.org/) style messages, e.g. `feat: add plate regeneration`, `fix: reject empty lyrics upload`, `docs: clarify Live Mode setup`.
- Keep each PR focused on one change, describe what it does and how you tested it, and add an entry under `Unreleased` in [`CHANGELOG.md`](CHANGELOG.md) for anything users will notice.

## Security issues

Please do not open public issues for vulnerabilities. Follow [`SECURITY.md`](SECURITY.md) instead.

## License

SongFilm is licensed under the [Mozilla Public License 2.0](LICENSE), and contributions are accepted under the same license. Every new source file (`.py`, `.ts`, `.tsx`, `.mjs`, `.css`) must start with the three-line MPL-2.0 notice used in the existing files; `backend/tests/test_license_headers.py` fails if one is missing.
