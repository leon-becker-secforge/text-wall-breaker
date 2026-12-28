r"""A small Markdown subset, rendered to HTML.

Deliberately not a CommonMark implementation. The prompt text an agent writes is short
and hand-authored, so the supported set is the one an agent actually reaches for:
headings, paragraphs, fenced code (syntax-colored when the fence names a language
Pygments knows) and inline code, unordered and ordered lists (nestable by
indentation), blockquotes, links, images, bold, italic, and strikethrough. Anything
outside that set renders as literal text rather than silently disappearing.

Two extensions beyond that, both closed-set so an unrecognized value still falls through
to literal text rather than rendering something unintended: `!badge[text](value)` for a
`base.css` severity badge (`value` is one of `success`/`warning`/`danger`/`info`), and a
` ```verdict ` fence for the one-sentence headline block `base.css` styles via
`[data-role="verdict"]`, its body is run through inline rendering like a paragraph,
not escaped as code, since it's prose.

A ` ```mermaid ` fence is the one exception to "no network fetch but the one POST" (see
page.py's module docstring): it's escaped and wrapped the same way any other fence is
here, but page.py loads a mermaid renderer from a CDN, not vendored, to draw it. See
`page.py`'s `_needs_mermaid`/`_MERMAID_SRC` for why and the tradeoff that came with it.
With the server started with `--no-mermaid` the fence is an ordinary code block.

Raw HTML in the source is never passed through, every run of source text is escaped
before any tag this module emits is added, so a `<script>` in a question becomes visible
text. That is the whole reason rendering happens here rather than in the page's JS: the
page never sees a string it has to trust.

Line breaks inside a paragraph are preserved as `<br>`, which is GitHub's behaviour
rather than CommonMark's (where they collapse to a space). A prompt is written in a JSON
string with explicit newlines in it; honouring them is what the author meant.

A literal two-character `\n` (backslash then `n`, not a real newline byte) is treated the
same way, outside fenced blocks, see `_expand_literal_newlines`. An agent authoring a
tool-call argument has no interpreter turning `\n` into a control character first, so it
sometimes writes the escape where it means a line break; without this, that text would
print as a visible `\n` instead. The one gap this doesn't cover: a literal `\n` shown
deliberately inside an inline code span (as this docstring just did) is still expanded,
since the expansion runs before inline parsing knows where the code spans are.
"""

from __future__ import annotations

import html
import re
import threading
from collections.abc import Callable, Generator
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from text_wall_breaker.highlight import highlight_code

__all__ = [
    "forget_rendered_assets",
    "image_src",
    "is_rendered_asset",
    "plain_label",
    "render_inline",
    "render_markdown",
    "sharing_images",
]

# Schemes a link or image may use. `file:` is here because the page is opened from disk
# and images are referenced as file:// absolute paths (that is the only image mechanism
# this server has; a bare absolute path is rewritten to one first, see `_image_url`).
# Everything else, `javascript:` above all, falls through to being rendered as plain
# text, so an unexpected scheme is visible instead of active.
_SAFE_SCHEMES = ("http://", "https://", "file://", "mailto:", "data:image/")

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_FENCE = re.compile(r"^```\s*([A-Za-z0-9_+-]*)\s*$")
# Only a bare fence closes one: a ```python line inside a block is an example's opening.
_FENCE_CLOSE = re.compile(r"^```\s*$")
_BULLET = re.compile(r"^([ \t]*)[-*]\s+(.*)$")
_ORDERED = re.compile(r"^([ \t]*)\d+[.)]\s+(.*)$")
_QUOTE = re.compile(r"^>\s?(.*)$")

# A thematic break on its own line: three or more of the same marker, nothing else. The
# three markers are the ones an agent actually reaches for; CommonMark's spaced variant
# (`- - -`) is not, so it is left out rather than guessed at.
_THEMATIC_BREAK = re.compile(r"^(?:-{3,}|\*{3,}|_{3,})$")

# The two-character escape a literal `\n` is authored as, distinct from the real newline
# byte `split("\n")` below already breaks lines on.
_LITERAL_NEWLINE = re.compile(r"\\n")

