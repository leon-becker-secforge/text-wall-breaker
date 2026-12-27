#!/usr/bin/env python3
"""Verify the ``<doc>.md.facts`` files of a repository against their docs and sources.

A facts file pairs verbatim quotes of a Markdown doc with checks against the repo. The check
fails when a quote left the doc, when a source stopped satisfying its quote, when a code span
of the doc has no fact, or when a declared surface has an item the doc never mentions. A doc
without a facts file is not checked, unless --require-facts is given. Stdlib only, Python 3.11
or newer; copy this file to ``scripts/check-facts.py`` of a repo and call it from ``./check``.

Exit codes: 0 all good, 1 at least one fact failed, 2 a facts file is invalid or unreadable.
"""

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

SKIPPED_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "dist", "build", "__pycache__"})
DEFAULT_RUN_TIMEOUT = 30.0
# History and glossary docs the strict switch does not require a facts file for (plus docs/adr/).
NOT_IN_SCOPE_NAMES = frozenset({"CHANGELOG.md", "GLOSSARY.md", "CONTEXT.md"})
EXCLUDE_FILE = ".facts-exclude"

# kind -> (required keys, optional keys). contains and run also need exactly one of
# expect/pattern, which _read_fact checks.
KIND_FIELDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "exists": (frozenset({"source"}), frozenset()),
    "contains": (frozenset({"source"}), frozenset({"expect", "pattern"})),
    "value": (frozenset({"source", "key", "expect"}), frozenset()),
    "run": (frozenset({"command"}), frozenset({"expect", "pattern", "exit"})),
    "link": (frozenset({"source", "fragment"}), frozenset()),
}
EXPECT_OR_PATTERN = frozenset({"contains", "run"})


