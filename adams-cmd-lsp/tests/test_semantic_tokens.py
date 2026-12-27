"""Tests for semantic token support: parser command_key_tokens and server._compute_semantic_tokens."""

import pytest
import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from adams_cmd_lsp.parser import parse, _extract_command_key_tokens

# Guard: skip server tests if pygls/lsprotocol are not installed
try:
    from pygls.lsp.server import LanguageServer  # noqa: F401
    _PYGLS_AVAILABLE = True
except ImportError:
    _PYGLS_AVAILABLE = False

if _PYGLS_AVAILABLE:
    from adams_cmd_lsp import server as srv
    from adams_cmd_lsp.schema import Schema
    from adams_cmd_lsp.macros import MacroRegistry, MacroDefinition, MacroParameter


# ---------------------------------------------------------------------------
# _extract_command_key_tokens
# ---------------------------------------------------------------------------

def test_extract_tokens_single_word():
    offsets = [(0, 0, 0)]
    tokens = _extract_command_key_tokens("pause", offsets)
    assert tokens == [("pause", 0, 0)]


def test_extract_tokens_multi_word():
    text = "part create rigid_body"
    offsets = [(i, 0, i) for i in range(len(text))]
    tokens = _extract_command_key_tokens(text, offsets)
    assert tokens == [("part", 0, 0), ("create", 0, 5), ("rigid_body", 0, 12)]


def test_extract_tokens_skips_arg_value_pairs():
    text = "part create rigid_body part_name=.model.P1 loc=0,0,0"
    offsets = [(i, 0, i) for i in range(len(text))]
    tokens = _extract_command_key_tokens(text, offsets)
    assert tokens == [("part", 0, 0), ("create", 0, 5), ("rigid_body", 0, 12)]


def test_extract_tokens_leading_whitespace_skipped():
    text = "  part create"
    offsets = [(i, 0, i) for i in range(len(text))]
    tokens = _extract_command_key_tokens(text, offsets)
    assert tokens == [("part", 0, 2), ("create", 0, 7)]


def test_extract_tokens_empty_text():
    tokens = _extract_command_key_tokens("", [])
    assert tokens == []


def test_extract_tokens_only_arg_value():
    # Unlike _extract_command_key which would return the raw text as command key,
    # _extract_command_key_tokens correctly recognises the arg=value pattern at
    # position 0 and returns no command tokens.  This is intentional — command
    # key tokens should never start with an arg=value pair.
    text = "name=foo"
    offsets = [(i, 0, i) for i in range(len(text))]
    tokens = _extract_command_key_tokens(text, offsets)
    assert tokens == []


def test_extract_tokens_command_with_quoted_value():
    text = 'macro create macro_name=mymac user_entered_command="cdm wear"'
    offsets = [(i, 0, i) for i in range(len(text))]
    tokens = _extract_command_key_tokens(text, offsets)
    assert tokens == [("macro", 0, 0), ("create", 0, 6)]


# ---------------------------------------------------------------------------
# Statement.command_key_tokens populated by parse()
# ---------------------------------------------------------------------------

def test_parse_normal_command_has_tokens():
    stmts = parse("part create rigid_body part_name=.model.p1\n")
    cmd_stmt = [s for s in stmts if not s.is_comment and not s.is_blank][0]
    token_words = [t[0] for t in cmd_stmt.command_key_tokens]
    assert token_words == ["part", "create", "rigid_body"]


def test_parse_comment_has_no_tokens():
    stmts = parse("! this is a comment\n")
    assert stmts[0].is_comment
    assert stmts[0].command_key_tokens == []


def test_parse_blank_has_no_tokens():
    stmts = parse("\n")
    assert stmts[0].is_blank
    assert stmts[0].command_key_tokens == []


def test_parse_control_flow_has_tokens():
    stmts = parse("if condition(1)\n")
    assert stmts[0].is_control_flow
    assert stmts[0].command_key_tokens[0][0] == "if"


def test_parse_token_positions_are_correct():
    stmts = parse("model create model_name=my_model\n")
    cmd_stmt = [s for s in stmts if not s.is_comment and not s.is_blank][0]
    assert ("model", 0, 0) in cmd_stmt.command_key_tokens
    assert ("create", 0, 6) in cmd_stmt.command_key_tokens


