## Summary

<!-- What does this change and why? Link any related issue, e.g. "Closes #123". -->

## How was this tested?

<!-- Commands you ran, and manual steps in Demo or Live Mode. -->

## Checklist

- [ ] Backend: `pytest -n auto`, `ruff check . ../scripts`, `ruff format --check . ../scripts`, `mypy && mypy ../scripts`, `python3 scripts/check_oss_model_agnostic.py`, and `python3 scripts/check_prompt_writers.py` pass
- [ ] Frontend: `npm run typecheck`, `npm test`, and `npm run build` pass
- [ ] `schemas.py` and `types.ts` stay in sync (if the API contract changed)
- [ ] New settings are documented in `docs/configuration.md` and the matching `.env.example`
- [ ] User-facing changes are noted under `Unreleased` in `CHANGELOG.md`
