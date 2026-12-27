const vscode = require("vscode");
const { strip_argument_pairs } = require("./cmd_completion_provider.ts.js");

// A physical line wrapped as one double-quoted command chunk, optionally
// followed by a comma left over after removing the outer continuation '&'.
const QUOTED_SEGMENT_RE = /^([ \t]*)(")((?:\\.|[^"\\])*)(")[ \t]*,?[ \t]*$/;

/**
 * Return the index of the first real Adams comment `!`, or line.length.
 * `!` inside parentheses is logical NOT (or `!=`), never a comment, and
 * quotes/escapes are respected — matching parser.py::_find_comment_start.
 * @param {string} line
 * @returns {number}
 */
function find_comment_start(line) {
    let in_double = false;
    let in_single = false;
    let paren_depth = 0;
    let i = 0;
    while (i < line.length) {
        const ch = line[i];
        if (ch === "\\" && i + 1 < line.length) {
            const next_ch = line[i + 1];
            if ((in_double && next_ch === '"') || (in_single && next_ch === "'")) {
                i += 2;
                continue;
            }
        }
        if (ch === '"' && !in_single) {
            in_double = !in_double;
        } else if (ch === "'" && !in_double) {
            in_single = !in_single;
        } else if (!in_double && !in_single) {
            if (ch === "(") {
                paren_depth++;
            } else if (ch === ")" && paren_depth > 0) {
                paren_depth--;
            } else if (ch === "!" && paren_depth === 0) {
                return i;
            }
        }
        i++;
    }
    return line.length;
}

/** Strip an inline Adams ! comment and a trailing outer continuation '&'. */
function strip_comment_and_outer_continuation(text) {
    const comment_start = find_comment_start(text);
    return text
        .slice(0, comment_start)
        .replace(/&[ \t]*$/, "")
        .trimEnd();
}

/**
 * Unwrap one double-quoted command chunk. Returns null when the line is not a
 * single quoted segment. Leading/trailing whitespace inside the quotes and a
 * trailing in-quote continuation '&' are removed, matching the LSP parser.
 * @param {string} text
 * @returns {string|null}
 */
function unwrap_quoted_segment(text) {
    const m = text.match(QUOTED_SEGMENT_RE);
    if (!m) return null;
    let inner = m[3].trim();
    if (!inner) return "";
    if (inner.endsWith("&")) inner = inner.slice(0, -1).replace(/[ \t]+$/, "");
    return inner;
}

/**
 * Walks backward through & continuation lines and returns the FULL current line
 * joined with any preceding continuation lines. Unlike get_full_command_context,
 * this includes the entire current line (not truncated at the cursor position) so
 * that the first keyword of a multi-word command is always visible in the context.
 * Inline Adams ! comments are stripped from each line before joining. Quoted
 * command statements (each physical line wrapped in double quotes, e.g.
 * `"marker create &", &`) are unwrapped so the quotes/continuation scaffolding
 * does not hide the command key.
 * @param {object} document
 * @param {object} position
 * @returns {string}
 */
function get_full_command_text(document, position) {
    const current_part = strip_comment_and_outer_continuation(
        document.lineAt(position.line).text,
    );
    const current_unwrapped = unwrap_quoted_segment(current_part);

    // If the current line is a quoted command chunk, isolate the contiguous
    // quoted continuation block around it.  Do not let an unrelated unquoted
    // "&" line above (or a leading scaffold line) poison the command text.
    if (current_unwrapped !== null) {
        const quoted_lines = [document.lineAt(position.line).text];
        let line_no = position.line - 1;
        while (line_no >= 0) {
            const prev_text = document.lineAt(line_no).text;
            if (!/&[ \t]*(?:!.*)?$/.test(prev_text.trimEnd())) break;
            const prev_part = strip_comment_and_outer_continuation(prev_text);
            if (unwrap_quoted_segment(prev_part) === null) break;
            quoted_lines.unshift(prev_text);
            line_no--;
        }
        return quoted_lines
            .map((raw) =>
                unwrap_quoted_segment(
                    strip_comment_and_outer_continuation(raw),
                ),
            )
            .filter((part) => part !== null)
            .join(" ");
    }

    const raw_lines = [document.lineAt(position.line).text];
    let line_no = position.line - 1;
    while (line_no >= 0) {
        const prev_text = document.lineAt(line_no).text;
        if (/&[ \t]*(?:!.*)?$/.test(prev_text.trimEnd())) {
            raw_lines.unshift(prev_text);
            line_no--;
        } else {
            break;
        }
    }

    const first_part = strip_comment_and_outer_continuation(raw_lines[0]);
    const first_unwrapped = unwrap_quoted_segment(first_part);
    const is_quoted_command =
        first_unwrapped !== null && /^[A-Za-z_]/.test(first_unwrapped);

    const parts = raw_lines.map((raw) => {
        const part = strip_comment_and_outer_continuation(raw);
        if (is_quoted_command) {
            const unwrapped = unwrap_quoted_segment(part);
            if (unwrapped !== null) return unwrapped;
        }
        return part;
    });
    return parts.join(" ");
}

/**
 * Match a single token against a node's children, honouring min_prefix and
 * ambiguity rules. Port of Schema._match_token() from adams_cmd_lsp/schema.py.
 *
 * @param {string} token
 * @param {Object} children  — command_tree node.children
 * @returns {string|null}    canonical child name, or null on no-match / ambiguity
 */
function _match_token(token, children) {
    const t = token.toLowerCase();

    // Exact match takes priority
    for (const name of Object.keys(children)) {
        if (name.toLowerCase() === t) return name;
    }

    // Prefix match — must be unambiguous and at least min_prefix chars
    const matches = [];
    for (const [name, node_data] of Object.entries(children)) {
        const min_prefix = node_data.min_prefix !== undefined ? node_data.min_prefix : name.length;
        if (t.length >= min_prefix && name.toLowerCase().startsWith(t)) {
            matches.push(name);
        }
    }
    return matches.length === 1 ? matches[0] : null;
}

/**
 * Resolve a list of (possibly abbreviated) command tokens to a canonical key.
 * Port of Schema.resolve_command_key() from adams_cmd_lsp/schema.py.
 *
 * @param {string[]} tokens        — e.g. ["var", "set"]
 * @param {Object}   command_tree  — the "command_tree" object from command_schema.json
 * @param {Object}   commands      — the "commands" object from command_schema.json (for leaf check)
 * @returns {string|null}          canonical key (e.g. "variable set"), or null on failure
 */
function resolve_command_key(tokens, command_tree, commands) {
    let node = command_tree;
    const resolved = [];

    for (const token of tokens) {
        const children = node.children || {};
        if (Object.keys(children).length === 0) return null;

        const match = _match_token(token, children);
        if (match === null) return null;

        resolved.push(match);
        node = children[match];
    }

    const key = resolved.join(" ");
    return Object.prototype.hasOwnProperty.call(commands, key) ? key : null;
}

/**
 * @param {Map<string, string>} view_functions  function name → markdown doc
 * @param {Object} view_commands                structured.json (command key → arg[])
 * @param {Map<string, string>} command_docs    command key → markdown doc
 * @param {object|null} session                 per-session telemetry aggregator (telemetry_session.ts.js)
 * @param {Object|null} command_tree            command_schema.json "command_tree" (enables abbreviation)
 * @param {Object|null} schema_commands         command_schema.json "commands" (needed for leaf check)
 */
/**
 * Whether the quoted array element at position belongs to macro create commands=.
 * Strings in that array are macro source lines, not executable commands.
 */
function is_inside_macro_create_commands(document, position) {
    let start = position.line;
    while (start > 0 && /&[ \t]*(!.*)?$/.test(document.lineAt(start - 1).text)) {
        start--;
    }
    const parts = [];
    for (let n = start; n <= position.line; n++) {
        parts.push(document.lineAt(n).text.replace(/&[ \t]*(!.*)?$/, ""));
    }
    const statement_head = parts.join(" ");
    return /^\s*mac\w*\s+crea\w*\b/i.test(statement_head)
        && /\bcommands\s*=/i.test(statement_head);
}

function cmd_hover_provider(
    view_functions,
    view_commands = {},
    command_docs = new Map(),
    session = null,
    command_tree = null,
    schema_commands = null,
) {
    return {
        provideHover(document, position, token) {
            const range = document.getWordRangeAtPosition(position);
            if (!range) return undefined;

            // If the cursor is inside an inline Adams ! comment, no hover.
            // Use the same paren/quote-aware rule as the Python parser so a
            // logical NOT such as `!gui_upd_assytestrig_omenu(...)` is not
            // treated as the start of a comment.
            const raw_line = document.lineAt(position.line).text;
            // Strings inside macro create commands= are plain strings, not
            // commands; never attach command/function hover to them.
            if (unwrap_quoted_segment(strip_comment_and_outer_continuation(raw_line)) !== null
                && is_inside_macro_create_commands(document, position)) {
                return undefined;
            }
            const comment_pos = find_comment_start(raw_line);
            if (comment_pos < raw_line.length && range.start.character >= comment_pos) {
                return undefined;
            }

            const word = document.getText(range).toLowerCase();

            // Adams identifiers and command keywords never start with a digit,
            // so skip early to avoid counting spurious hover misses.
            if (/^\d/.test(word)) return undefined;

            // --- Command hover ---
            // Use the FULL current line (plus any & continuation lines before it) so
            // that hovering the first keyword of a multi-word command works correctly.
            const full_text = get_full_command_text(document, position);
            const command_context = strip_argument_pairs(full_text).toLowerCase();
            const context_words = command_context.trim().split(/\s+/).filter(Boolean);

            let matched_key = null;
            let matched_was_abbreviation = false;

            if (command_tree && schema_commands) {
                // --- Abbreviation-aware resolution via command_tree ---
                // Try progressively shorter token prefixes so we don't include
                // argument values that weren't fully stripped (defensive).
                for (let len = context_words.length; len >= 1; len--) {
                    const tokens = context_words.slice(0, len);
                    const key = resolve_command_key(tokens, command_tree, schema_commands);
                    if (key !== null) {
                        // Show hover when the hovered word is one of the abbreviated
                        // input tokens that produced this key (not a canonical key word
                        // check, which would false-positive on canonical prefixes).
                        if (tokens.includes(word)) {
                            matched_key = key;
                            const canonical_words = key.split(" ");
                            matched_was_abbreviation = tokens.some(
                                (t, i) =>
                                    canonical_words[i] !== undefined && t !== canonical_words[i],
                            );
                        }
                        break; // Stop at the longest resolved key regardless
                    }
                }
            } else {
                // --- Exact-match fallback (used in tests without schema) ---
                for (let len = context_words.length; len >= 1; len--) {
                    const candidate = context_words.slice(0, len).join(" ");
                    if (Object.prototype.hasOwnProperty.call(view_commands, candidate)) {
                        if (candidate.split(" ").some((kw) => kw === word)) {
                            matched_key = candidate;
                        }
                        break;
                    }
                }
            }

            if (matched_key !== null) {
                const doc_text = command_docs.get(matched_key);
                if (doc_text) {
                    if (session) {
                        session.increment("hover_hit_command");
                        if (matched_was_abbreviation) session.increment("hover_hit_abbreviation");
                        session.add_top("hover_hit_top", matched_key);
                    }
                    return new vscode.Hover(new vscode.MarkdownString(doc_text), range);
                }
                // Command recognised but no doc file yet — don't fall through to function hover.
                return undefined;
            }

            // --- Function hover (fallback) ---
            if (view_functions.has(word)) {
                const text = view_functions.get(word);
                if (session) {
                    session.increment("hover_hit_function");
                    session.add_top("hover_hit_top", word);
                }
                return new vscode.Hover(new vscode.MarkdownString(text), range);
            }

            if (session) {
                session.increment("hover_miss");
                session.add_top("hover_miss_top", word);
            }
            return undefined;
        },
    };
}
exports.cmd_hover_provider = cmd_hover_provider;