# A GFM pipe-table separator cell: optional colons around one or more dashes, e.g. `---`,
# `:---`, `---:` or `:---:`. The row this belongs to is what tells a table apart from a
# paragraph that merely contains a `|`, no header row on its own is enough.
_TABLE_SEPARATOR_CELL = re.compile(r"^:?-+:?$")

# The closed severity set a badge's value may take, matches base.css's own rule that
# colour follows severity only; anything else falls through to literal text below.
_BADGE_VALUES = ("success", "warning", "danger", "info")

# A link/image URL: runs of non-space-non-paren characters, or a single parenthesised
# group of such characters, one level of nesting, enough for a URL like a Wikipedia
# disambiguation link (`.../a_(b)`) to keep its own parens without closing the markdown
# syntax early.
#
# Possessive (`++`, `*+`): the nested `(?:[^\s()]+|...)+` backtracked exponentially when
# the closing `)` never came, so a link like `[t](https://...` with 30 characters after
# the paren hung the server. A possessive run never gives characters back, and the groups
# cannot overlap, so the match is the same and a miss fails in linear time.
_URL_BODY = r"(?:[^\s()]++|\([^\s()]*+\))++"

# One alternation over the raw source: whatever does not match is escaped as literal
# text. Order matters, code spans come first so that `**` inside backticks stays
# literal, `!badge[...]` before the plain image pattern so `!` isn't consumed by it
# first, and `**` precedes `*` so bold is not mis-read as two italics.
#
# A code span opens only at the start of a backtick run and takes the whole run
# (`(?<!`)`, possessive `++`): three stray backticks in running prose then fall through
# to literal text instead of pairing two into an empty `<code></code>`, and a long run is
# tried once instead of once per backtick at every shorter length (quadratic).
#
# Bracketed text holds no `[`: a run of `[` with no `]` would otherwise make each one scan
# to the end of the line. Emphasis spans are capped at 1000 characters for the same
# reason, since a marker that cannot close (`_a _a _a`, `*a *a *a`) scans on to the end.
_INLINE = re.compile(
    r"(?<!`)(?P<tick>`++)(?P<code>.+?)(?<!`)(?P=tick)(?!`)"
    r"|!badge\[(?P<badge_text>[^\[\]]*)\]\((?P<badge_value>[A-Za-z]+)\)"
    rf"|!\[(?P<img_alt>[^\[\]]*)\]\((?P<img_url>{_URL_BODY})\)"
    rf"|\[(?P<link_text>[^\[\]]*)\]\((?P<link_url>{_URL_BODY})\)"
    # The lookahead is what makes `**a *b***` close on the last pair rather than the
    # first: a non-greedy close would otherwise strand the trailing marker as text.
    # `*` and `**` need text against both markers, as CommonMark's flanking rule asks:
    # `2 * 3 * 4` is arithmetic, not emphasis. The optional tail is lazy (`??`), or a
    # one-character span would run on to the next marker: `*a* and *b*`.
    r"|\*\*(?P<b_text>\S(?:.{0,1000}?\S)??)\*\*(?![*_])"
    # `_` only delimits at a word boundary, as in CommonMark: identifiers like set_mode
    # in running prose must not turn into emphasis. `*` still works intraword.
    r"|(?<!\w)__(?P<ub_text>.{1,1000}?)__(?![*\w])"
    r"|\*(?P<i_text>[^\s*](?:.{0,1000}?[^\s*])??)\*"
    r"|(?<!\w)_(?P<ui_text>.{1,1000}?)_(?!\w)"
    r"|(?P<s>~~)(?P<s_text>.+?)(?P=s)",
    re.DOTALL,
)


def _escape(text: str) -> str:
    return html.escape(text, quote=True)


def _safe_url(url: str) -> str | None:
    """Return `url` if it may be put in an href/src, else None.

    A URL with no scheme at all is rejected rather than treated as relative: the page
    lives in a throwaway temp directory, so a relative link could only ever resolve to
    something the agent did not mean to reference.
    """
    lowered = url.lower()
    if lowered.startswith(_SAFE_SCHEMES):
        return url
    return None


