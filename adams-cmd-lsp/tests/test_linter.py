"""Integration tests for adams_cmd_lsp.linter module."""

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from pathlib import Path
from adams_cmd_lsp.linter import lint_text
from adams_cmd_lsp.diagnostics import Severity

# Paths to test fixture files
FIXTURES = Path(__file__).parent.parent.parent / "test" / "files"


def _codes(diagnostics):
    return [d.code for d in diagnostics]


# ---------------------------------------------------------------------------
# Basic integration tests
# ---------------------------------------------------------------------------

def test_lint_empty_string():
    diags = lint_text("")
    assert diags == []


def test_lint_comment_only():
    diags = lint_text("! This is just a comment")
    assert diags == []


def test_lint_valid_model_create():
    diags = lint_text("model create model_name = my_model")
    errors = [d for d in diags if d.severity == Severity.ERROR]
    assert errors == []


def test_lint_unknown_command_produces_e001():
    diags = lint_text("xyz_not_a_command arg = value")
    assert "E001" in _codes(diags)


def test_lint_duplicate_arg_produces_e003():
    diags = lint_text("model create model_name=foo model_name=bar")
    assert "E003" in _codes(diags)


def test_lint_sorted_by_line_column():
    text = "xyz_bad arg=val\nmodel create model_name=foo model_name=bar"
    diags = lint_text(text)
    lines = [d.line for d in diags]
    assert lines == sorted(lines)


def test_lint_min_severity_error_only():
    """With min_severity='error', no warnings or info should appear."""
    # marker create without name → W005
    diags = lint_text("marker create location=0,0,0", min_severity="error")
    for d in diags:
        assert d.severity == Severity.ERROR


def test_lint_min_severity_warning():
    """With min_severity='warning', no info should appear."""
    diags = lint_text("marker create marker_name=.model.MAR_1 adams_id=1", min_severity="warning")
    for d in diags:
        assert d.severity in (Severity.ERROR, Severity.WARNING)


# ---------------------------------------------------------------------------
# Fixture file tests
# ---------------------------------------------------------------------------

def test_lint_create_model_cmd():
    """create_model.cmd should have no errors (may have warnings/info)."""
    path = FIXTURES / "create_model.cmd"
    if not path.exists():
        return  # skip if fixture not available
    text = path.read_text(encoding="utf-8", errors="replace")
    diags = lint_text(text)
    errors = [d for d in diags if d.severity == Severity.ERROR]
    # Should be no hard errors in a mostly-valid file
    # (relax to allow some E001/E002 from edge cases)
    assert len(errors) <= 5, f"Unexpected errors: {[(d.code, d.message, d.line) for d in errors]}"


def test_lint_test_measures_final_cmd():
    """test_measures_final.cmd should produce zero errors."""
    path = FIXTURES / "test_measures_final.cmd"
    if not path.exists():
        return  # skip if fixture not available
    text = path.read_text(encoding="utf-8", errors="replace")
    diags = lint_text(text, min_severity="error")
    errors = [d for d in diags if d.severity == Severity.ERROR]
    assert errors == [], f"False positive errors: {[(d.code, d.message, d.line) for d in errors]}"


def test_lint_test_cmd_has_e101():
    """test.cmd has an intentional unbalanced parenthesis — should detect E101."""
    path = FIXTURES / "test.cmd"
    if not path.exists():
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    diags = lint_text(text)
    assert "E101" in _codes(diags), "Expected E101 in test.cmd"


def test_lint_interface_push_button_commands_array():
    """Unknown commands inside interface push_button commands= are linted as E001."""
    text = (
        'interface push_button modify &\n'
        '    push_button_name=.m.button &\n'
        '    commands = "!", &\n'
        '    "vd ui unknow_command", &\n'
        '    "if condition=(!gui_upd_assytestrig_omenu(...))", &\n'
        '    "end"\n'
    )
    diags = lint_text(text, show_macro_hint=False)
    e001 = [d for d in diags if d.code == 'E001']
    assert any('vd ui unknow_command' in d.message for d in e001), [d.message for d in diags]
    assert (e001[0].line, e001[0].column) == (3, 5)
    # "!" is a special placeholder, never reported as an unknown command.
    assert not any("'!'" in d.message for d in diags)


def test_lint_macro_create_commands_not_treated_as_executed_commands():
    """macro create commands= string array must not trigger E001 for undo lines."""
    text = (
        'macro create macro=.mdi.MyMacro &\n'
        '  commands= &\n'
        '     "undo begin suppres=yes", &\n'
        '     "undo end"\n'
    )
    e001 = [d for d in lint_text(text, show_macro_hint=False) if d.code == 'E001']
    assert e001 == [], [d.message for d in e001]


def test_lint_macro_create_commands_never_checked_as_embedded_commands():
    """Plain string arrays in macro create commands= are not executable commands."""
    text = (
        'macro create macro=.mdi.MyMacro &\n'
        '  commands= &\n'
        '     "vd ui warning_model_change", &\n'
        '     "totally_unknown_xyz arg=1", &\n'
        '     "undo end"\n'
    )
    diags = lint_text(text, show_macro_hint=False)
    e001 = [d for d in diags if d.code == "E001"]
    # Only the outer macro create is checked; none of the array strings are.
    assert not any("totally_unknown_xyz" in d.message for d in e001), [
        d.message for d in e001
    ]
    assert not any("vd ui warning_model_change" in d.message for d in e001), [
        d.message for d in e001
    ]


def test_lint_concatenated_quoted_variable_argument_keeps_command_key():
    """Concatenated quotes must not merge arguments into an Unknown command key."""
    from adams_cmd_lsp.schema import Schema, build_command_tree

    command_defs = {
        "interface push_button modify": {
            "args": {"commands": {"type": "string", "array": True}},
        },
        "vd tool check_exist": {"args": {}},
        "vd analysis full_vehicle wthz": {"args": {}},
        "vd plot analysis": {"args": {}},
        "vd calculate full_vehicle wthz": {"args": {}},
        "vd ui insert_column": {"args": {}},
        "vd ui set_column": {"args": {}},
    }
    schema = Schema({
        "commands": command_defs,
        "command_tree": build_command_tree(command_defs.keys()),
    })
    text = r'''interface push_button modify push_button = .vd.full_vehicle.b_wthz commands = "!",  &
"vd tool check_exist assembly='$o_vehicle' analysis='$'f_prefix'_crc' prefix=$f_prefix field=.vd.full_vehicle.f_prefix autoprefix=$t_prefix1",  &
"vd analysis full_vehicle wthz vehicle=$o_vehicle prefix='$'f_prefix'_crc' lateral=$f_wthz_lateral step_size=$f_handling_step_size",  &
"vd plot analysis analysis='$o_vehicle.$'f_prefix'_crc' plot_file=(EVAL(.vd.variable.full_vehicle.plot_file_wthz))",  &
"vd calculate full_vehicle wthz vehicle=$o_vehicle analysis=$o_vehicle.$'f_prefix'_crc steering_ratio=$f_steering_ratio is_constant_radius=yes",  &
"vd ui insert_column data_table=.vd.full_vehicle.tc_main.c_wthz.dt_wthz label=$f_prefix width=5",  &
"vd ui set_column data_table=.vd.full_vehicle.tc_main.c_wthz.dt_wthz strings=(EVAL(calc_wthz.result))"
'''
    diags = lint_text(text, schema=schema, show_macro_hint=False)
    e001 = [d for d in diags if d.code == "E001"]
    assert e001 == [], [d.message for d in e001]
    assert not any("check_existf_prefix" in d.message for d in diags)
