#!/usr/bin/env python3
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""AST-based CI gate enforcing one-way ShotSpec prompt/framing writes in songfilm."""

from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

_MIRRORED_ATTRS: frozenset[str] = frozenset({"still_prompt", "motion_prompt", "framing"})


def _iter_targets(target: ast.AST) -> list[ast.AST]:
    if isinstance(target, (ast.Tuple, ast.List)):
        out: list[ast.AST] = []
        for elt in target.elts:
            out.extend(_iter_targets(elt))
        return out
    if isinstance(target, ast.Starred):
        return _iter_targets(target.value)
    return [target]


def _is_spec_receiver(target: ast.AST) -> bool:
    if isinstance(target, ast.Attribute) and target.attr == "spec":
        return True
    return isinstance(target, ast.Name) and (target.id == "spec" or target.id.endswith("_spec"))


def _check_file(path: Path, rel: str) -> list[str]:
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel)
    except (OSError, SyntaxError) as exc:
        return [f"{rel}: parse error: {exc}"]

    violations: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for raw_target in node.targets:
                for target in _iter_targets(raw_target):
                    if isinstance(target, ast.Attribute) and target.attr in _MIRRORED_ATTRS:
                        violations.append(
                            f"{rel}:{node.lineno}: direct assignment to '.{target.attr}' "
                            "(use update_shot_spec instead)"
                        )
        elif isinstance(node, ast.AnnAssign):
            if node.value is not None:
                for target in _iter_targets(node.target):
                    if isinstance(target, ast.Attribute) and target.attr in _MIRRORED_ATTRS:
                        violations.append(
                            f"{rel}:{node.lineno}: direct assignment to '.{target.attr}' "
                            "(use update_shot_spec instead)"
                        )
        elif isinstance(node, ast.AugAssign):
            if isinstance(node.target, ast.Attribute) and node.target.attr in _MIRRORED_ATTRS:
                violations.append(
                    f"{rel}:{node.lineno}: direct augmented assignment to '.{node.target.attr}' "
                    "(use update_shot_spec instead)"
                )
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "model_copy"
            and not _is_spec_receiver(node.func.value)
        ):
            for kw in node.keywords:
                if kw.arg == "update" and isinstance(kw.value, ast.Dict):
                    keys = {
                        k.value
                        for k in kw.value.keys
                        if isinstance(k, ast.Constant) and isinstance(k.value, str)
                    }
                    touched = keys & _MIRRORED_ATTRS
                    if touched and "spec" not in keys:
                        violations.append(
                            f"{rel}:{node.lineno}: model_copy(update=...) touches "
                            f"{sorted(touched)} without 'spec'"
                        )
    return violations


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent)
    args = parser.parse_args(argv)

    root = args.root.resolve()
    src_root = root / "backend" / "src"
    if not src_root.is_dir():
        print(f"ERROR: source directory not found: {src_root}", file=sys.stderr)
        return 2

    py_files = sorted(src_root.rglob("*.py"))
    violations: list[str] = []
    for py_file in py_files:
        rel = py_file.relative_to(root).as_posix()
        violations.extend(_check_file(py_file, rel))

    if violations:
        for v in violations:
            print(f"FAIL: {v}", file=sys.stderr)
        print(
            f"\nFound {len(violations)} illegal prompt-writer mutation(s).",
            file=sys.stderr,
        )
        return 1

    print(
        f"OK: checked {len(py_files)} Python source file(s); zero illegal prompt-writer mutations."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
