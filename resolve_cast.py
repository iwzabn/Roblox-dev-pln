#!/usr/bin/env python3
"""Turn the Actions character pickers into one --cast string.

The Render 3D Episode dispatch form has a dropdown per role (main_character,
bestfriend_character, ...). GitHub only carries the picked value through to the
run as an input, so this script does the last step: read the picks, validate them
against the character registry, expand the special values, and print a
`ROLE=character,ROLE=character` string that make_episode.py --cast understands.

Values a picker can hold:

    auto     leave the role alone (assets/characters/cast.json decides)  [default]
    random   a different library character each run, never reusing one
    <id>     a character id, display name or role alias from the registry

Examples:
    python3 resolve_cast.py --roles MAIN=queenie --roles CRUSH=random
    CAST_MAIN=queenie CAST_CRUSH=random python3 resolve_cast.py --github-output
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
from pathlib import Path

import cast_roles as cr

AUTO_TOKENS = frozenset({"", "auto", "default", "none", "cast.json", "cast book"})
RANDOM_TOKENS = frozenset({"random", "shuffle", "surprise", "surprise me", "any"})


def _normalise(token: object) -> str:
    return " ".join(str(token or "").strip().split()).lower()


def resolve_picks(
    picks: dict[str, object],
    library: dict[str, dict] | None = None,
    rng: random.Random | None = None,
) -> tuple[list[tuple[str, str]], list[str], list[str]]:
    """Expand picker values into (assignments, notes, problems).

    assignments keeps role order from cast_roles.ROLE_ORDER so the output string
    is stable between runs.
    """
    library = library if library is not None else cr.load_library()
    index = cr.library_index(library)
    rng = rng or random.Random()
    ids = sorted(library)

    assignments: list[tuple[str, str]] = []
    notes: list[str] = []
    problems: list[str] = []
    taken: set[str] = set()

    for role in cr.ROLE_ORDER:
        raw = picks.get(role)
        token = _normalise(raw)
        if token in AUTO_TOKENS:
            continue
        if token in RANDOM_TOKENS:
            pool = [cid for cid in ids if cid not in taken]
            if not pool:
                problems.append(
                    f"{role}: random needs characters in assets/characters/registry.json"
                )
                continue
            pick = rng.choice(pool)
            taken.add(pick)
            assignments.append((role, pick))
            notes.append(f"{role}: random -> {pick}")
            continue
        found = index.get(str(raw).strip().upper()) or index.get(token.upper())
        if not found:
            if str(raw).strip().upper() in cr.BUILTIN_IDS:
                found = str(raw).strip().upper()
            else:
                problems.append(
                    f"{role}: '{str(raw).strip()}' is not in the character library"
                )
                continue
        if found in taken:
            notes.append(f"{role}: {found} is already cast elsewhere in this run")
        taken.add(found)
        assignments.append((role, found))

    return assignments, notes, problems


def build_cast_string(assignments: list[tuple[str, str]], extra: str = "") -> str:
    """`MAIN=x,CRUSH=y` plus any free-text override, which wins by coming last."""
    parts = [f"{role}={cid}" for role, cid in assignments]
    extra = str(extra or "").strip().strip(",")
    if extra:
        parts.append(extra)
    return ",".join(parts)


def roster_lines(library: dict[str, dict] | None = None) -> list[str]:
    library = library if library is not None else cr.load_library()
    if not library:
        return ["_No characters found in assets/characters/registry.json._"]
    lines = [f"{len(library)} characters in the library:", "", "| id | name | build |", "| --- | --- | --- |"]
    for cid in sorted(library, key=lambda c: str(library[c].get("name") or c).lower()):
        entry = library[cid]
        name = str(entry.get("name") or cid)
        lines.append(f"| `{cid}` | {name} | {cr.character_build(entry) or '-'} |")
    return lines


def summary_markdown(cast_string: str, notes: list[str], problems: list[str]) -> str:
    out = ["## Character selection", ""]
    out.append(f"`--cast {cast_string}`" if cast_string else "_No picks: the cast book decides._")
    if notes:
        out += ["", *[f"- {n}" for n in notes]]
    if problems:
        out += ["", "**Ignored picks**", *[f"- {p}" for p in problems]]
    out += ["", *roster_lines()]
    return "\n".join(out) + "\n"


def save_picks(picks: dict[str, object], assignments: list[tuple[str, str]], path: Path | None = None) -> bool:
    """Remember hand-picked characters in cast.json. auto and random are never saved."""
    chosen = {role: cid for role, cid in assignments
              if _normalise(picks.get(role)) not in AUTO_TOKENS | RANDOM_TOKENS}
    if not chosen:
        return False
    path = path or cr.CAST_PATH
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    roles = data.setdefault("roles", {})
    if all(roles.get(role) == cid for role, cid in chosen.items()):
        return False
    roles.update(chosen)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return True


def _picks_from_env(environ: dict[str, str] | None = None) -> dict[str, str]:
    environ = environ if environ is not None else os.environ
    return {role: environ.get(f"CAST_{role}", "") for role in cr.ROLE_ORDER}


def _picks_from_args(values: list[str]) -> dict[str, str]:
    picks: dict[str, str] = {}
    for item in values:
        if "=" not in str(item):
            print(f"[cast] ignoring --roles {item!r} (expected ROLE=character)", file=sys.stderr)
            continue
        role, value = str(item).split("=", 1)
        key = cr.role_for_token(role) or role.strip().upper()
        picks[key] = value
    return picks


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Resolve the Actions character pickers into --cast")
    p.add_argument("--roles", action="append", default=[], metavar="ROLE=CHARACTER",
                   help="pick for one role, e.g. --roles MAIN=queenie (repeatable)")
    p.add_argument("--text", default="", help="free-text cast overrides, appended last")
    p.add_argument("--seed", type=int, default=None,
                   help="seed for 'random' picks (default: random each run)")
    p.add_argument("--github-output", action="store_true",
                   help="write cast=<string> to $GITHUB_OUTPUT and a roster to $GITHUB_STEP_SUMMARY")
    p.add_argument("--save", action="store_true", help="remember explicit picks in cast.json")
    p.add_argument("--strict", action="store_true", help="exit non-zero if a pick is unknown")
    args = p.parse_args(argv)

    picks = _picks_from_args(args.roles) if args.roles else _picks_from_env()
    text = args.text or os.environ.get("CAST_TEXT", "")

    assignments, notes, problems = resolve_picks(picks, rng=random.Random(args.seed))
    cast_string = build_cast_string(assignments, text)

    for problem in problems:
        print(f"::warning::character selection: {problem}")
    for note in notes:
        print(f"[cast] {note}")
    print(f"[cast] {cast_string or '(no overrides)'}")

    if args.save and save_picks(picks, assignments):
        print("[cast] saved your picks to cast.json")

    if args.github_output:
        out_path = os.environ.get("GITHUB_OUTPUT")
        if out_path:
            with open(out_path, "a", encoding="utf-8") as fh:
                fh.write(f"cast={cast_string}\n")
        summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
        if summary_path:
            with open(summary_path, "a", encoding="utf-8") as fh:
                fh.write(summary_markdown(cast_string, notes, problems))

    if problems and args.strict:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