def _image_url(url: str) -> str:
    """`url` with a bare absolute or `~` path turned into the `file://` URL it means.

    Agents often write `![x](/tmp/shot.png)` instead of `![x](file:///tmp/shot.png)`.
    An image can only ever be a local file or a remote URL, so a leading `/` or `~/` is
    unambiguous here; a relative path stays rejected (see `_safe_url`).
    """
    if url.startswith("~/"):
        url = str(Path(url).expanduser())
    if url.startswith("/") and not url.startswith("//"):
        # `%` stays: agents also write a path that is already percent-encoded.
        return "file://" + quote(url, safe="/%")
    return url


def plain_label(label: str) -> str:
    """Return an option's inline Markdown `label` as it reads: without formatting.

    One that is only images reads as their descriptions, and one with nothing to read as
    "option", never as its Markdown: that names a local path, which a guest's page must not.
    """
    rendered = render_inline(label)
    text = html.unescape(re.sub(r"<[^>]+>", "", rendered)).strip()
    if "<img" in rendered and not text:
        return html.unescape(" ".join(re.findall(r'alt="([^"]*)"', rendered))).strip() or "image"
    # Not `"<" in rendered`: a guest's link to a local file renders as nothing at all.
    return text or ("option" if label.strip() else label)


def render_inline(text: str, *, asset_base_url: str | None = None) -> str:
    """Render the inline span constructs in `text`, escaping everything else.

    `asset_base_url`, if set, is where a `file://` image is rewritten to instead of
    embedding the `file://` URL as-is, see `_render_match`'s image branch for why.
    """
    return _inline(text, asset_base_url, 0)


# Spans nest by recursion: a run of thousands of `*` nested that deep and overflowed the
# stack. Deeper than this, the text stays as typed; no prose nests emphasis this far.
_MAX_NESTING = 8


# The target of a link or image to a local file that is no valid one and so stays as typed:
# a plain path, a title or space after it, brackets that do not pair up.
_LOCAL_TARGET = re.compile(
    r"\]\(\s*+<?\s*+(?:file:|[a-z]:[\\/]|~|\.{0,2}/)"
    r"(?:(?:[^()\n]|\([^()\n]*\))*+\)|\S*)",
    re.IGNORECASE,
)


def _literal(text: str) -> str:
    """Return `text` escaped, on a guest's page without the path of a link in it."""
    if _shared_image.get() is not None:
        text = _LOCAL_TARGET.sub("]", text)
    return _escape(text)


def _inline(text: str, asset_base_url: str | None, depth: int) -> str:
    if depth > _MAX_NESTING:
        return _literal(text)
    out: list[str] = []
    pos = 0
    for match in _INLINE.finditer(text):
        out.append(_literal(text[pos : match.start()]))
        out.append(_render_match(match, asset_base_url, depth + 1))
        pos = match.end()
    out.append(_literal(text[pos:]))
    return "".join(out)


# Set while a share's page is rendered.
_shared_image: ContextVar[Callable[[str], str] | None] = ContextVar("shared_image", default=None)


@contextmanager
def sharing_images(url_for: Callable[[str], str]) -> Generator[None]:
    """Render for a guest: no `file:` URL reaches the page, since it names a local path.

    A local image gets the URL `url_for` returns for its path, and a link to a local
    file is left as its text.
    """
    token = _shared_image.set(url_for)
    try:
        yield
    finally:
        _shared_image.reset(token)


def image_src(url: str, asset_base_url: str | None) -> str:
    """Return the `src` to embed for image `url`, rewriting a `file://` one if asked to.

    A page opened straight from disk (`file://`) can load a `file://` image with no
    help; a page served over `http://` (a reused `ask`/`show` tab, see
    `listener.SessionListener`) cannot, since browsers refuse a `file://` subresource
    referenced from a non-`file://` document. `asset_base_url` is that session's
    `/asset?t=...` route (see `SessionListener.asset_base_url`/`read_asset`), which
    reads the file itself and streams it back over the same `http://` origin the page
    already trusts. `asset_base_url` is None when there is no such session, the
    ordinary `file://`-opened page, where the raw URL already works, and on a share's
    page, where `sharing_images` decides.
    """
    url_for = _shared_image.get()
    if url_for is not None and url.lower().startswith("file:"):
        return url_for(unquote(urlsplit(url).path))
    if asset_base_url is not None and url.lower().startswith("file://"):
        path = unquote(urlsplit(url).path)
        with _rendered_lock:
            _rendered_assets.setdefault(asset_base_url, set()).add(path)
        return f"{asset_base_url}&path={quote(path, safe='')}"
    return url


