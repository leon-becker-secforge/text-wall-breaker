"""Prints names the MCP tools use, or checks the JSON examples in the tools' docs.

The facts files of the docs run this. `names`, `arguments` and `result` print one name per
line in backticks, so a doc counts as naming one only where it shows it as code. The keys
inside a result's entries are not declared anywhere, so they are not printed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

from text_wall_breaker import results
from text_wall_breaker.server import server

_RESULTS = {
    "ask": results.AskResult,
    "show": results.ShowResult,
    "show_status": results.ShowStatusResult,
    "review": results.ReviewResult,
    "live": results.LiveResult,
}
_JSON_BLOCK = re.compile(r"^```json\n(.*?)^```", re.MULTILINE | re.DOTALL)
# The docs shorten an example with `...`, alone in a list or as the last entry.
_LEFT_OUT = re.compile(r",?\s*\.\.\.(?=\s*[}\]])")


def _property_names(schema: object) -> Iterator[str]:
    """Yield every property name in a JSON Schema, those of nested models included."""
    if isinstance(schema, dict):
        properties = schema.get("properties")
        if isinstance(properties, dict):
            yield from properties
        for value in schema.values():
            yield from _property_names(value)
    elif isinstance(schema, list):
        for value in schema:
            yield from _property_names(value)


def _arguments(tool: str) -> set[str]:
    tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
    return set(_property_names(tools[tool].input_schema))


def _keys(value: object) -> Iterator[str]:
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


def _objects(block: str) -> Iterator[dict[str, object]]:
    text = _LEFT_OUT.sub("", block).strip()
    while text:
        value, end = json.JSONDecoder().raw_decode(text)
        yield value
        text = text[end:].strip()


def _check_examples(tool: str, doc: Path) -> list[str]:
    """Return what is wrong: an example is a call of `tool` or one of its results."""
    arguments, result = _arguments(tool), set(_RESULTS[tool].__annotations__)
    problems = []
    for match in _JSON_BLOCK.finditer(doc.read_text(encoding="utf-8")):
        for example in _objects(match.group(1)):
            as_call = sorted(set(_keys(example)) - arguments)
            as_result = sorted(set(example) - result)
            if as_call and as_result:
                problems.append(f"no call has {as_call}, no result has {as_result}")
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parts = parser.add_subparsers(dest="part", required=True)
    parts.add_parser("names")
    for part in ("arguments", "result", "examples"):
        command = parts.add_parser(part)
        command.add_argument("tool", choices=sorted(_RESULTS))
        if part == "examples":
            command.add_argument("doc", type=Path)
    args = parser.parse_args()
    if args.part == "examples":
        problems = _check_examples(args.tool, args.doc)
        print("\n".join(problems) or f"every example in {args.doc} uses known names")
        sys.exit(1 if problems else 0)
    if args.part == "names":
        names = {tool.name for tool in asyncio.run(server.list_tools())}
    elif args.part == "arguments":
        names = _arguments(args.tool)
    else:
        names = set(_RESULTS[args.tool].__annotations__)
    print("\n".join(f"`{name}`" for name in sorted(names)))


if __name__ == "__main__":
    main()