def test_parse_continuation_line_tokens():
    """Command key tokens spanning a continuation line should have correct positions."""
    stmts = parse("cdm &\n  wear model=.model\n")
    cmd_stmt = [s for s in stmts if not s.is_comment and not s.is_blank][0]
    token_words = [t[0] for t in cmd_stmt.command_key_tokens]
    assert "cdm" in token_words
    assert "wear" in token_words
    # "cdm" should be on line 0, "wear" on line 1
    cdm_tok = [t for t in cmd_stmt.command_key_tokens if t[0] == "cdm"][0]
    wear_tok = [t for t in cmd_stmt.command_key_tokens if t[0] == "wear"][0]
    assert cdm_tok[1] == 0  # line 0
    assert wear_tok[1] == 1  # line 1
    assert wear_tok[2] == 2  # col 2 (after leading spaces)


# ---------------------------------------------------------------------------
# _compute_semantic_tokens (server-level)
# ---------------------------------------------------------------------------

@pytest.fixture()
def _setup_server():
    """Load schema and reset macro registry before/after each server test."""
    srv._schema = Schema.load()
    srv._macro_registry = None
    yield
    srv._schema = None
    srv._macro_registry = None


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_builtin_command_emits_tokens():
    """Built-in commands should produce keyword + parameter semantic tokens."""
    data = srv._compute_semantic_tokens(
        "model create model_name=my_model\n",
        "file:///test.cmd",
    )
    # 3 tokens: "model" (keyword), "create" (keyword), "model_name" (parameter)
    assert len(data) == 15
    tokens = [(data[i], data[i+1], data[i+2], data[i+3], data[i+4])
              for i in range(0, len(data), 5)]
    assert tokens[0] == (0, 0, 5, srv._TOKEN_TYPE_KEYWORD, 0)   # "model"
    assert tokens[1] == (0, 6, 6, srv._TOKEN_TYPE_KEYWORD, 0)   # "create"
    assert tokens[2] == (0, 7, 10, srv._TOKEN_TYPE_PARAMETER, 0)  # "model_name"


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_builtin_abbreviated_command():
    """Abbreviated built-in command should be resolved and emit keyword tokens."""
    data = srv._compute_semantic_tokens(
        "mod cre model_name=m1\n",
        "file:///test.cmd",
    )
    # "mod" and "cre" should both get keyword tokens, "model_name" a parameter token
    assert len(data) == 15
    tokens = [(data[i], data[i+1], data[i+2], data[i+3], data[i+4])
              for i in range(0, len(data), 5)]
    keyword_tokens = [t for t in tokens if t[3] == srv._TOKEN_TYPE_KEYWORD]
    assert len(keyword_tokens) == 2
    assert keyword_tokens[0][:3] == (0, 0, 3)  # "mod"
    assert keyword_tokens[1][:3] == (0, 4, 3)  # "cre"


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_builtin_invalid_arg_not_highlighted():
    """Invalid argument names on a built-in command should NOT get a parameter token."""
    data = srv._compute_semantic_tokens(
        "model create bogus_arg=foo\n",
        "file:///test.cmd",
    )
    tokens = [(data[i], data[i+1], data[i+2], data[i+3], data[i+4])
              for i in range(0, len(data), 5)]
    keyword_tokens = [t for t in tokens if t[3] == srv._TOKEN_TYPE_KEYWORD]
    parameter_tokens = [t for t in tokens if t[3] == srv._TOKEN_TYPE_PARAMETER]
    assert len(keyword_tokens) == 2  # "model" and "create"
    assert len(parameter_tokens) == 0  # "bogus_arg" not valid


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_builtin_abbreviated_arg_highlighted():
    """Abbreviated valid argument name on built-in command should get a parameter token."""
    # "mod" is a valid prefix for "model_name" on "model create"
    data = srv._compute_semantic_tokens(
        "model create mod=m1\n",
        "file:///test.cmd",
    )
    tokens = [(data[i], data[i+1], data[i+2], data[i+3], data[i+4])
              for i in range(0, len(data), 5)]
    parameter_tokens = [t for t in tokens if t[3] == srv._TOKEN_TYPE_PARAMETER]
    assert len(parameter_tokens) == 1
    # "mod" comes after "create" (col 6) on the same line, so delta_col = 13 - 6 = 7
    assert parameter_tokens[0][1] == 7