# Per `/asset` route (one per session, its token in the URL), the paths `image_src` put
# into that session's pages. `GET /asset` serves only these, so the token alone does not
# open every image-named file on disk, nor one only another session's page showed.
_rendered_assets: dict[str, set[str]] = {}
_rendered_lock = threading.Lock()


def is_rendered_asset(asset_base_url: str, path: str) -> bool:
    """Whether a page rendered for `asset_base_url` references `path`."""
    with _rendered_lock:
        return path in _rendered_assets.get(asset_base_url, ())


def forget_rendered_assets(asset_base_url: str) -> None:
    """Drop what pages rendered for `asset_base_url` referenced: they are not shown any more."""
    with _rendered_lock:
        _rendered_assets.pop(asset_base_url, None)


def _render_match(match: re.Match[str], asset_base_url: str | None, depth: int) -> str:
    if match.group("tick"):
        # Code spans are escaped but not recursed into: backticks win over every other
        # inline marker, so `**x**` in code stays as typed.
        return f"<code>{_escape(match.group('code'))}</code>"

    if match.group("badge_value") is not None:
        value = match.group("badge_value").lower()
        if value not in _BADGE_VALUES:
            return _literal(match.group(0))
        text = _inline(match.group("badge_text"), asset_base_url, depth)
        return f'<span class="badge" data-axis="severity" data-value="{value}">{text}</span>'

    if match.group("img_url") is not None:
        url = _safe_url(_image_url(match.group("img_url")))
        alt = _escape(match.group("img_alt"))
        # A remote image would tell its server the page was opened, and from where.
        if url is None or url.lower().startswith(("http://", "https://")):
            return _literal(match.group(0))
        src = image_src(url, asset_base_url)
        return f'<img src="{_escape(src)}" alt="{alt}">'

    if match.group("link_url") is not None:
        url = _safe_url(match.group("link_url"))
        if url is None:
            return _literal(match.group(0))
        link_text = _inline(match.group("link_text"), asset_base_url, depth)
        if _shared_image.get() is not None and url.lower().startswith("file:"):
            return link_text
        # A new tab: following a link in place would drop what the user has entered.
        return f'<a href="{_escape(url)}" target="_blank" rel="noopener noreferrer">{link_text}</a>'

    bold = match.group("b_text") or match.group("ub_text")
    if bold is not None:
        return f"<strong>{_inline(bold, asset_base_url, depth)}</strong>"

    if match.group("s"):
        return f"<del>{_inline(match.group('s_text'), asset_base_url, depth)}</del>"

    italic = match.group("i_text") or match.group("ui_text")
    return f"<em>{_inline(italic, asset_base_url, depth)}</em>"


def _split_row(line: str) -> list[str]:
    """Split one `| a | b |` row into its cell texts, stripping the outer pipes."""
    stripped = line.strip().removeprefix("|").removesuffix("|")
    return [cell.strip() for cell in stripped.split("|")]


def _table_alignment(cell: str) -> str | None:
    left, right = cell.startswith(":"), cell.endswith(":")
    if left and right:
        return "center"
    if right:
        return "right"
    if left:
        return "left"
    return None


def _is_table_separator(line: str) -> bool:
    # A pipe is required, not just optional: a bare `---` is a thematic break (see
    # `_THEMATIC_BREAK`), and GFM itself never writes a separator row without pipes -
    # treating one as a single-cell table is what let a divider after a line that happens
    # to contain `|` swallow both lines into a bogus table.
    if "|" not in line:
        return False
    cells = _split_row(line)
    return bool(cells) and all(_TABLE_SEPARATOR_CELL.match(cell) for cell in cells)


