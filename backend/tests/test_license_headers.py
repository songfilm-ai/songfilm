# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Every source file carries the MPL-2.0 notice."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

PY_NOTICE = (
    "# This Source Code Form is subject to the terms of the Mozilla Public\n"
    "# License, v. 2.0. If a copy of the MPL was not distributed with this\n"
    "# file, You can obtain one at https://mozilla.org/MPL/2.0/.\n"
)
JS_NOTICE = (
    "// This Source Code Form is subject to the terms of the Mozilla Public\n"
    "// License, v. 2.0. If a copy of the MPL was not distributed with this\n"
    "// file, You can obtain one at https://mozilla.org/MPL/2.0/.\n"
)
CSS_NOTICE = (
    "/* This Source Code Form is subject to the terms of the Mozilla Public\n"
    " * License, v. 2.0. If a copy of the MPL was not distributed with this\n"
    " * file, You can obtain one at https://mozilla.org/MPL/2.0/. */\n"
)


def _source_files() -> list[Path]:
    files: list[Path] = []
    for base, patterns in (
        (ROOT / "backend/src", ("*.py",)),
        (ROOT / "backend/tests", ("*.py",)),
        (ROOT / "scripts", ("*.py",)),
        (ROOT / "frontend/src", ("*.ts", "*.tsx", "*.css")),
        (ROOT / "frontend/tests", ("*.mjs",)),
    ):
        for pattern in patterns:
            files.extend(p for p in base.rglob(pattern) if "__pycache__" not in p.parts)
    vite_config = ROOT / "frontend/vite.config.ts"
    if vite_config.is_file():
        files.append(vite_config)
    return sorted(set(files))


def _expected_notice(path: Path) -> str:
    if path.suffix == ".py":
        return PY_NOTICE
    if path.suffix == ".css":
        return CSS_NOTICE
    return JS_NOTICE


def test_every_source_file_starts_with_the_mpl_notice() -> None:
    files = _source_files()
    assert files, "no source files discovered"
    missing: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        body = text.split("\n", 1)[1] if text.startswith("#!") else text  # keep the shebang first
        if not body.startswith(_expected_notice(path)):
            missing.append(str(path.relative_to(ROOT)))
    assert not missing, f"missing the MPL-2.0 notice: {missing}"


def test_license_file_is_the_mpl_2_text() -> None:
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith("Mozilla Public License Version 2.0")
    assert "Exhibit A - Source Code Form License Notice" in text
