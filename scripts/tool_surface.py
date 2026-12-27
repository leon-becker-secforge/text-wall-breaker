"""Prints the argument names or the result keys of one MCP tool, one per line.

The facts files of the tool docs compare the docs with this output, so an argument or a
result key that no doc mentions fails `./check`.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Iterator

from text_wall_breaker import results
from text_wall_breaker.server import server

_RESULTS = {
    "ask": results.AskResult,
    "show": results.ShowResult,
    "show_status": results.ShowStatusResult,
    "review": results.ReviewResult,
    "live": results.LiveResult,
}


def _argument_names(schema: object) -> Iterator[str]:
    """Yield every property name in a JSON Schema, those of nested models included."""
    if isinstance(schema, dict):
        properties = schema.get("properties")
        if isinstance(properties, dict):
            yield from properties
        for value in schema.values():
            yield from _argument_names(value)
    elif isinstance(schema, list):
        for value in schema:
            yield from _argument_names(value)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tool", choices=sorted(_RESULTS))
    parser.add_argument("part", choices=["arguments", "result"])
    args = parser.parse_args()
    if args.part == "result":
        names = set(_RESULTS[args.tool].__annotations__)
    else:
        tools = {tool.name: tool for tool in asyncio.run(server.list_tools())}
        names = set(_argument_names(tools[args.tool].input_schema))
    print("\n".join(sorted(names)))


if __name__ == "__main__":
    main()