def _render_table_row(
    tag: str, cells: list[str], aligns: list[str | None], asset_base_url: str | None
) -> str:
    rendered = []
    for index, cell in enumerate(cells):
        align = aligns[index] if index < len(aligns) else None
        style = f' style="text-align:{align}"' if align else ""
        cell_html = render_inline(cell, asset_base_url=asset_base_url)
        rendered.append(f"<{tag}{style}>{cell_html}</{tag}>")
    return "<tr>" + "".join(rendered) + "</tr>"


def _render_table(
    header: list[str],
    aligns: list[str | None],
    rows: list[list[str]],
    asset_base_url: str | None,
) -> str:
    thead = f"<thead>{_render_table_row('th', header, aligns, asset_base_url)}</thead>"
    body_rows = "".join(_render_table_row("td", row, aligns, asset_base_url) for row in rows)
    tbody = f"<tbody>{body_rows}</tbody>"
    # The wrapper scrolls a table wider than its column instead of widening the page.
    return f'<div class="table-wrap"><table>{thead}{tbody}</table></div>'


def _render_list(
    entries: list[tuple[int, str, str]], start: int, asset_base_url: str | None
) -> tuple[str, int]:
    """Render one `<ul>`/`<ol>` from `entries` starting at `start`, returning (html, next).

    `entries` is a flat (indent, tag, text) sequence for a contiguous run of list lines;
    nesting is inferred from indent increasing, the same way the block loop above infers
    nesting for nothing else, there is no separate tree built ahead of time. A deeper
    indent right after an item becomes that item's own nested list (recursing); a tag
    change at the *same* indent ends the current list rather than joining it, so `1. one`
    followed by `- two` renders as two sibling lists, not one with a mismatched marker.
    """
    indent, tag, _ = entries[start]
    items: list[str] = []
    index = start
    while index < len(entries) and entries[index][0] == indent and entries[index][1] == tag:
        content = render_inline(entries[index][2], asset_base_url=asset_base_url)
        index += 1
        if index < len(entries) and entries[index][0] > indent:
            nested_html, index = _render_list(entries, index, asset_base_url)
            content += nested_html
        items.append(f"<li>{content}</li>")
    return f"<{tag}>{''.join(items)}</{tag}>", index


def _render_diff_block(body_lines: list[str]) -> str:
    """Render a ```diff fenced block, one `.line` per row, classified by its leading marker.

    The marker itself is stripped from the text and re-added by CSS (`::before`), which
    is what lets the minimal diff style show it in a fixed accent colour instead of
    whatever colour plain text happens to render in.
    """
    rows: list[str] = []
    for line in body_lines:
        if line.startswith("@@"):
            rows.append(f'<div class="line hunk">{_escape(line) or "&nbsp;"}</div>')
        elif line.startswith(("+++", "---")):
            rows.append(f'<div class="line file">{_escape(line) or "&nbsp;"}</div>')
        elif line[:1] in ("+", "-"):
            cls = "add" if line[0] == "+" else "del"
            rows.append(f'<div class="line {cls}">{_escape(line[1:]) or "&nbsp;"}</div>')
        else:
            text = line[1:] if line.startswith(" ") else line
            rows.append(f'<div class="line ctx">{_escape(text) or "&nbsp;"}</div>')
    return '<div class="twb-diff">' + "".join(rows) + "</div>"


def _expand_literal_newlines(lines: list[str]) -> list[str]:
    r"""Split a literal `\n` escape into a real line break, everywhere except a fence.

    Skips fenced blocks (tracked the same way the main loop tracks them, via `_FENCE`)
    because a literal `\n` there is often the point, regex source, JSON shown as text ,
    and expanding it would corrupt code the author meant literally.
    """
    out: list[str] = []
    in_fence = False
    for line in lines:
        if (_FENCE_CLOSE if in_fence else _FENCE).match(line.strip()):
            in_fence = not in_fence
            out.append(line)
            continue
        if in_fence:
            out.append(line)
            continue
        out.extend(_LITERAL_NEWLINE.split(line))
    return out