class FactsFileError(Exception):
    """A facts file that cannot be read or does not follow the schema (exit code 2)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    level: Literal["FAIL", "WARN"]
    message: str


def _fail(message: str) -> Finding:
    return Finding(level="FAIL", message=message)


def _warn(message: str) -> Finding:
    return Finding(level="WARN", message=message)


@dataclass(frozen=True, slots=True, kw_only=True)
class Fact:
    doc: str
    kind: str
    line: int | None
    source: str | None
    expect: str | None
    pattern: str | None
    key: str | None
    command: str | None
    exit_code: int
    fragment: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Exempt:
    doc: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Surface:
    name: str
    source: str | None
    command: str | None
    extract: str
    ignore: Mapping[str, str]


@dataclass(frozen=True, slots=True, kw_only=True)
class FactsFile:
    facts: tuple[Fact, ...]
    exempts: tuple[Exempt, ...]
    surfaces: tuple[Surface, ...]


def _table(value: object, where: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise FactsFileError(f"{where} must be a table")
    return {str(k): v for k, v in value.items()}


def _tables(raw: Mapping[str, object], key: str) -> list[dict[str, object]]:
    value = raw.get(key, [])
    if not isinstance(value, list):
        raise FactsFileError(f"[[{key}]] must be an array of tables")
    return [_table(item, f"[[{key}]] entry {i + 1}") for i, item in enumerate(value)]


def _str(table: Mapping[str, object], key: str, where: str) -> str | None:
    value = table.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise FactsFileError(f"{where}: {key} must be a string")
    return value


def _need(table: Mapping[str, object], key: str, where: str) -> str:
    value = _str(table, key, where)
    if value is None or not value.strip():
        raise FactsFileError(f"{where}: {key} is required and must not be empty")
    return value


def _no_unknown(table: Mapping[str, object], allowed: frozenset[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise FactsFileError(f"{where}: unknown key {', '.join(unknown)}")


def _compile(pattern: str, where: str) -> re.Pattern[str]:
    try:
        return re.compile(pattern, re.MULTILINE)
    except re.error as exc:
        raise FactsFileError(f"{where}: invalid regex {pattern!r}: {exc}") from exc


def _read_fact(table: dict[str, object], index: int) -> Fact:
    where = f"[[fact]] {index}"
    kind = _need(table, "kind", where)
    if kind not in KIND_FIELDS:
        raise FactsFileError(f"{where}: unknown kind {kind!r}, use {', '.join(KIND_FIELDS)}")
    required, optional = KIND_FIELDS[kind]
    _no_unknown(table, required | optional | {"doc", "kind", "line"}, f"{where} ({kind})")
    for key in sorted(required):
        _need(table, key, f"{where} ({kind})")
    if kind in EXPECT_OR_PATTERN:
        given = [k for k in ("expect", "pattern") if table.get(k) is not None]
        if len(given) != 1:
            raise FactsFileError(f"{where} ({kind}): give exactly one of expect or pattern")
    pattern = _str(table, "pattern", where)
    if pattern is not None:
        _compile(pattern, where)
    line, exit_code = table.get("line"), table.get("exit", 0)
    if line is not None and (not isinstance(line, int) or isinstance(line, bool)):
        raise FactsFileError(f"{where}: line must be an integer")
    if not isinstance(exit_code, int) or isinstance(exit_code, bool):
        raise FactsFileError(f"{where}: exit must be an integer")
    return Fact(
        doc=_need(table, "doc", where),
        kind=kind,
        line=line,
        source=_str(table, "source", where),
        expect=_str(table, "expect", where),
        pattern=pattern,
        key=_str(table, "key", where),
        command=_str(table, "command", where),
        exit_code=exit_code,
        fragment=_str(table, "fragment", where),
    )


def _read_exempt(table: dict[str, object], index: int) -> Exempt:
    where = f"[[exempt]] {index}"
    _no_unknown(table, frozenset({"doc", "reason"}), where)
    return Exempt(doc=_need(table, "doc", where), reason=_need(table, "reason", where))


def _read_surface(table: dict[str, object], index: int) -> Surface:
    where = f"[[surface]] {index}"
    _no_unknown(table, frozenset({"name", "source", "command", "extract", "ignore"}), where)
    source, command = _str(table, "source", where), _str(table, "command", where)
    if (source is None) == (command is None):
        raise FactsFileError(f"{where}: give exactly one of source or command")
    extract = _need(table, "extract", where)
    if _compile(extract, where).groups > 1:
        raise FactsFileError(f"{where}: extract may have at most one group")
    ignore_raw = table.get("ignore", [])
    if not isinstance(ignore_raw, list):
        raise FactsFileError(f"{where}: ignore must be an array of tables")
    ignore: dict[str, str] = {}
    for i, entry in enumerate(ignore_raw):
        sub = _table(entry, f"{where} ignore entry {i + 1}")
        _no_unknown(sub, frozenset({"item", "reason"}), f"{where} ignore entry {i + 1}")
        ignore[_need(sub, "item", where)] = _need(sub, "reason", where)
    return Surface(
        name=_need(table, "name", where),
        source=source,
        command=command,
        extract=extract,
        ignore=ignore,
    )


def read_facts_file(path: Path) -> FactsFile:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise FactsFileError(f"cannot read: {exc}") from exc
    _no_unknown(raw, frozenset({"fact", "exempt", "surface"}), "top level")
    return FactsFile(
        facts=tuple(_read_fact(t, i + 1) for i, t in enumerate(_tables(raw, "fact"))),
        exempts=tuple(_read_exempt(t, i + 1) for i, t in enumerate(_tables(raw, "exempt"))),
        surfaces=tuple(_read_surface(t, i + 1) for i, t in enumerate(_tables(raw, "surface"))),
    )


def quote_regex(quote: str) -> re.Pattern[str]:
    """Match the quote with every whitespace run (line breaks included) standing for one."""
    words = quote.split()
    if not words:
        raise FactsFileError("a doc quote must contain text")
    return re.compile(r"\s+".join(re.escape(w) for w in words))


def line_at(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    chunk = text[start:end]
    return start + len(chunk) - len(chunk.lstrip()), start + len(chunk.rstrip())


_FENCE = re.compile(r"[ \t]{0,3}(`{3,}|~{3,})")
_INLINE_CODE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.DOTALL)
_BLANK_LINE = re.compile(r"\n[ \t]*\r?\n")


def code_spans(text: str) -> list[tuple[int, int]]:
    """Offsets of the content of every fenced block and inline code span of a Markdown text."""
    spans: list[tuple[int, int]] = []
    masked = list(text)
    pos, fence, block_start, content_start = 0, None, 0, 0

    def close(content_end: int, block_end: int) -> None:
        start, end = _trim(text, content_start, content_end)
        if end > start:
            spans.append((start, end))
        for i in range(block_start, block_end):
            if masked[i] != "\n":
                masked[i] = " "

    for line in text.splitlines(keepends=True):
        match = _FENCE.match(line)
        if fence is None:
            if match:
                fence, block_start, content_start = match.group(1), pos, pos + len(line)
        elif (
            match
            and match.group(1)[0] == fence[0]
            and len(match.group(1)) >= len(fence)
            and line.strip() == match.group(1)
        ):
            close(pos, pos + len(line))
            fence = None
        pos += len(line)
    if fence is not None:
        close(len(text), len(text))
    visible = "".join(masked)
    for match in _INLINE_CODE.finditer(visible):
        if _BLANK_LINE.search(match.group(0)):
            continue
        start, end = _trim(text, match.start(2), match.end(2))
        if end > start:
            spans.append((start, end))
    return sorted(spans)


def merge(intervals: Sequence[tuple[int, int]], text: str) -> list[tuple[int, int]]:
    """Join intervals that overlap or touch, or that only whitespace of the text separates."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(intervals):
        if merged and (start <= merged[-1][1] or not text[merged[-1][1] : start].strip()):
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def heading_slugs(markdown: str) -> set[str]:
    """Heading anchors as GitHub makes them: lowercase, punctuation dropped, -N for repeats."""
    slugs: set[str] = set()
    seen: dict[str, int] = {}
    fenced = False
    for line in markdown.splitlines():
        if _FENCE.match(line):
            fenced = not fenced
            continue
        match = None if fenced else re.match(r"#{1,6}[ \t]+(.+?)[ \t]*#*[ \t]*$", line)
        if match:
            base = re.sub(r"[^\w\- ]", "", match.group(1).strip().lower()).replace(" ", "-")
            count = seen.get(base, 0)
            seen[base] = count + 1
            slugs.add(base if count == 0 else f"{base}-{count}")
    return slugs


