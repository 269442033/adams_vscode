"""Parser for Adams CMD language.

Tokenizes raw .cmd text into Statement objects.
Ported from src/cmd_completion_provider.ts.js with extensions for
full-file parsing (line/column tracking, argument extraction, etc.).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


# ---------------------------------------------------------------------------
# Data structures
# ---------------------------------------------------------------------------

@dataclass
class EmbeddedCommand:
    """One logical command embedded in a ``commands=`` string array.

    ``source_map`` maps every character in ``text`` back to its original
    (line, column) in the document.  Child ``statements`` already carry those
    original coordinates, so hover/completion/linter can use them directly.
    """
    text: str
    source_start_line: int
    source_start_column: int
    source_end_line: int
    source_end_column: int
    source_map: List[Tuple[int, int]] = field(default_factory=list)
    statements: List[Statement] = field(default_factory=list)
    parent_statement: Optional[Statement] = None
    parent_argument: Optional[Argument] = None
    array_index: int = 0
    element_indices: List[int] = field(default_factory=list)
    is_placeholder: bool = False


@dataclass
class Argument:
    name: str         # e.g. "marker_name"
    value: str        # raw text value, not interpreted
    name_line: int    # 0-based line of the argument name token
    name_column: int  # 0-based column of the argument name token
    value_line: int   # 0-based line of the value start
    value_column: int # 0-based column of the value start
    value_start_offset: int = -1
    value_end_offset: int = -1
    embedded_commands: List[EmbeddedCommand] = field(default_factory=list)


@dataclass
class Statement:
    command_key: str                          # as written by user, lower-cased, single-spaced
    resolved_command_key: Optional[str]       # canonical form after abbreviation resolution, or None
    arguments: List[Argument] = field(default_factory=list)
    command_key_tokens: List[Tuple[str, int, int]] = field(default_factory=list)  # [(token, line, col), ...]
    line_start: int = 0                       # 0-based first line
    line_end: int = 0                         # 0-based last line (inclusive)
    raw_text: str = ""                        # full raw text including continuations (no comments)
    is_comment: bool = False
    is_blank: bool = False
    is_control_flow: bool = False
    control_flow_keyword: Optional[str] = None
    is_property_assignment: bool = False
    embedded_commands: List[EmbeddedCommand] = field(default_factory=list)


# Arguments whose string values are themselves Adams commands.
# Kept as configuration so more command families can be enabled without
# hard-coding a single command (e.g. interface push_button / option_menu).
EMBEDDED_COMMAND_ARGS = frozenset({"commands", "dbl_commands"})


# Control-flow keywords (first word only triggers control-flow detection)
_CONTROL_FLOW_KEYWORDS = frozenset(
    ["if", "else", "elseif", "end", "for", "while"]
)


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------

def _find_comment_start(line: str) -> int:
    """Return the index of the first unquoted '!' comment character, or len(line).

    In Adams CMD, '!' is a comment delimiter only when it appears OUTSIDE
    parentheses.  Inside parentheses it is the logical NOT operator (e.g.
    ``!DB_EXISTS(...)``) or the first character of the inequality operator
    ``!=``.  This function tracks paren depth so that '!' inside any level
    of parentheses is never mistaken for a comment start.

    Also correctly ignores '!' inside double-quoted or single-quoted strings,
    including strings that contain backslash-escaped quote characters (\\" or \\').
    """
    in_double = False
    in_single = False
    paren_depth = 0
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == '\\' and i + 1 < n:
            next_ch = line[i + 1]
            if in_double and next_ch == '"':
                i += 2  # skip escaped double-quote inside double-quoted string
                continue
            if in_single and next_ch == "'":
                i += 2  # skip escaped single-quote inside single-quoted string
                continue
        if ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "'" and not in_double:
            in_single = not in_single
        elif not in_double and not in_single:
            if ch == '(':
                paren_depth += 1
            elif ch == ')' and paren_depth > 0:
                paren_depth -= 1
            elif ch == '!' and paren_depth == 0:
                return i
        i += 1
    return n


def _strip_comment(line: str) -> str:
    """Return line with trailing comment removed."""
    return line[:_find_comment_start(line)]


def _is_continuation(line: str) -> bool:
    """Return True if the stripped-of-comment line ends with '&'."""
    stripped = _strip_comment(line).rstrip()
    return stripped.endswith('&')


def _strip_continuation(line: str) -> str:
    """Remove the trailing '&' (and any whitespace after stripping comment)."""
    stripped = _strip_comment(line).rstrip()
    if stripped.endswith('&'):
        return stripped[:-1]
    return stripped


# A physical line consisting of one double-quoted segment (optionally followed by
# a comma left over after removing the outer continuation '&').  Adams accepts
# whole commands wrapped in double quotes, one quoted chunk per physical line,
# e.g.:
#     "acar analysis suspension svc submit &",  &
#     "   assembly=$o_suspension &",  &
#     "   wheel_roll_radius=$f_tire"
# The quote wrapper and the '&' inside the quotes are syntactic scaffolding --
# the real command is the concatenation of the chunk contents.
_QUOTED_SEGMENT_RE = re.compile(r'^([ \t]*)(")((?:\\.|[^"\\])*)(")[ \t]*,?[ \t]*$')


def _dequote_segment(text_part: str) -> Optional[Tuple[str, List[int]]]:
    """Unwrap one double-quoted command chunk.

    ``text_part`` is a line after comment and outer continuation '&' stripping.
    Returns ``(unwrapped_text, column_indices)`` where ``column_indices`` maps
    each character of ``unwrapped_text`` back to its original column in the
    physical line, or ``None`` if the line is not a single quoted segment.

    Leading/trailing whitespace inside the quotes and a trailing in-quote '&'
    line-continuation marker are removed as well.
    """
    m = _QUOTED_SEGMENT_RE.match(text_part)
    if not m:
        return None

    inner_start = m.start(3)
    inner = m.group(3)
    stripped = inner.strip(' \t')
    if not stripped:
        return '', []

    new_start = inner_start + (len(inner) - len(inner.lstrip(' \t')))
    new_end = new_start + len(stripped)

    # Drop the in-quote continuation marker, e.g. `submit &"` -> `submit`
    if stripped.endswith('&'):
        new_end -= 1
        while new_end > new_start and text_part[new_end - 1] in ' \t':
            new_end -= 1

    return text_part[new_start:new_end], list(range(new_start, new_end))


# ---------------------------------------------------------------------------
# Continuation-line grouping
# ---------------------------------------------------------------------------

def _is_comment_only(line: str) -> bool:
    """Return True if the line is a comment-only line (first non-whitespace is '!')."""
    return line.lstrip().startswith('!')


def _starts_quoted_command_continuation(line: str) -> bool:
    """True when *line* starts a quoted command block with an in-quote ``&``.

    A quoted command block is each physical line wrapped in double quotes and
    terminated by an in-quote ``&`` (plus the outer continuation ``&``), e.g.
    ``"acar analysis ... &",  &``.  Such a line must start a new logical
    statement even when the previous unquoted line also ends with ``&``.
    Ordinary quoted string arguments (``"value", &``) do not carry an in-quote
    ``&`` and keep the old grouping behaviour.
    """
    is_cont = _is_continuation(line)
    part = _strip_continuation(line) if is_cont else _strip_comment(line)
    match = _QUOTED_SEGMENT_RE.match(part)
    if not match:
        return False
    inner = match.group(3).strip(' \t')
    if not inner.endswith('&'):
        return False
    dequoted = _dequote_segment(part)
    return bool(
        dequoted is not None
        and dequoted[0]
        and (dequoted[0][0].isalpha() or dequoted[0][0] == '_')
    )


def _group_continuation_lines(
    lines: List[str],
) -> List[Tuple[int, int, str, List[Tuple[int, int, int]]]]:
    """Group physical lines connected by '&' into logical statements.

    Returns a list of tuples:
        (line_start, line_end, joined_text, line_offsets)

    line_offsets is a list of (char_pos, phys_line, col) triples --
    for every character position in joined_text, which physical line
    and column it came from.  This enables precise diagnostic positions.

    Comment-only lines inside a continuation group are absorbed silently.
    Lines that are blank (empty or whitespace-only without '&') terminate
    the group.  Lines containing only '&' (spacer lines) are absorbed --
    they do not break the group.
    Note: a '&' appearing after '!' in a comment line is NOT a
    continuation marker -- it is part of the comment.
    """
    groups = []
    i = 0
    n = len(lines)

    while i < n:
        start = i
        parts = []          # text segments (comment stripped, & stripped)
        offsets = []        # (char_pos_in_joined, phys_line, col)
        char_pos = 0
        in_continuation = False  # True after the first real continuation line

        # Quoted command statements wrap each physical line in double quotes
        # (see _dequote_segment).  Detect the construct from the first line of
        # the group so ordinary quoted array values in other commands (e.g.
        # `macro create commands= "..." , &`) keep their existing parsing.
        first_raw = lines[start]
        first_is_cont = _is_continuation(first_raw)
        first_part = _strip_continuation(first_raw) if first_is_cont else _strip_comment(first_raw)
        first_dequoted = _dequote_segment(first_part)
        is_quoted_command_group = bool(
            first_dequoted is not None
            and first_dequoted[0]
            and (first_dequoted[0][0].isalpha() or first_dequoted[0][0] == '_')
        )

        while i < n:
            raw = lines[i]

            # Inside a continuation group:
            # - Comment-only lines are absorbed silently.
            # - Lines containing only '&' (optionally preceded by whitespace)
            #   are absorbed as placeholder spacer lines -- a common pattern
            #   in generated Adams CMD files.
            # - Blank lines (empty or whitespace-only, with NO '&') terminate
            #   the continuation group.
            if in_continuation:
                if _is_comment_only(raw):
                    i += 1
                    continue
                if not raw.strip():
                    # Empty or whitespace-only without '&' — break the group
                    i += 1
                    break
                if not is_quoted_command_group and _starts_quoted_command_continuation(raw):
                    # A quoted command block starts its own statement even if
                    # the previous unquoted command ended with '&'.  Leave `i`
                    # on this line so the outer loop groups it as quoted.
                    # Exclude comma/equals-ending continuations: those are
                    # quoted string arrays such as `macro create commands=`.
                    joined_so_far = " ".join(parts).rstrip()
                    if not joined_so_far.endswith(("=", ",")):
                        break

            is_cont = _is_continuation(raw)
            text_part = _strip_continuation(raw) if is_cont else _strip_comment(raw)
            col_indices = list(range(len(text_part)))

            if is_quoted_command_group:
                dequoted = _dequote_segment(text_part)
                if dequoted is not None:
                    text_part, col_indices = dequoted

            # Build per-character offset mapping for this segment
            for idx, ch in enumerate(text_part):
                offsets.append((char_pos, i, col_indices[idx]))
                char_pos += 1

            # Add a space separator between joined lines (unless last segment)
            # We record the space as belonging to the start of the *next* line
            # so any error on the space points somewhere sensible.
            if is_cont:
                # Record separator space as belonging to the continuation line
                sep_col = (col_indices[-1] + 1) if col_indices else 0
                offsets.append((char_pos, i, sep_col))
                char_pos += 1
                parts.append(text_part)
                in_continuation = True
                i += 1
            else:
                parts.append(text_part)
                i += 1
                break

        joined = " ".join(parts)
        groups.append((start, i - 1, joined, offsets))

    return groups


def _char_to_line_col(
    char_pos: int,
    offsets: List[Tuple[int, int, int]],
) -> Tuple[int, int]:
    """Map a character position in joined_text back to (phys_line, col).

    Uses the offsets list from _group_continuation_lines.
    Falls back to the last entry if char_pos is out of range.
    """
    if not offsets:
        return (0, 0)

    # Binary-search would be faster but linear is fine for typical statement lengths
    best = offsets[0]
    for entry in offsets:
        if entry[0] <= char_pos:
            best = entry
        else:
            break
    return (best[1], best[2] + (char_pos - best[0]))


# ---------------------------------------------------------------------------
# Value consumption (ported from cmd_completion_provider.ts.js)
# ---------------------------------------------------------------------------

def _consume_argument_value(text: str, start: int) -> int:
    """Consume a single argument value starting at position start.

    Handles:
    - Quoted strings: "..."
    - Parenthesised expressions: (...) with nesting
    - Bare words: sequences of non-whitespace chars (stops at whitespace)

    Returns the position immediately after the consumed value.
    """
    if start >= len(text):
        return start

    ch = text[start]

    # Quoted string (double-quoted)
    # Handles backslash-escaped quotes (\") inside the string.
    if ch == '"':
        i = start + 1
        while i < len(text):
            c = text[i]
            if c == '\\' and i + 1 < len(text) and text[i + 1] == '"':
                i += 2  # skip escaped quote
                continue
            if c == '"':
                break
            i += 1
        return i + 1 if i < len(text) else i

    # Quoted string (single-quoted)
    # Handles backslash-escaped quotes (\') inside the string.
    if ch == "'":
        i = start + 1
        while i < len(text):
            c = text[i]
            if c == '\\' and i + 1 < len(text) and text[i + 1] == "'":
                i += 2  # skip escaped quote
                continue
            if c == "'":
                break
            i += 1
        return i + 1 if i < len(text) else i

    # Parenthesised expression (with nesting, ignores quoted contents)
    if ch == '(':
        depth = 0
        in_double = False
        in_single = False
        i = start
        while i < len(text):
            c = text[i]
            if c == '"' and not in_single:
                in_double = not in_double
            elif c == "'" and not in_double:
                in_single = not in_single
            elif not in_double and not in_single:
                if c == '(':
                    depth += 1
                elif c == ')':
                    depth -= 1
                    if depth == 0:
                        return i + 1
            i += 1
        return i  # unclosed paren

    # Bare word (may contain embedded quoted segments, e.g. .MODEL."Part 1")
    i = start
    while i < len(text) and not text[i].isspace():
        ch = text[i]
        if ch in ('"', "'"):
            # Consume through the matching closing quote so that spaces inside
            # quoted segments (e.g. "Part 1") do not terminate the bare word.
            quote = ch
            i += 1
            while i < len(text) and text[i] != quote:
                i += 1
            if i < len(text):
                i += 1  # consume the closing quote
        else:
            i += 1
    return i


def _consume_comma_separated_tail(text: str, i: int, value_start: int) -> int:
    """After consuming a value, continue consuming comma-separated values.

    Handles: stiffness=1e6, 1e6, 1e6
    Also handles whitespace before a leading comma, e.g.:
        points_for_profile = 30.0, 0.0, 60.0         , 60.0, 0.0, 80.0
    which arises when comma-prefixed continuation lines are joined.
    Stops when a new word= pattern or end of text is reached.
    """
    while True:
        # Trailing comma already consumed into the value (e.g. bare-word "1e6,")
        has_trailing_comma = (i > value_start and i <= len(text)
                              and i > 0 and text[i - 1] == ',')
        has_following_comma = (i < len(text) and text[i] == ',')

        # Also look past whitespace for a leading comma, e.g. "val   , next_val".
        # This pattern arises when Adams CMD continuation lines start with ", val"
        # (polyline coordinates, macro commands= arrays, etc.) and are joined.
        ws_comma_pos = -1
        if not has_trailing_comma and not has_following_comma:
            j = i
            while j < len(text) and text[j].isspace():
                j += 1
            if j < len(text) and text[j] == ',':
                ws_comma_pos = j

        if has_trailing_comma or has_following_comma or ws_comma_pos >= 0:
            if ws_comma_pos >= 0:
                next_pos = ws_comma_pos + 1
            else:
                next_pos = i
                if has_following_comma:
                    next_pos += 1
            while next_pos < len(text) and text[next_pos].isspace():
                next_pos += 1

            if next_pos >= len(text):
                break

            # Stop if the next token looks like a new arg=value pair
            if re.match(r'^\w+\s*=', text[next_pos:]):
                break

            i = _consume_argument_value(text, next_pos)
        else:
            break

    return i


# ---------------------------------------------------------------------------
# Command key extraction (ported from strip_argument_pairs in JS)
# ---------------------------------------------------------------------------

def _extract_command_key(text: str) -> str:
    """Strip all arg=value pairs from text to isolate the command key.

    Port of strip_argument_pairs() from cmd_completion_provider.ts.js.

    Example:
        "part create rigid_body name_and_position part_name=.model.P1 loc=0,0,0"
        → "part create rigid_body name_and_position"
    """
    result = []
    i = 0
    n = len(text)

    while i < n:
        if text[i].isspace():
            ws_start = i
            while i < n and text[i].isspace():
                i += 1
            # Look ahead: is the next token an arg= pattern?
            m = re.match(r'(\w+\s*=\s*)', text[i:])
            if m:
                # Consume the arg=value pair without adding to result
                value_start = i + len(m.group(0))
                end = _consume_argument_value(text, value_start)
                end = _consume_comma_separated_tail(text, end, value_start)
                i = end
            else:
                # It's whitespace between command keywords — keep it
                result.append(text[ws_start:i])
        else:
            result.append(text[i])
            i += 1

    return "".join(result).strip()


def _extract_command_key_tokens(
    text: str,
    offsets: List[Tuple[int, int, int]],
) -> List[Tuple[str, int, int]]:
    """Extract command-key word tokens with their physical line/column positions.

    Same logic as _extract_command_key (skip arg=value pairs) but returns a
    list of (token_text_lowercase, phys_line, phys_col) for each bare word
    in the command key.

    Example:
        "part create rigid_body part_name=.model.P1"
        → [("part", 0, 0), ("create", 0, 5), ("rigid_body", 0, 12)]
    """
    tokens: List[Tuple[str, int, int]] = []
    i = 0
    n = len(text)

    while i < n:
        # Skip whitespace
        if text[i].isspace():
            i += 1
            continue

        # Look ahead: is this an arg=value pair?
        m = re.match(r'(\w+\s*=\s*)', text[i:])
        if m:
            # Consume the arg=value pair entirely
            value_start = i + len(m.group(0))
            end = _consume_argument_value(text, value_start)
            end = _consume_comma_separated_tail(text, end, value_start)
            i = end
            continue

        # Bare word — part of the command key
        word_start = i
        while i < n and not text[i].isspace():
            i += 1
        word = text[word_start:i]
        line, col = _char_to_line_col(word_start, offsets)
        tokens.append((word.lower(), line, col))

    return tokens


# ---------------------------------------------------------------------------
# Argument extraction
# ---------------------------------------------------------------------------

def _extract_arguments(
    text: str,
    offsets: List[Tuple[int, int, int]],
) -> List[Argument]:
    """Extract all arg=value pairs from a statement's joined text.

    Returns a list of Argument objects with physical line/column positions.
    """
    arguments = []
    i = 0
    n = len(text)

    while i < n:
        # Must be at a word boundary (start or preceded by whitespace)
        if i > 0 and not text[i - 1].isspace():
            i += 1
            continue

        # Match word= pattern
        m = re.match(r'(\w+)\s*=\s*', text[i:])
        if not m:
            i += 1
            continue

        name = m.group(1)
        name_pos = i
        value_start = i + len(m.group(0))

        value_end = _consume_argument_value(text, value_start)
        value_end = _consume_comma_separated_tail(text, value_end, value_start)
        value = text[value_start:value_end].strip()

        name_line, name_col = _char_to_line_col(name_pos, offsets)
        val_line, val_col = _char_to_line_col(value_start, offsets)

        arguments.append(Argument(
            name=name.lower(),
            value=value,
            name_line=name_line,
            name_column=name_col,
            value_line=val_line,
            value_column=val_col,
            value_start_offset=value_start,
            value_end_offset=value_end,
        ))
        i = value_end if value_end > i else i + 1

    return arguments


def command_key_end_column(stmt) -> int:
    """Return the 0-based column one past the command key on its first line.

    ``command_key`` is whitespace-collapsed, so its length no longer matches
    the source span when keywords are separated by extra spaces.  This uses
    the token positions instead: the end of the last command-key token that
    sits on the statement's first line.  Falls back to start + len(command_key)
    when no token positions are available.
    """
    tokens = [t for t in stmt.command_key_tokens if t[1] == stmt.line_start]
    if tokens:
        text, _line, col = tokens[-1]
        return col + len(text)
    start = stmt.command_key_tokens[0][2] if stmt.command_key_tokens else 0
    return start + len(stmt.command_key)


# ---------------------------------------------------------------------------
# Embedded command arrays (commands= / dbl_commands=)
# ---------------------------------------------------------------------------

_QUOTED_ELEMENT_RE = re.compile(r'"((?:\\.|[^"\\])*)"')


def _chunk_offset(chunk_text: str, line: int, column: int) -> int:
    """Convert a (line, column) inside a chunk string to a character offset."""
    if line <= 0:
        return max(0, column)
    lines = chunk_text.splitlines(keepends=True)
    if line >= len(lines):
        return max(0, len(chunk_text) - 1)
    return sum(len(x) for x in lines[:line]) + max(0, column)


def _map_chunk_position(
    chunk_text: str,
    source_map: List[Tuple[int, int]],
    line: int,
    column: int,
) -> Tuple[int, int]:
    if not source_map:
        return (0, max(0, column))
    offset = _chunk_offset(chunk_text, line, column)
    if offset < 0:
        offset = 0
    if offset >= len(source_map):
        return source_map[-1]
    return source_map[offset]


def _remap_nested_embedded_command(
    embedded: EmbeddedCommand,
    chunk_text: str,
    source_map: List[Tuple[int, int]],
) -> None:
    """Recursively map nested embedded commands into original document coords.

    ``embedded`` was produced while parsing *chunk_text*, so all of its
    coordinates (including its source_map entries and child statements) are in
    chunk_text space.  Map them through the outer source_map exactly once.
    """
    embedded.source_start_line, embedded.source_start_column = _map_chunk_position(
        chunk_text, source_map,
        embedded.source_start_line, embedded.source_start_column,
    )
    embedded.source_end_line, embedded.source_end_column = _map_chunk_position(
        chunk_text, source_map,
        embedded.source_end_line, embedded.source_end_column,
    )
    embedded.source_map = [
        _map_chunk_position(chunk_text, source_map, line, col)
        for line, col in embedded.source_map
    ]
    # All coordinates in this subtree are already expressed in chunk_text
    # space (parse() remapped each nested level into its parent chunk), so the
    # remaining recursive mapping uses the same chunk_text/source_map pair.
    for child in embedded.statements:
        _remap_embedded_statement(child, chunk_text, source_map)


def _remap_embedded_statement(
    stmt: Statement,
    chunk_text: str,
    source_map: List[Tuple[int, int]],
) -> None:
    """Rewrite a Statement parsed from a chunk into original document coords."""
    chunk_lines = chunk_text.splitlines() or [""]

    new_start_line, _ = _map_chunk_position(chunk_text, source_map, stmt.line_start, 0)
    end_line_len = len(chunk_lines[stmt.line_end]) if 0 <= stmt.line_end < len(chunk_lines) else 0
    new_end_line, _ = _map_chunk_position(
        chunk_text, source_map, stmt.line_end, max(0, end_line_len - 1)
    )
    stmt.line_start = new_start_line
    stmt.line_end = new_end_line

    stmt.command_key_tokens = [
        (
            token_text,
            _map_chunk_position(chunk_text, source_map, token_line, token_col)[0],
            _map_chunk_position(chunk_text, source_map, token_line, token_col)[1],
        )
        for token_text, token_line, token_col in stmt.command_key_tokens
    ]

    for arg in stmt.arguments:
        arg.name_line, arg.name_column = _map_chunk_position(
            chunk_text, source_map, arg.name_line, arg.name_column
        )
        arg.value_line, arg.value_column = _map_chunk_position(
            chunk_text, source_map, arg.value_line, arg.value_column
        )
        arg.value_start_offset = -1
        arg.value_end_offset = -1

    # If an inner command itself contains a commands= array, its nested
    # EmbeddedCommand coordinates also need a second-level mapping.
    for nested in stmt.embedded_commands:
        _remap_nested_embedded_command(nested, chunk_text, source_map)


def _append_chunk_char(
    chars: List[str],
    maps: List[Tuple[int, int]],
    text: str,
    char_map: List[Tuple[int, int]],
) -> None:
    for ch, pos in zip(text, char_map):
        chars.append(ch)
        maps.append(pos)


def _attach_embedded_commands(
    stmt: Statement,
    joined: str,
    offsets: List[Tuple[int, int, int]],
) -> None:
    """Parse quoted command arrays in ``commands=`` / ``dbl_commands=`` args.

    Example:
        interface push_button modify ... commands = "!", &
            "vd ui warning_model_change", &
            "acar files assembly switch ..."
    Each quoted element is independent unless its text ends with ``&``; such
    elements are joined into one logical command before recursive parsing.
    """
    for arg in stmt.arguments:
        if arg.name not in EMBEDDED_COMMAND_ARGS:
            continue
        start = arg.value_start_offset
        end = arg.value_end_offset
        if start < 0 or end < 0 or end > len(joined) or end > len(offsets):
            continue
        val_text = joined[start:end]
        val_offsets = [(entry[1], entry[2]) for entry in offsets[start:end]]
        if not val_text:
            continue

        elements = []
        for match in _QUOTED_ELEMENT_RE.finditer(val_text):
            raw = match.group(1)
            raw_map = val_offsets[match.start(1):match.end(1)]
            if len(raw_map) != len(raw):
                # Defensive fallback: derive mapping from the element start.
                base_line, base_col = val_offsets[min(match.start(), len(val_offsets) - 1)][0:2]
                raw_map = [(base_line, base_col + k) for k in range(len(raw))]
            left = len(raw) - len(raw.lstrip(' \t'))
            right = len(raw.rstrip(' \t'))
            text = raw[left:right]
            cmap = raw_map[left:right]
            quote_start = val_offsets[match.start()]
            quote_end = val_offsets[min(match.end() - 1, len(val_offsets) - 1)]
            elements.append({
                'text': text,
                'map': cmap,
                'start_line': quote_start[0],
                'start_col': quote_start[1],
                'end_line': quote_end[0],
                'end_col': quote_end[1] + 1,
            })

        if not elements:
            continue

        chunks = []  # list of (text, map, first_index, last_index, start_pos, end_pos)
        cur_chars: List[str] = []
        cur_map: List[Tuple[int, int]] = []
        cur_first = 0
        cur_last = 0
        cur_start = None
        cur_end = None

        def flush():
            nonlocal cur_chars, cur_map, cur_first, cur_last, cur_start, cur_end
            if cur_chars:
                chunks.append(("".join(cur_chars), list(cur_map), cur_first, cur_last, cur_start, cur_end))
            cur_chars = []
            cur_map = []
            cur_start = None
            cur_end = None

        for idx, el in enumerate(elements):
            raw_text = el['text']
            body = raw_text.rstrip()
            continues = body.endswith('&')
            if continues:
                body = body[:-1].rstrip()
            char_map = el['map'][:len(body)]
            if cur_chars and body:
                # One separator space between joined elements; map it to the
                # start of the following element so diagnostics stay valid.
                cur_chars.append(' ')
                cur_map.append((el['start_line'], el['start_col']))
            if not cur_chars:
                cur_first = idx
                cur_start = (el['start_line'], el['start_col'])
            _append_chunk_char(cur_chars, cur_map, body, char_map)
            cur_last = idx
            cur_end = (el['end_line'], el['end_col'])
            if not continues:
                flush()
        flush()

        for chunk_text, chunk_map, first_idx, last_idx, cstart, cend in chunks:
            if not chunk_text:
                continue
            is_placeholder = chunk_text.strip() == "!"
            child_statements: List[Statement] = []
            if not is_placeholder:
                try:
                    child_statements = parse(chunk_text)
                    for child in child_statements:
                        _remap_embedded_statement(child, chunk_text, chunk_map)
                except Exception:  # noqa: BLE001
                    child_statements = []

            start_line, start_col = cstart or (arg.value_line, arg.value_column)
            end_line, end_col = cend or (start_line, start_col + len(chunk_text))
            embedded = EmbeddedCommand(
                text=chunk_text,
                source_start_line=start_line,
                source_start_column=start_col,
                source_end_line=end_line,
                source_end_column=end_col,
                source_map=chunk_map,
                statements=child_statements,
                parent_statement=stmt,
                parent_argument=arg,
                array_index=first_idx,
                element_indices=list(range(first_idx, last_idx + 1)),
                is_placeholder=is_placeholder,
            )
            stmt.embedded_commands.append(embedded)
            arg.embedded_commands.append(embedded)


def is_executable_embedded_argument(stmt: Statement, arg: Optional[Argument], schema) -> bool:
    """Whether *arg* is a schema-defined command-string array.

    This is the single semantic gate used by Hover, Completion, Semantic
    Tokens and Linter.  Structural parsing in ``_attach_embedded_commands``
    is intentionally schema-agnostic; consumers must filter through this
    function so ``macro create commands=`` remains a plain string array.

    The schema marks command arrays with ``array: true`` on the ``commands``
    argument (e.g. every ``interface push_button modify`` family).
    """
    if schema is None or arg is None or arg.name not in EMBEDDED_COMMAND_ARGS:
        return False
    # command_key can carry stray punctuation left over from quoted array
    # continuations (e.g. a trailing comma), so keep only word tokens.
    tokens = re.findall(r"[A-Za-z_][A-Za-z0-9_]*", stmt.command_key or "")
    if not tokens:
        return False
    try:
        resolved, _ = schema.resolve_command_key(tokens)
    except Exception:  # noqa: BLE001
        return False
    if resolved is None:
        return False
    # Macro definitions store their body as a string array but those strings
    # are macro source lines, not commands executed at this statement.
    if resolved == "macro create":
        return False
    try:
        cmd = schema.get_command(resolved)
    except Exception:  # noqa: BLE001
        return False
    if not cmd:
        return False
    arg_def = (cmd.get("args") or {}).get(arg.name)
    return bool(arg_def and arg_def.get("array"))


def find_embedded_statement_at(
    statements: List[Statement],
    line: int,
    character: Optional[int] = None,
    schema=None,
) -> Optional[Tuple[EmbeddedCommand, Statement]]:
    """Return the innermost embedded command statement covering a position.

    When *schema* is provided, only executable command-array elements
    (schema ``array: true`` on ``commands``/``dbl_commands``) are considered.
    """
    found = None
    for parent in statements:
        for embedded in parent.embedded_commands:
            if schema is not None and not is_executable_embedded_argument(
                parent, embedded.parent_argument, schema
            ):
                continue
            if not (embedded.source_start_line <= line <= embedded.source_end_line):
                continue
            if character is not None:
                if line == embedded.source_start_line and character < embedded.source_start_column:
                    continue
                if line == embedded.source_end_line and character > embedded.source_end_column:
                    continue
            for child in embedded.statements:
                if child.is_comment or child.is_blank:
                    continue
                if child.line_start <= line <= child.line_end:
                    found = (embedded, child)
                    nested = find_embedded_statement_at(
                        [child], line, character, schema=schema
                    )
                    if nested is not None:
                        return nested
    return found


def iter_executable_embedded_commands(statements: List[Statement], schema) -> List[EmbeddedCommand]:
    """Return executable embedded commands recursively, in source order."""
    result: List[EmbeddedCommand] = []
    for stmt in statements:
        for embedded in stmt.embedded_commands:
            if embedded.is_placeholder:
                continue
            if not is_executable_embedded_argument(stmt, embedded.parent_argument, schema):
                continue
            result.append(embedded)
            result.extend(iter_executable_embedded_commands(embedded.statements, schema))
    return result


def iter_executable_embedded_statements(statements: List[Statement], schema) -> List[Statement]:
    """Return all child Statements of executable embedded commands."""
    result: List[Statement] = []
    for embedded in iter_executable_embedded_commands(statements, schema):
        result.extend(embedded.statements)
    return result


def iter_embedded_statements(statements: List[Statement]) -> List[Statement]:
    """Return all embedded statements recursively (schema-agnostic helper).

    Prefer :func:`iter_executable_embedded_statements` in language features
    so plain string arrays such as ``macro create commands=`` are excluded.
    """
    result: List[Statement] = []
    for stmt in statements:
        for embedded in stmt.embedded_commands:
            if embedded.is_placeholder:
                continue
            result.extend(embedded.statements)
            result.extend(iter_embedded_statements(embedded.statements))
    return result


# ---------------------------------------------------------------------------
# Top-level parse function
# ---------------------------------------------------------------------------

def parse(text: str) -> List[Statement]:
    """Parse raw .cmd text into a list of Statement objects.

    Args:
        text: raw .cmd file content (any line endings)

    Returns:
        list of Statement objects, one per logical line / continuation group
    """
    lines = text.splitlines()
    groups = _group_continuation_lines(lines)
    statements = []

    for line_start, line_end, joined, offsets in groups:
        stripped = joined.strip()

        # Detect if the original first physical line of this group is comment-only.
        # We must check the original line because _group_continuation_lines strips
        # comment text from the joined output, turning comment lines into empty strings.
        first_raw_line = lines[line_start] if lines else ""
        is_first_line_comment = _is_comment_only(first_raw_line)

        # Comment-only line (check raw first, before the stripped blank check)
        if is_first_line_comment:
            statements.append(Statement(
                command_key="",
                resolved_command_key=None,
                line_start=line_start,
                line_end=line_end,
                raw_text=first_raw_line,
                is_comment=True,
            ))
            continue

        # Blank line (may also appear when a comment line was stripped to nothing)
        if not stripped:
            statements.append(Statement(
                command_key="",
                resolved_command_key=None,
                line_start=line_start,
                line_end=line_end,
                raw_text=joined,
                is_blank=True,
            ))
            continue

        # Extract the command key (strip arg=value pairs)
        cmd_key_raw = _extract_command_key(stripped)
        # Lower-case and collapse whitespace runs: Adams treats any amount of
        # whitespace between keywords as one separator, and continuation
        # joining leaves runs of spaces where '&' lines were glued together.
        cmd_key = " ".join(cmd_key_raw.lower().split())

        # Detect shorthand variable/property assignment: VarName=value,
        # .model.Var=value, $model.$name.prop=value, etc.
        # No valid Adams command key ever contains '='; the '=' always
        # belongs to argument-assignment syntax.  Continuation support is
        # intentionally not provided for this syntax.
        if '=' in cmd_key:
            statements.append(Statement(
                command_key="",
                resolved_command_key=None,
                line_start=line_start,
                line_end=line_end,
                raw_text=joined,
                is_property_assignment=True,
            ))
            continue

        # Detect control flow keywords (only first word matters)
        first_word = cmd_key.split()[0] if cmd_key.split() else ""
        if first_word in _CONTROL_FLOW_KEYWORDS:
            cf_tokens = _extract_command_key_tokens(joined, offsets)
            statements.append(Statement(
                command_key=cmd_key,
                resolved_command_key=None,
                line_start=line_start,
                line_end=line_end,
                raw_text=joined,
                is_control_flow=True,
                control_flow_keyword=first_word,
                command_key_tokens=cf_tokens,
            ))
            continue

        # Normal command statement — extract arguments
        args = _extract_arguments(joined, offsets)
        cmd_tokens = _extract_command_key_tokens(joined, offsets)

        stmt = Statement(
            command_key=cmd_key,
            resolved_command_key=None,  # filled in by rules.py rule_unknown_command
            arguments=args,
            command_key_tokens=cmd_tokens,
            line_start=line_start,
            line_end=line_end,
            raw_text=joined,
        )
        # Parse command-string arrays such as interface push_button commands=
        # so hover/completion/tokens/linter can work on the inner commands.
        _attach_embedded_commands(stmt, joined, offsets)
        statements.append(stmt)

    return statements