# A question's first paragraph renders bold, so past this length it reads as a wall.
LONG_QUESTION_CHARS = 240
# Soft limit on the whole question: past it the page takes the wide column, so context
# in a long question is not squeezed into the narrow one. Never rejects a question.
WIDE_QUESTION_CHARS = 400
_MAX_LEAD_CHARS = 200


def first_paragraph(question: str) -> str:
    return question.strip().split("\n\n", 1)[0]


def _lead_end(paragraph: str, terminator: str) -> int:
    """Index just past the first `terminator` outside a code span or a markdown link, or -1.

    A `[link text](url)` is skipped as one unit, the same as a code span: a `. `/`: `
    inside the link text would otherwise get a `**` spliced into the middle of the
    `[...](...)` construct, which `_INLINE`'s link pattern then fails to match at all -
    turning a working link into a dangling `]` plus a raw, unlinked `(url)`.
    """
    in_code = False
    index = 0
    while index < len(paragraph):
        char = paragraph[index]
        if char == "`":
            in_code = not in_code
            index += 1
            continue
        if not in_code and char == "[":
            close = paragraph.find("]", index)
            if close != -1:
                index = close + 1
                if paragraph[index : index + 1] == "(":
                    paren_close = paragraph.find(")", index)
                    if paren_close != -1:
                        index = paren_close + 1
                continue
        if not in_code and char == terminator and paragraph[index + 1 : index + 2] in (" ", "\n"):
            return index + 1
        index += 1
    return -1


def bold_lead(question: str) -> str | None:
    """`question` with its first sentence in bold, or None unless its first paragraph is long.

    The first sentence ends at the first `. `, else the first `: `, outside code spans.
    One longer than `_MAX_LEAD_CHARS` is not bolded: it would be the same wall again.
    """
    paragraph = first_paragraph(question)
    if len(paragraph) <= LONG_QUESTION_CHARS:
        return None
    for terminator in (".", ":"):
        end = _lead_end(paragraph, terminator)
        if 0 < end <= _MAX_LEAD_CHARS:
            lead = paragraph[:end]
            # A lead that already carries its own `**`/`__` must not be wrapped in
            # another pair: the inline renderer pairs markers left to right, so nesting
            # them this way strands one marker as literal text and mis-closes the rest
            # (see markdown.py's test for the exact garbled output). Leaving the question
            # unbolded is better than corrupting it.
            if "**" in lead or "__" in lead:
                continue
            start = question.index(paragraph)
            return f"{question[:start]}**{lead}**{question[start + end :]}"
    return None


def render_markdown(text: str, *, asset_base_url: str | None = None) -> str:
    """Render `text` to an HTML fragment. Returns "" for empty or whitespace-only input.

    `asset_base_url` is threaded down to every inline render, see `image_src`.
    """
    if not text or not text.strip():
        return ""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = _expand_literal_newlines(lines)
    blocks = _Blocks(asset_base_url)
    index = 0
    while index < len(lines):
        index = _render_block(blocks, lines, index)
    blocks.flush_all()
    return "".join(blocks.out)


class _Blocks:
    """The finished HTML, and the paragraph, list and quote still collecting lines."""

    def __init__(self, asset_base_url: str | None) -> None:
        self.asset = asset_base_url
        self.out: list[str] = []
        self.paragraph: list[str] = []
        self.items: list[tuple[int, str, str]] = []
        self.quote: list[str] = []

    def _lines(self, lines: list[str]) -> str:
        return "<br>".join(render_inline(line, asset_base_url=self.asset) for line in lines)

    def flush_paragraph(self) -> None:
        if self.paragraph:
            self.out.append(f"<p>{self._lines(self.paragraph)}</p>")
            self.paragraph.clear()

    def flush_list(self) -> None:
        index = 0
        while index < len(self.items):
            html, index = _render_list(self.items, index, self.asset)
            self.out.append(html)
        self.items.clear()

    def flush_quote(self) -> None:
        if self.quote:
            self.out.append(f"<blockquote><p>{self._lines(self.quote)}</p></blockquote>")
            self.quote.clear()

    def flush_all(self) -> None:
        self.flush_paragraph()
        self.flush_list()
        self.flush_quote()

    def add(self, html: str) -> None:
        """Add a block that stands alone: whatever was collecting ends before it."""
        self.flush_all()
        self.out.append(html)


