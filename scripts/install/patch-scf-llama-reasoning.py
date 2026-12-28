#!/usr/bin/env python3
"""Apply SCF Ministral reasoning-boundary fixes to a pinned llama.cpp tree."""

from __future__ import annotations

import pathlib
import sys


root = pathlib.Path(sys.argv[1] if len(sys.argv) > 1 else "~/ai/llama.cpp").expanduser()
source_path = root / "common" / "chat.cpp"
test_path = root / "tests" / "test-chat.cpp"
server_context_path = root / "tools" / "server" / "server-context.cpp"
server_test_path = root / "tools" / "server" / "tests" / "unit" / "test_basic.py"

upstream_source = (
    '        auto reasoning = extract_reasoning ? p.optional("[THINK]" + '
    'p.reasoning(p.until("[/THINK]")) + "[/THINK]") : p.eps();'
)
eof_source = "\n".join(
    [
        "        auto reasoning = extract_reasoning",
        '            ? p.optional("[THINK]" + p.reasoning(p.until("[/THINK]"))',
        '                         + ("[/THINK]" | p.end()))',
        "            : p.eps();",
    ]
)
new_source = "\n".join(
    [
        '        auto reasoning_body = p.until("[/THINK]");',
        '        auto reasoning_end = p.literal("[/THINK]") | p.end();',
        "        if (has_tools && inputs.tool_choice != COMMON_CHAT_TOOL_CHOICE_NONE) {",
        '            reasoning_body = p.until_one_of({"[/THINK]", "[TOOL_CALLS]"});',
        '            reasoning_end = p.literal("[/THINK]")',
        '                          | p.peek(p.literal("[TOOL_CALLS]"))',
        "                          | p.end();",
        "        }",
        "",
        "        auto reasoning = extract_reasoning",
        '            ? p.optional("[THINK]" + p.reasoning(reasoning_body) + reasoning_end)',
        "            : p.eps();",
    ]
)

source = source_path.read_text(encoding="utf-8")
if new_source not in source:
    if eof_source in source:
        source = source.replace(eof_source, new_source, 1)
    elif upstream_source in source:
        source = source.replace(upstream_source, new_source, 1)
    else:
        raise SystemExit("expected Ministral reasoning parser expression was not found")
    source_path.write_text(source, encoding="utf-8")

anchor = """        // Test tool call
        test_peg_parser(tmpls.get(), [&](auto & t) {
            t.input = R\"([TOOL_CALLS]special_function[ARGS]{\"arg1\":1})\";
"""
regression = """        // Test reasoning truncated at the output-token boundary.
        test_peg_parser(tmpls.get(), [&](auto & t) {
            t.input = "[THINK]unfinished reasoning";
            t.params.reasoning_format = COMMON_REASONING_FORMAT_AUTO;

            t.expect.reasoning_content = "unfinished reasoning";
            t.expect.content = "";
        });

"""
tool_boundary_regression = """        // Test a tool call after an unterminated reasoning block.
        test_peg_parser(tmpls.get(), [&](auto & t) {
            t.input = "[THINK]I'm\\nthinking"
                      R"([TOOL_CALLS]special_function[ARGS]{\"arg1\":1})";
            t.params.reasoning_format = COMMON_REASONING_FORMAT_AUTO;
            t.params.tools = {special_function_tool};

            t.expect = message_assist_call_thoughts;
        });

"""
tests = test_path.read_text(encoding="utf-8")
if regression not in tests:
    if anchor not in tests:
        raise SystemExit("expected Ministral PEG parser test anchor was not found")
    tests = tests.replace(anchor, regression + anchor, 1)
if tool_boundary_regression not in tests:
    if anchor not in tests:
        raise SystemExit("expected Ministral PEG parser test anchor was not found")
    tests = tests.replace(anchor, tool_boundary_regression + anchor, 1)
test_path.write_text(tests, encoding="utf-8")

props_old = """        task_params tparams;
        tparams.sampling = params.sampling;
"""
props_new = """        task_params tparams;
        tparams.sampling = params.sampling;
        tparams.chat_parser_params.reasoning_format = meta->chat_params.reasoning_format;
"""
server_context = server_context_path.read_text(encoding="utf-8")
if props_new not in server_context:
    if props_old not in server_context:
        raise SystemExit("expected /props task-parameter initialization was not found")
    server_context = server_context.replace(props_old, props_new, 1)
    server_context_path.write_text(server_context, encoding="utf-8")

server_test_old = """def test_server_props():
    global server
    server.start()
"""
server_test_new = """def test_server_props():
    global server
    server.reasoning_format = "deepseek"
    server.start()
"""
server_assertion_anchor = '    assert default_val["params"]["seed"] == server.seed\n'
server_assertion = (
    '    assert default_val["params"]["reasoning_format"] == server.reasoning_format\n'
)
server_test = server_test_path.read_text(encoding="utf-8")
if server_test_new not in server_test:
    if server_test_old not in server_test:
        raise SystemExit("expected /props server test was not found")
    server_test = server_test.replace(server_test_old, server_test_new, 1)
if server_assertion not in server_test:
    if server_assertion_anchor not in server_test:
        raise SystemExit("expected /props assertion anchor was not found")
    server_test = server_test.replace(
        server_assertion_anchor,
        server_assertion_anchor + server_assertion,
        1,
    )
server_test_path.write_text(server_test, encoding="utf-8")

print("Applied SCF llama.cpp reasoning-boundary and /props introspection fixes.")