@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_unknown_command_no_registry():
    """Unknown commands with no macro registry should produce no tokens."""
    data = srv._compute_semantic_tokens(
        "cdm wear model=.model\n",
        "file:///test.cmd",
    )
    assert data == []


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_registry_macro_emits_tokens():
    """A workspace macro in the registry should emit keyword + parameter tokens."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="cdm wear",
        parameters={"model": None},
        source_file="/fake/tool.mac",
        line=0,
    ))
    srv._macro_registry = registry

    data = srv._compute_semantic_tokens(
        "cdm wear model=.model\n",
        "file:///test.cmd",
    )
    # 3 tokens × 5 ints each: "cdm" (keyword), "wear" (keyword), "model" (parameter)
    assert len(data) == 15
    tokens = [(data[i], data[i+1], data[i+2], data[i+3], data[i+4])
              for i in range(0, len(data), 5)]
    assert tokens[0] == (0, 0, 3, srv._TOKEN_TYPE_KEYWORD, 0)
    assert tokens[1] == (0, 4, 4, srv._TOKEN_TYPE_KEYWORD, 0)
    assert tokens[2] == (0, 5, 5, srv._TOKEN_TYPE_PARAMETER, 0)


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_inline_macro_emits_tokens():
    """A macro defined by 'macro create' in the same file should emit tokens."""
    srv._macro_registry = MacroRegistry()

    text = (
        'macro create macro_name=mymac user_entered_command="my_command"\n'
        "my_command arg1=val1\n"
    )
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    assert len(data) > 0
    tokens = [(data[i], data[i+1], data[i+2], data[i+3], data[i+4])
              for i in range(0, len(data), 5)]
    keyword_tokens = [t for t in tokens if t[3] == srv._TOKEN_TYPE_KEYWORD]
    assert len(keyword_tokens) >= 1
    # "my_command" keyword should appear after the line-0 'macro create' tokens
    # (delta_line > 0 means the token is on a new line relative to the previous token)
    line1_keyword_tokens = [t for t in keyword_tokens if t[0] > 0]
    assert len(line1_keyword_tokens) >= 1


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_comment_and_blank_no_tokens():
    """Comments and blank lines should not produce any semantic tokens."""
    srv._macro_registry = MacroRegistry()
    data = srv._compute_semantic_tokens(
        "! this is a comment\n\n",
        "file:///test.cmd",
    )
    assert data == []


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_no_schema_returns_empty():
    """If no schema is loaded, return empty."""
    srv._schema = None
    data = srv._compute_semantic_tokens("cdm wear model=.m\n", "file:///test.cmd")
    assert data == []


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_dot_path_assignment_no_tokens():
    """Dot-path property assignments should not produce tokens."""
    srv._macro_registry = MacroRegistry()
    data = srv._compute_semantic_tokens(
        '.model_1.spring_1.func = "vr(1,2)"\n',
        "file:///test.cmd",
    )
    assert data == []


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_control_flow_no_tokens():
    """Control flow statements should not produce tokens."""
    srv._macro_registry = MacroRegistry()
    data = srv._compute_semantic_tokens(
        "if condition(1)\nend\n",
        "file:///test.cmd",
    )
    assert data == []


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_abbreviated_macro_not_highlighted():
    """An abbreviated macro command should NOT produce semantic tokens.

    MacroRegistry uses exact matching, so 'cdm wea' should not match 'cdm wear'.
    """
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="cdm wear",
        parameters={"model": None},
        source_file="/fake/tool.mac",
        line=0,
    ))
    srv._macro_registry = registry
    data = srv._compute_semantic_tokens("cdm wea model=.m\n", "file:///test.cmd")
    assert data == []


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_multiple_macro_invocations():
    """Multiple macro invocations across lines should produce correct delta encoding."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="cdm wear", parameters={}, source_file="/fake/tool.mac", line=0,
    ))
    registry.register(MacroDefinition(
        command="cdm create", parameters={}, source_file="/fake/tool.mac", line=5,
    ))
    srv._macro_registry = registry

    text = "cdm wear model=.m\nmodel create model_name=m1\ncdm create part=.p\n"
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    tokens = [(data[i], data[i+1], data[i+2], data[i+3], data[i+4])
              for i in range(0, len(data), 5)]
    # Line 0: "cdm" keyword, "wear" keyword, "model" parameter
    # Line 1: built-in "model create" — now also emits tokens (model, create, model_name)
    # Line 2: "cdm" keyword, "create" keyword, "part" parameter
    keyword_tokens = [t for t in tokens if t[3] == srv._TOKEN_TYPE_KEYWORD]
    assert len(keyword_tokens) == 6  # cdm, wear, model, create, cdm, create
    parameter_tokens = [t for t in tokens if t[3] == srv._TOKEN_TYPE_PARAMETER]
    assert len(parameter_tokens) == 3  # model, model_name, part


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_continuation_line_macro():
    """A macro invocation spanning continuation lines should have correct positions."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="cdm wear", parameters={}, source_file="/fake/tool.mac", line=0,
    ))
    srv._macro_registry = registry

    text = "cdm &\n  wear model=.model\n"
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    assert len(data) > 0
    tokens = [(data[i], data[i+1], data[i+2], data[i+3], data[i+4])
              for i in range(0, len(data), 5)]
    keyword_tokens = [t for t in tokens if t[3] == srv._TOKEN_TYPE_KEYWORD]
    assert len(keyword_tokens) == 2
    # "cdm" at line 0, col 0
    assert keyword_tokens[0][:3] == (0, 0, 3)
    # "wear" at line 1, col 2
    assert keyword_tokens[1][:3] == (1, 2, 4)


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_mixed_builtin_and_macro():
    """A file with both a built-in command and a macro invocation should emit
    tokens for both with correct delta encoding."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="cdm wear", parameters={"model": None}, source_file="/fake/tool.mac", line=0,
    ))
    srv._macro_registry = registry

    text = "model create model_name=m1\ncdm wear model=.model\n"
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    tokens = [(data[i], data[i+1], data[i+2], data[i+3], data[i+4])
              for i in range(0, len(data), 5)]
    keyword_tokens = [t for t in tokens if t[3] == srv._TOKEN_TYPE_KEYWORD]
    parameter_tokens = [t for t in tokens if t[3] == srv._TOKEN_TYPE_PARAMETER]
    # Line 0: "model" keyword, "create" keyword, "model_name" parameter
    # Line 1: "cdm" keyword, "wear" keyword, "model" parameter
    assert len(keyword_tokens) == 4
    assert len(parameter_tokens) == 2
    # "cdm" on line 1 should have delta_line=1 from the last token on line 0
    cdm_token = next(t for t in tokens if t[3] == srv._TOKEN_TYPE_KEYWORD and t[2] == 3)
    assert cdm_token[0] == 1  # delta_line from previous token on line 0


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_quoted_command_emits_tokens():
    """Quoted command statements should get semantic tokens at their real positions."""
    text = (
        '"marker create marker_name=.model.m1 &",  &\n'
        '"   location=0,0,0"\n'
    )
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    tokens = [(data[i], data[i + 1], data[i + 2], data[i + 3], data[i + 4])
              for i in range(0, len(data), 5)]
    assert tokens == [
        (0, 1, 6, srv._TOKEN_TYPE_KEYWORD, 0),    # "marker" (after opening quote)
        (0, 7, 6, srv._TOKEN_TYPE_KEYWORD, 0),    # "create"
        (0, 7, 11, srv._TOKEN_TYPE_PARAMETER, 0),  # "marker_name"
        (1, 4, 8, srv._TOKEN_TYPE_PARAMETER, 0),   # "location"
    ]


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_quoted_workspace_macro_emits_tokens():
    """A workspace macro invocation wrapped in quoted command lines emits tokens."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="cdm wear",
        parameters={"part": None},
        source_file="/fake/wear.mac",
        line=0,
    ))
    srv._macro_registry = registry

    text = '"cdm wear &",  &\n"   part=p1"\n'
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    tokens = [(data[i], data[i + 1], data[i + 2], data[i + 3], data[i + 4])
              for i in range(0, len(data), 5)]
    assert tokens == [
        (0, 1, 3, srv._TOKEN_TYPE_KEYWORD, 0),    # "cdm"
        (0, 4, 4, srv._TOKEN_TYPE_KEYWORD, 0),    # "wear"
        (1, 4, 4, srv._TOKEN_TYPE_PARAMETER, 0),  # "part"
    ]


def _decode_semantic_tokens(data):
    out = []
    line = 0
    col = 0
    for i in range(0, len(data), 5):
        dl, dc, length, token_type, mods = data[i:i + 5]
        line += dl
        col = dc if dl else col + dc
        out.append((line, col, length, token_type))
    return out


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_embedded_command_array():
    """Commands inside interface push_button commands= receive semantic tokens."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="vd ui warning_model_change",
        parameters={},
        source_file="/fake/ui.mac",
        line=0,
    ))
    srv._macro_registry = registry

    text = (
        'interface push_button modify &\n'
        '    push_button_name=.m.button &\n'
        '    commands = "!", &\n'
        '    "vd ui warning_model_change", &\n'
        '    "acar files assembly switch assembly=$o_vehicle type=test", &\n'
        '    "if condition=(!gui_upd_assytestrig_omenu(". &\n'
    )
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    tokens = _decode_semantic_tokens(data)
    keyword_starts = {(line, col): length for line, col, length, tt in tokens
                      if tt == srv._TOKEN_TYPE_KEYWORD}
    # Embedded macro "vd ui warning_model_change" at line 3, inside quotes.
    assert keyword_starts.get((3, 5)) == 2
    assert keyword_starts.get((3, 8)) == 2
    assert keyword_starts.get((3, 11)) == 20
    # Embedded product command "acar files assembly switch" at line 4.
    assert keyword_starts.get((4, 5)) == 4
    assert keyword_starts.get((4, 25)) == 6
    # Argument tokens for embedded command.
    param_starts = {(line, col): length for line, col, length, tt in tokens
                    if tt == srv._TOKEN_TYPE_PARAMETER}
    assert param_starts.get((4, 32)) == 8  # assembly


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_expression_macro_hover_and_semantic_token():
    """A macro call inside if condition=(!macro(...)) is resolved and tokenized."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="gui_upd_assytestrig_omenu",
        parameters={},
        source_file="/fake/rig.mac",
        line=0,
        description="Update the test rig menu",
    ))
    srv._macro_registry = registry
    text = (
        'interface push_button modify &\n'
        '    commands = "!", &\n'
        '    "if condition=(!gui_upd_assytestrig_omenu(", &\n'
        '      ".vd.full_vehicle.o_vehicle,", &\n'
        '      "\'__MDI_SDI_TESTRIG\'))", &\n'
        '    "end"\n'
    )
    # Single-quoted element '__MDI_SDI_TESTRIG' is inside the same inner line?
    # Use a simpler single-line if for exact hover/token columns.
    text = 'interface push_button modify commands = "if condition=(!gui_upd_assytestrig_omenu(...))"\n'
    line = 0
    cursor = text.index("gui_upd_assytestrig_omenu") + 3
    result = srv._expression_macro_hover(text, line, cursor)
    assert result is not None
    origin, key, macro_def, span = result
    assert origin == "registry"
    assert key == "gui_upd_assytestrig_omenu"
    assert macro_def.description == "Update the test rig menu"
    assert span == (0, text.index("gui_upd_assytestrig_omenu"), text.index("gui_upd_assytestrig_omenu") + 25)
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    tokens = _decode_semantic_tokens(data)
    assert (0, text.index("gui_upd_assytestrig_omenu"), 25, srv._TOKEN_TYPE_KEYWORD) in tokens


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_embedded_macro_command_lookup_and_argument_positions():
    """Hover lookup uses the embedded Statement, not the outer interface command."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="vd ui warning_model_change",
        parameters={"mode": MacroParameter(name="mode")},
        source_file="/fake/ui.mac",
        line=0,
    ))
    srv._macro_registry = registry
    text = (
        'interface push_button modify commands = "!", &\n'
        '    "vd ui warning_model_change mode=fast", &\n'
        '    "end"\n'
    )
    result = srv._get_command_key_at_position(text, 1, "file:///test.cmd", 9)
    assert result is not None
    origin, key, _, span = result
    assert origin == "registry"
    assert key == "vd ui warning_model_change"
    assert span == (1, 5, 7)  # vd token inside the opening quote

    # Child argument coordinates point at the original source columns.
    from adams_cmd_lsp.parser import parse, find_embedded_statement_at
    stmts = parse(text)
    embedded, child = find_embedded_statement_at(stmts, 1, 30)
    assert child.command_key == "vd ui warning_model_change"
    assert (child.arguments[0].name_line, child.arguments[0].name_column) == (1, 32)

    # Completion inside the array gets the embedded command context.
    completion_text = (
        'interface push_button modify commands = "!", &\n'
        '    "vd ui warning_model_change mode=", &\n'
        '    "end"\n'
    )
    cursor = completion_text.splitlines()[1].index('mode=') + len('mode=')
    ctx = srv._get_completion_context(completion_text, 1, cursor, "file:///test.cmd")
    assert ctx is not None
    assert ctx[0] == "value"
    assert ctx[1].name == "mode"
    assert ctx[2] == ""


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_macro_create_commands_not_embedded_semantic_tokens():
    """macro create commands= strings must not produce embedded command tokens."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="vd ui warning_model_change",
        parameters={},
        source_file="/fake/ui.mac",
        line=0,
    ))
    srv._macro_registry = registry
    text = (
        'macro create macro=.mdi.MyMacro &\n'
        '  commands= &\n'
        '     "vd ui warning_model_change", &\n'
        '     "undo end"\n'
    )
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    tokens = _decode_semantic_tokens(data)
    # No token may be emitted on the quoted string lines.
    assert [t for t in tokens if t[0] >= 2] == []
    # Only the outer macro/create keywords and commands argument remain.
    keyword_starts = {(line, col) for line, col, _len, tt in tokens
                      if tt == srv._TOKEN_TYPE_KEYWORD}
    assert (0, 0) in keyword_starts and (0, 6) in keyword_starts


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_compute_tokens_full_push_button_sample_embedded_keywords():
    """Full review sample highlights embedded commands and control-flow keywords."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="vd ui warning_model_change",
        parameters={},
        source_file="/fake/ui.mac",
        line=0,
    ))
    registry.register(MacroDefinition(
        command="gui_upd_assytestrig_omenu",
        parameters={},
        source_file="/fake/expr.mac",
        line=0,
    ))
    srv._macro_registry = registry
    text = (
        'interface push_button modify push_button = .vd.full_vehicle.b_switch commands = "!",  &\n'
        '    "vd tool check_exist assembly=\'$o_vehicle\'", &\n'
        '    "vd ui warning_model_change", &\n'
        '    "acar files assembly switch assembly=$o_vehicle testrig=.__MDI_SPMM_TESTRIG silent=yes alert=no ", &\n'
        '    "if condition=(!gui_upd_assytestrig_omenu(.vd.full_vehicle.o_vehicle, \'__MDI_SDI_TESTRIG\'))", &\n'
        '    "end", &\n'
        '    "if condition=(!gui_upd_assytestrig_omenu(.vd.full_vehicle.tc_main.c_spmm.o_vehicle_kc, \'__MDI_SPMM_TESTRIG\'))", &\n'
        '    "interface option execute option=.vd.full_vehicle.tc_main.c_spmm.o_vehicle_kc", &\n'
        '    "end"\n'
    )
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    tokens = _decode_semantic_tokens(data)
    keyword_starts = {(line, col) for line, col, _len, tt in tokens
                      if tt == srv._TOKEN_TYPE_KEYWORD}
    # "vd" of the registered macro at line 2 starts at column 5 (after quote).
    assert (2, 5) in keyword_starts
    # "acar" at line 3 is a real embedded product command keyword.
    assert (3, 5) in keyword_starts
    # Expression macros inside both "if condition=(...)" strings are scanned.
    assert (4, 20) in keyword_starts
    assert (6, 20) in keyword_starts
    # Placeholder "!" line has no embedded keyword token beyond the outer
    # interface command key/arguments on line 0.
    assert not any(line == 0 and col in (69, 70, 71) for line, col in keyword_starts)


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_expression_macro_token_in_ordinary_command_argument():
    """Expression macros are scanned outside control-flow statements too."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="gui_upd_assytestrig_omenu",
        parameters={},
        source_file="/fake/expr.mac",
        line=0,
    ))
    srv._macro_registry = registry
    text = "vd ui warning_model_change mode=(!gui_upd_assytestrig_omenu(.x))\n"
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    tokens = _decode_semantic_tokens(data)
    col = text.index("gui_upd_assytestrig_omenu")
    assert (0, col, len("gui_upd_assytestrig_omenu"), srv._TOKEN_TYPE_KEYWORD) in tokens


@pytest.mark.skipif(not _PYGLS_AVAILABLE, reason="pygls / lsprotocol not installed")
@pytest.mark.usefixtures("_setup_server")
def test_expression_macro_token_ignores_escaped_quote_literal():
    """Escaped \\' inside a literal must not suppress a later expression macro."""
    registry = MacroRegistry()
    registry.register(MacroDefinition(
        command="gui_upd_assytestrig_omenu",
        parameters={},
        source_file="/fake/expr.mac",
        line=0,
    ))
    srv._macro_registry = registry
    text = (
        "interface push_button modify commands = &\n"
        "    \"if condition=(name='it\\'s', other=!gui_upd_assytestrig_omenu(.x))\", &\n"
        "    \"end\"\n"
    )
    data = srv._compute_semantic_tokens(text, "file:///test.cmd")
    tokens = _decode_semantic_tokens(data)
    line_text = text.splitlines()[1]
    col = line_text.index("gui_upd_assytestrig_omenu")
    assert (1, col, len("gui_upd_assytestrig_omenu"), srv._TOKEN_TYPE_KEYWORD) in tokens