def _render_block(blocks: _Blocks, lines: list[str], index: int) -> int:
    """Take the block starting at `lines[index]` into `blocks`; the index after it."""
    line = lines[index]
    if (fence := _FENCE.match(line.strip())) is not None:
        # An unterminated fence runs to the end of the input rather than erroring: a
        # truncated prompt should still render everything before the break.
        end = index + 1
        while end < len(lines) and not _FENCE_CLOSE.match(lines[end].strip()):
            end += 1
        blocks.add(_render_fence(fence.group(1), lines[index + 1 : end], blocks.asset))
        return end + 1
    if not line.strip():
        blocks.flush_all()
        return index + 1
    if (heading := _HEADING.match(line)) is not None:
        level = len(heading.group(1))
        title = render_inline(heading.group(2), asset_base_url=blocks.asset)
        blocks.add(f"<h{level}>{title}</h{level}>")
        return index + 1
    if _THEMATIC_BREAK.match(line.strip()):
        blocks.add("<hr>")
        return index + 1
    if (quote := _QUOTE.match(line)) is not None:
        blocks.flush_paragraph()
        blocks.flush_list()
        blocks.quote.append(quote.group(1))
        return index + 1
    bullet = _BULLET.match(line)
    item = bullet or _ORDERED.match(line)
    if item is None and _starts_table(lines, index):
        return _render_table_at(blocks, lines, index)
    if item is not None:
        blocks.flush_paragraph()
        blocks.flush_quote()
        indent = len(item.group(1).expandtabs())
        blocks.items.append((indent, "ul" if bullet is not None else "ol", item.group(2)))
        return index + 1
    blocks.flush_list()
    blocks.flush_quote()
    blocks.paragraph.append(line)
    return index + 1


def mermaid_enabled() -> bool:
    """Return False under `--no-mermaid`: a mermaid fence is then a code block."""
    # Imported here: config imports page, which imports this module.
    from . import config

    return config.current.mermaid


def _render_fence(language: str, body: list[str], asset_base_url: str | None) -> str:
    if language == "diff":
        return _render_diff_block(body)
    if language == "verdict":
        # Prose, not code: rendered inline like a paragraph, wrapped for base.css's
        # `[data-role="verdict"]` style.
        inner = "<br>".join(render_inline(line, asset_base_url=asset_base_url) for line in body)
        return f'<div data-role="verdict">{inner}</div>'
    if language == "mermaid" and mermaid_enabled():
        # Drawn client-side by page.py's mermaid loader, which only a page with one of
        # these gets (see _needs_mermaid there). mermaid.run() reads the escaped source
        # back through .textContent, which un-escapes it.
        return f'<pre class="mermaid">{_escape("\n".join(body))}</pre>'
    attr = f' data-language="{_escape(language)}"' if language else ""
    source = "\n".join(body)
    code = highlight_code(language, source) or _escape(source)
    return f'<pre class="code-block"{attr}><code>{code}</code></pre>'


def _starts_table(lines: list[str], index: int) -> bool:
    """Whether `lines[index]` is a table's header row: a `|` line before a separator row.

    Neither row is identifiable alone, so the next line decides. The caller has already
    ruled out a list item: `- a | b` before a separator stays a list, keeping its marker.
    """
    return "|" in lines[index] and index + 1 < len(lines) and _is_table_separator(lines[index + 1])


def _render_table_at(blocks: _Blocks, lines: list[str], index: int) -> int:
    header = _split_row(lines[index])
    aligns = [_table_alignment(cell) for cell in _split_row(lines[index + 1])]
    index += 2
    rows: list[list[str]] = []
    while index < len(lines) and lines[index].strip() and "|" in lines[index]:
        rows.append(_split_row(lines[index]))
        index += 1
    blocks.add(_render_table(header, aligns, rows, blocks.asset))
    return index