def resolve_in_root(root: Path, relative: str) -> Path | None:
    """Resolve a repo-relative path, or return None when it points outside root."""
    path = (root / relative).resolve()
    return path if path.is_relative_to(root) else None


def run_command(command: str, root: Path, timeout: float) -> tuple[int, str] | str:
    """Exit code and combined output, or a failure text. Never a shell."""
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return f"cannot parse command {command!r}: {exc}"
    if not argv:
        return "empty command"
    try:
        done = subprocess.run(  # noqa: S603 - argv comes from the repo's own facts file, no shell
            argv,
            cwd=root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError:
        return f"command not found: {argv[0]}"
    except subprocess.TimeoutExpired:
        return f"command timed out after {timeout:g} s: {command}"
    except OSError as exc:
        return f"cannot run {command!r}: {exc}"
    return done.returncode, done.stdout


def matches(text: str, expect: str | None, pattern: str | None) -> bool:
    if expect is not None:
        return expect in text
    return pattern is not None and re.search(pattern, text, re.MULTILINE) is not None


def _read_source(root: Path, relative: str) -> str | Finding:
    path = resolve_in_root(root, relative)
    if path is None:
        return _fail(f"source {relative!r} is outside the repo")
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return _fail(f"cannot read source {relative!r}: {exc.strerror}")


def _read_sources(root: Path, source: str) -> list[str] | Finding:
    """Return the text of a source file, or of every file a glob source matches."""
    if not any(char in source for char in "*?["):
        text = _read_source(root, source)
        return text if isinstance(text, Finding) else [text]
    names = sorted(m for m in root.glob(source) if m.is_file())
    texts = [_read_source(root, m.relative_to(root).as_posix()) for m in names]
    found = [t for t in texts if isinstance(t, str)]
    return found or _fail(f"the glob {source!r} matches no readable file in the repo")


def _dig(data: object, key: str) -> object | None:
    for part in key.split("."):
        if not isinstance(data, dict) or part not in data:
            return None
        data = data[part]
    return data


def verify(fact: Fact, root: Path, timeout: float) -> str | None:
    """Why the fact does not hold, or None when it does."""
    if fact.kind == "run" and fact.command is not None:
        outcome = run_command(fact.command, root, timeout)
        if isinstance(outcome, str):
            return outcome
        code, output = outcome
        if code != fact.exit_code:
            return f"{fact.command!r} exited {code}, expected {fact.exit_code}"
        if not matches(output, fact.expect, fact.pattern):
            return f"output of {fact.command!r} does not match {fact.expect or fact.pattern!r}"
        return None
    if fact.source is None:
        return "no source given"
    if fact.kind == "exists":
        target = root / fact.source
        if not target.parent.resolve().is_relative_to(root):
            return f"source {fact.source!r} is outside the repo"
        return None if os.path.lexists(target) else f"{fact.source} does not exist"
    if fact.kind == "contains":
        texts = _read_sources(root, fact.source)
        if isinstance(texts, Finding):
            return texts.message
        if any(matches(text, fact.expect, fact.pattern) for text in texts):
            return None
        return f"{fact.source} does not contain {fact.expect or fact.pattern!r}"
    text = _read_source(root, fact.source)
    if isinstance(text, Finding):
        return text.message
    if fact.kind == "value":
        return _verify_value(fact, text)
    if fact.fragment in heading_slugs(text):
        return None
    return f"{fact.source} has no heading with the anchor #{fact.fragment}"


def _verify_value(fact: Fact, text: str) -> str | None:
    source, key = fact.source or "", fact.key or ""
    try:
        if source.endswith(".toml"):
            data: object = tomllib.loads(text)
        elif source.endswith(".json"):
            data = json.loads(text)
        else:
            return f"{source}: the value kind reads .toml and .json files only"
    except (tomllib.TOMLDecodeError, json.JSONDecodeError) as exc:
        return f"{source} is not valid: {exc}"
    value = _dig(data, key)
    if not isinstance(value, str | int | float):
        return f"{source} has no scalar value at {key}"
    found = ("true" if value else "false") if isinstance(value, bool) else str(value)
    return (
        None if found == fact.expect else f"{source}: {key} is {found!r}, expected {fact.expect!r}"
    )


def _short(quote: str) -> str:
    flat = " ".join(quote.split())
    return flat if len(flat) <= 60 else flat[:57] + "..."


def _mentions(text: str, item: str) -> bool:
    """Tell whether the item occurs as a whole token, with no word character next to it."""
    return re.search(rf"(?<!\w){re.escape(item)}(?!\w)", text) is not None


def _check_surface(surface: Surface, doc_text: str, root: Path, timeout: float) -> list[Finding]:
    if surface.command is not None:
        outcome = run_command(surface.command, root, timeout)
        if isinstance(outcome, str):
            return [_fail(f"surface {surface.name}: {outcome}")]
        produced = outcome[1]
    else:
        loaded = _read_source(root, surface.source or "")
        if isinstance(loaded, Finding):
            return [_fail(f"surface {surface.name}: {loaded.message}")]
        produced = loaded
    items: list[str] = []
    for found in re.finditer(surface.extract, produced, re.MULTILINE):
        item = found.group(1) if found.re.groups else found.group(0)
        if item not in items:
            items.append(item)
    if not items:
        return [_fail(f"surface {surface.name}: extract found no items, the pattern is stale")]
    findings = [
        _fail(f"surface {surface.name}: {item!r} is not in the doc")
        for item in items
        if not _mentions(doc_text, item) and item not in surface.ignore
    ]
    findings += [
        _warn(f"surface {surface.name}: ignored {gone!r} is no longer produced")
        for gone in surface.ignore
        if gone not in items
    ]
    return findings


def check_facts_file(facts_path: Path, root: Path, timeout: float) -> tuple[list[Finding], int]:
    """Check one facts file. Returns the findings and the number of facts verified."""
    facts = read_facts_file(facts_path)
    doc_path = facts_path.with_suffix("")
    doc_name = doc_path.relative_to(root).as_posix()
    if not doc_path.is_file():
        return [_fail(f"{doc_name}: facts file has no doc (orphan)")], 0
    doc_text = doc_path.read_text(encoding="utf-8", errors="replace")
    findings: list[Finding] = []
    covered: list[tuple[int, int]] = []

    def locate(quote: str, label: str) -> list[tuple[int, int]]:
        spans = [m.span() for m in quote_regex(quote).finditer(doc_text)]
        if not spans:
            findings.append(_fail(f"{doc_name}: {label} quote not in doc: {_short(quote)!r}"))
        return spans

    for fact in facts.facts:
        spans = locate(fact.doc, f"fact ({fact.kind})")
        covered += spans
        if not spans:
            continue
        if fact.line is not None and line_at(doc_text, spans[0][0]) != fact.line:
            moved_to = line_at(doc_text, spans[0][0])
            findings.append(
                _warn(f"{doc_name}: {_short(fact.doc)!r} moved from line {fact.line} to {moved_to}")
            )
        why = verify(fact, root, timeout)
        if why is not None:
            findings.append(_fail(f"{doc_name}: fact {_short(fact.doc)!r}: {why}"))
    for exempt in facts.exempts:
        covered += locate(exempt.doc, "exempt")
    merged = merge(covered, doc_text)
    for start, end in code_spans(doc_text):
        if not any(s <= start and end <= e for s, e in merged):
            where, span = f"{doc_name}:{line_at(doc_text, start)}", _short(doc_text[start:end])
            findings.append(_fail(f"{where}: code span has no fact or exempt entry: {span!r}"))
    for surface in facts.surfaces:
        findings += [
            Finding(level=f.level, message=f"{doc_name}: {f.message}")
            for f in _check_surface(surface, doc_text, root, timeout)
        ]
    return findings, len(facts.facts)


def _git_files(root: Path) -> list[str] | None:
    """Tracked and not-ignored files by git's own list, or None when root is no git repo."""
    argv = ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    try:
        git = subprocess.run(argv, capture_output=True, check=False)  # noqa: S603 - no shell
    except OSError:
        return None
    if git.returncode != 0 or not (root / ".git").exists():
        return None
    return sorted(set(git.stdout.decode("utf-8", "replace").split("\0")) - {""})


def _walk(root: Path, skip: frozenset[str] = SKIPPED_DIRS) -> Iterator[Path]:
    """Every repo file in a stable order, skipping directories by name.

    In a git repo only the files git lists, so ignored worktrees, archives and caches are not
    the repo's docs.
    """
    listed = _git_files(root)
    if listed is not None:
        for rel in listed:
            if not skip.intersection(Path(rel).parts) and (root / rel).is_file():
                yield root / rel
        return
    for directory, subdirs, files in os.walk(root):
        subdirs[:] = sorted(d for d in subdirs if d not in skip)
        for name in sorted(files):
            yield Path(directory) / name


def find_facts_files(root: Path) -> Iterator[Path]:
    return (path for path in _walk(root) if path.name.endswith(".facts"))


def read_exclusions(root: Path) -> list[re.Pattern[str]]:
    """Read the regexes of `.facts-exclude`: one per line, written `regex  # reason`."""
    path = root / EXCLUDE_FILE
    if not path.is_file():
        return []
    patterns: list[re.Pattern[str]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        entry = re.match(r"^(\S.*?)\s+#\s*(\S.*)$", line)
        if entry is None:
            raise FactsFileError(
                f"{EXCLUDE_FILE}:{number}: write `regex  # reason`, the reason is mandatory"
            )
        try:
            patterns.append(re.compile(entry.group(1)))
        except re.error as exc:
            raise FactsFileError(f"{EXCLUDE_FILE}:{number}: bad regex: {exc}") from exc
    return patterns


def docs_without_facts(root: Path, excluded: Sequence[re.Pattern[str]] = ()) -> list[Finding]:
    """List in-scope docs that have code spans and no facts file (the strict switch)."""
    findings: list[Finding] = []
    for path in _walk(root, SKIPPED_DIRS | {".scratch"}):
        name, rel = path.name, path.relative_to(root).as_posix()
        if (
            not name.endswith(".md")
            or name.endswith(".local.md")
            or name in NOT_IN_SCOPE_NAMES
            or rel.startswith(("docs/adr/", ".claude/"))
            or any(pattern.search(rel) for pattern in excluded)
            or path.with_name(f"{name}.facts").exists()
        ):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        spans = code_spans(text)
        if spans:
            where = f"{rel}:{line_at(text, spans[0][0])}"
            findings.append(_fail(f"{where}: code spans: {len(spans)}, and no {name}.facts file"))
    return findings


def _report(findings: Sequence[Finding]) -> bool:
    """Print the findings; True when any of them is a failure."""
    for finding in findings:
        sys.stderr.write(f"{finding.level}: {finding.message}\n")
    return any(finding.level == "FAIL" for finding in findings)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify <doc>.md.facts files against their docs.")
    parser.add_argument("--root", default=".", help="repo root (default: current directory)")
    parser.add_argument(
        "--run-timeout", type=float, default=DEFAULT_RUN_TIMEOUT, help="run limit s"
    )
    parser.add_argument("--require-facts", action="store_true", help="docs with code need facts")
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    failed, invalid, verified, files = False, False, 0, 0
    for facts_path in find_facts_files(root):
        files += 1
        name = facts_path.relative_to(root).as_posix()
        try:
            if not facts_path.name.endswith(".md.facts"):
                raise FactsFileError("a facts file is named <doc>.md.facts")
            findings, count = check_facts_file(facts_path, root, args.run_timeout)
        except FactsFileError as exc:
            _report([_fail(f"{name}: invalid facts file: {exc}")])
            invalid = True
            continue
        verified += count
        failed = _report(findings) or failed
    if args.require_facts:
        try:
            failed = _report(docs_without_facts(root, read_exclusions(root))) or failed
        except FactsFileError as exc:
            _report([_fail(f"invalid exclusion file: {exc}")])
            invalid = True
    if invalid:
        return 2
    if failed:
        return 1
    strict = " (strict: every doc with code spans has a facts file)" if args.require_facts else ""
    sys.stdout.write(f"ok: {verified} facts verified in {files} facts files{strict}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
