# Any: requests and results are JSON objects; the request models check the input.
"""The `text-wall-breaker` command: one `ask`, `show` or `review` per run, without MCP.

The result goes to stdout as JSON, everything else to stderr or the log. Each run opens a
tab of its own (ADR 0008). `history` opens a page over every recorded `ask`.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from enum import IntEnum
from functools import partial
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter, ValidationError

from . import config, history
from .ask import AskRequest, InvalidAsk, run_ask
from .gitdiff import GitDiffError, repo_root
from .history import HistoryError
from .history_import import read_transcripts, transcripts_dir
from .history_page import run_history
from .live import RepoSource, load_repo
from .log import configure as configure_logging
from .log import log_outcome, logger
from .opener import BrowserUnavailable, find_opener
from .review import InvalidReview, Note, ReviewRequest, run_review
from .show import InvalidShow, ShowRequest, run_show

__all__ = ["ExitCode", "InvalidInput", "main"]


class ExitCode(IntEnum):
    ANSWERED = 0
    # The user ended it without a full answer: cancelled, closed the tab, or stopped it.
    NOT_ANSWERED = 1
    # The value argparse exits with on a bad option.
    FAILED = 2
    NOT_DELIVERED = 3
    # What a shell reports for a command ended by Ctrl-C.
    INTERRUPTED = 130


class InvalidInput(ValueError):
    """The input file or stdin does not hold what the command needs."""


_ASK_KEYS_LEFT_OUT = {
    "resume": "works only in the MCP server",
    "live": "works only in the MCP server",
    "free_text": 'belongs in an entry of "questions"',
}


def _read(source: str) -> bytes:
    if source == "-":
        # None when the caller closed it (`<&-`).
        if sys.stdin is None:
            raise InvalidInput("stdin is closed")
        return sys.stdin.buffer.read()
    try:
        return Path(source).read_bytes()
    except OSError as exc:
        raise InvalidInput(f"cannot read {source}: {exc.strerror}") from exc


def _read_json(source: str) -> Any:
    try:
        data = json.loads(_read(source))
    except ValueError as exc:
        raise InvalidInput(f"{source} is not valid JSON: {exc}") from exc
    _require_text(data, source)
    return data


def _read_text(source: str) -> str:
    try:
        return _read(source).decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InvalidInput(f"{source} is not UTF-8 text: {exc}") from exc


def _require_text(data: Any, source: str) -> None:
    """Raise `InvalidInput` if a string in `data` holds half a character, as JSON can."""
    try:
        json.dumps(data, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise InvalidInput(f"{source} holds text that is not valid Unicode: {exc.reason}") from exc


def _checked[T](validate: Callable[[], T], source: str) -> T:
    """Return `validate()`, with a pydantic error reworded to name each bad key."""
    try:
        return validate()
    except ValidationError as exc:
        problems = [
            f"{'.'.join(str(part) for part in error['loc']) or 'input'}: {error['msg']}"
            for error in exc.errors()
        ]
        raise InvalidInput(f"{source}: " + "; ".join(problems)) from exc


def _ask_schema() -> dict[str, Any]:
    schema = AskRequest.model_json_schema()
    for key in _ASK_KEYS_LEFT_OUT:
        del schema["properties"][key]
    for each in (schema, *schema["$defs"].values()):
        each["additionalProperties"] = False
    schema["title"] = "ask"
    schema["description"] = "Set either question (with options) or questions."
    return schema


def _ask(args: argparse.Namespace) -> dict[str, Any]:
    if args.question is not None:
        if args.file is not None:
            raise InvalidInput("give either a JSON file or --question, not both")
        options = [{"id": label, "label": label} for label in args.option]
        data: Any = {
            "question": args.question,
            "options": options,
            "multi_select": args.multi_select,
        }
    elif args.file is None:
        raise InvalidInput("give a JSON file (- for stdin) or --question")
    elif args.option or args.multi_select:
        raise InvalidInput("--option and --multi-select need --question")
    else:
        data = _read_json(args.file)
    source = args.file or "--question"
    for key, reason in _ASK_KEYS_LEFT_OUT.items():
        if isinstance(data, dict) and key in data:
            raise InvalidInput(f"{source}: {key} {reason}")
    request = _checked(partial(AskRequest.model_validate, data, extra="forbid"), source)
    if args.agent is not None:
        request.agent = args.agent
    result = run_ask(request, own_tab=True)
    # The draft it names ends with this process.
    result.pop("resume", None)
    return result


def _show(args: argparse.Namespace) -> dict[str, Any]:
    request = ShowRequest(
        content=_read_text(args.file),
        title=args.title,
        # Without --wait nobody is left to receive the click.
        acknowledge_button=args.wait,
        wait_for_acknowledge=args.wait,
        agent=args.agent,
    )
    return run_show(request, own_tab=True)


def _review(args: argparse.Namespace) -> dict[str, Any]:
    notes: list[Note] = []
    if args.notes is not None:
        adapter = TypeAdapter(list[Note])
        data = _read_json(args.notes)
        notes = _checked(partial(adapter.validate_python, data, extra="forbid"), args.notes)
    top = repo_root(args.repo)
    pages, files = load_repo(
        RepoSource(
            repo=args.repo,
            git_range=args.range,
            paths=args.paths or None,
            context_lines=args.context,
        ),
        top=top,
    )
    request = ReviewRequest(
        pages=pages,
        notes=notes,
        header=args.header,
        title=args.title,
        files=files,
        root=str(top),
        agent=args.agent,
    )
    return run_review(request, own_tab=True)


def _history(args: argparse.Namespace) -> dict[str, Any]:
    if args.source is not None and args.action != "import":
        raise InvalidInput("--from needs history import")
    if args.yes and args.action != "clear":
        raise InvalidInput("--yes needs history clear")
    if args.action == "import":
        found = read_transcripts(args.source or transcripts_dir())
        added = history.add_imported(found.entries)
        return {
            "imported": added,
            "already_known": len(found.entries) - added,
            "skipped": found.skipped,
        }
    if args.action == "clear":
        if not args.yes:
            count = len(history.entries())
            raise InvalidInput(f"this deletes all {count} recorded asks; add --yes to do it")
        return {"deleted": history.clear()}
    return run_history()


def _parser() -> argparse.ArgumentParser:
    shared = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    config.add_options(shared.add_argument_group("shared options"))
    calling = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    calling.add_argument("--agent", metavar="NAME", help="who is asking, shown above the page")

    parser = argparse.ArgumentParser(
        prog="text-wall-breaker",
        description="Ask a question, show a report or have a diff reviewed in a browser page, "
        "or look through earlier questions. Prints the result as JSON.",
        epilog="Exit status: 0 answered, 1 cancelled, closed or stopped by the user, "
        "2 bad input or another failure, 3 the page never loaded, "
        "130 ended with Ctrl-C (history: 0).",
        allow_abbrev=False,
    )
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(
        name: str,
        run: Callable[..., dict[str, Any]],
        text: str,
        parents: Sequence[argparse.ArgumentParser] = (calling, shared),
    ) -> Any:
        added = commands.add_parser(
            name, parents=parents, help=text, description=text, allow_abbrev=False
        )
        added.set_defaults(run=run)
        return added

    ask = command("ask", _ask, "Ask a question and wait for the answer.")
    ask.add_argument(
        "file", nargs="?", metavar="FILE", help="the question as JSON, or - to read it from stdin"
    )
    ask.add_argument("--question", metavar="TEXT", help="ask this Markdown text, without JSON")
    ask.add_argument(
        "--option",
        metavar="LABEL",
        action="append",
        default=[],
        help="with --question: an option to pick, returned by its label (repeatable)",
    )
    ask.add_argument(
        "--multi-select", action="store_true", help="with --question: allow several options"
    )
    ask.add_argument(
        "--schema", action="store_true", help="print the JSON Schema of FILE, and ask nothing"
    )

    show = command("show", _show, "Show a Markdown report.")
    show.add_argument("file", metavar="FILE", help="the Markdown file, or - for stdin")
    show.add_argument("--wait", action="store_true", help="wait until Acknowledge is clicked")

    review = command("review", _review, "Have a git diff reviewed and wait for the comments.")
    review.add_argument("paths", nargs="*", metavar="PATH", help="limit the diff to these paths")
    review.add_argument("--repo", default=".", metavar="DIR", help="git repository (default: .)")
    review.add_argument(
        "--range",
        metavar="RANGE",
        help="what to diff, as `git diff` takes it, e.g. main..HEAD (default: HEAD)",
    )
    review.add_argument(
        "--context",
        type=_line_count,
        default=3,
        metavar="N",
        help="unchanged lines around a change",
    )
    review.add_argument(
        "--notes", metavar="FILE", help="JSON list of notes to show on lines, or - for stdin"
    )
    review.add_argument("--header", metavar="TEXT", help="Markdown for the top of the page")

    past = command(
        "history", _history, "Look through every recorded question and answer.", [shared]
    )
    past.add_argument(
        "action",
        nargs="?",
        choices=("open", "import", "clear"),
        default="open",
        help="open the page (default), import past asks from Claude Code's transcripts, or "
        "delete everything",
    )
    past.add_argument(
        "--from",
        dest="source",
        type=Path,
        metavar="DIR",
        help="with import: the transcripts folder (default: ~/.claude/projects)",
    )
    past.add_argument("--yes", action="store_true", help="with clear: really delete")

    for each in (show, review):
        each.add_argument(
            "--title", default="text-wall-breaker", metavar="TEXT", help="the browser tab's title"
        )
    return parser


def _line_count(value: str) -> int:
    count = int(value)
    if count < 0:
        raise argparse.ArgumentTypeError("must not be negative")
    return count


def _exit_code(result: dict[str, Any]) -> ExitCode:
    if result.get("not_delivered"):
        return ExitCode.NOT_DELIVERED
    # With several questions the mark is on the one the user stopped at.
    entries = [result, *result.get("answers", [])]
    if any(
        entry.get(key) for entry in entries for key in ("cancelled", "abandoned", "interrupted")
    ):
        return ExitCode.NOT_ANSWERED
    return ExitCode.ANSWERED


def _print_json(value: dict[str, Any], status: ExitCode) -> ExitCode:
    """Print `value` and return `status`, or FAILED if stdout does not take it."""
    # Bytes, because a Windows console's own encoding cannot hold every answer.
    text = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    try:
        sys.stdout.buffer.write(text.encode("utf-8", "replace"))
        sys.stdout.buffer.flush()
    except OSError as exc:
        # Python flushes stdout again at exit, and that failure would replace the status.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return _fail(f"cannot write the result: {exc.strerror}")
    return status


def _fail(message: object) -> ExitCode:
    sys.stderr.write(f"text-wall-breaker: {message}\n")
    return ExitCode.FAILED


def main(argv: Sequence[str] | None = None) -> int:
    """Run one command and return its exit status."""
    args = _parser().parse_args(argv)
    if getattr(args, "schema", False):
        return _print_json(_ask_schema(), ExitCode.ANSWERED)
    config.current = config.from_namespace(args)
    # Importing and deleting need no browser, so they also work over SSH.
    if getattr(args, "action", "open") == "open":
        opener = find_opener()
        if isinstance(opener, str):
            return _fail(opener)
    configure_logging(config.current.log_level)
    try:
        result = args.run(args)
    except KeyboardInterrupt:
        return ExitCode.INTERRUPTED
    except (
        InvalidInput,
        InvalidAsk,
        InvalidShow,
        InvalidReview,
        GitDiffError,
        BrowserUnavailable,
        HistoryError,
    ) as exc:
        return _fail(exc)
    except Exception as exc:  # noqa: BLE001 - top boundary: logged and answered below
        # An uncaught error would exit with 1, which here means the user declined.
        logger.exception("command %s failed unexpectedly", args.command)
        return _fail(f"{type(exc).__name__}: {exc}")
    log_outcome(args.command, result)
    return _print_json(result, _exit_code(result))
