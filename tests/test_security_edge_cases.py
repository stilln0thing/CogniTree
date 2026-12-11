"""Additional guardrail coverage beyond test_security.py.

Covers AST inspection corner cases (aliases, from-imports, syntax errors,
dunder names), path-jail resolutions that stay inside the jail, and the
full DLP pattern set including the private-key block regression test.
"""

import os

from python_backend.tools.security import check_python_ast, is_path_safe, sanitize_output


# --- AST static analysis ---------------------------------------------------

def test_ast_syntax_error_is_rejected_not_raised():
    ok, msg = check_python_ast("def broken(:\n  pass")
    assert ok is False
    assert "Python Syntax Error" in msg


def test_ast_aliased_import_of_forbidden_module_is_blocked():
    ok, msg = check_python_ast("import subprocess as sp")
    assert ok is False
    assert "subprocess" in msg


def test_ast_from_import_of_forbidden_module_is_blocked():
    ok, msg = check_python_ast("from ctypes import CDLL")
    assert ok is False
    assert "ctypes" in msg


def test_ast_breakpoint_and_input_are_blocked():
    for code in ("breakpoint()", "input('query>')"):
        ok, msg = check_python_ast(code)
        assert ok is False, code
        assert "Security Violation" in msg


def test_ast_forbidden_dunder_name_is_blocked():
    ok, msg = check_python_ast("x = __builtins__")
    assert ok is False
    assert "__builtins__" in msg


def test_ast_safe_attribute_calls_pass():
    ok, _ = check_python_ast(
        "import os\n"
        "path = os.path.join('a', 'b')\n"
        "print(sorted([3, 1, 2]))"
    )
    assert ok is True


def test_ast_safe_comprehensions_and_lambdas_pass():
    ok, _ = check_python_ast(
        "f = lambda x: x * 2\n"
        "vals = [f(i) for i in range(10)]\n"
        "print(sum(vals))"
    )
    assert ok is True


# --- workspace path jail ---------------------------------------------------

def test_dotdot_that_resolves_inside_jail_is_allowed(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    monkeypatch.setenv("AGENT_WORK_DIR", str(tmp_path))
    ok, resolved = is_path_safe("sub/../notes.txt")
    assert ok is True
    assert resolved == os.path.realpath(str(tmp_path / "notes.txt"))


def test_deep_nested_path_inside_jail_is_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORK_DIR", str(tmp_path))
    ok, resolved = is_path_safe("a/b/c/d/notes.txt")
    assert ok is True
    assert resolved.startswith(os.path.realpath(str(tmp_path)) + os.sep)


def test_absolute_path_inside_jail_is_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORK_DIR", str(tmp_path))
    ok, _ = is_path_safe(str(tmp_path / "notes.txt"))
    assert ok is True


def test_explicit_work_dir_parameter_is_used(tmp_path):
    ok, resolved = is_path_safe("notes.txt", work_dir=str(tmp_path))
    assert ok is True
    assert resolved == os.path.realpath(str(tmp_path / "notes.txt"))


def test_dotssh_named_folder_inside_jail_is_still_blocked(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORK_DIR", str(tmp_path))
    ok, msg = is_path_safe("backup/.ssh/id_rsa")
    assert ok is False
    assert "restricted" in msg


def test_windows_system32_style_path_is_blocked(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORK_DIR", str(tmp_path))
    ok, _ = is_path_safe("C:\\Windows\\System32\\cmd.exe")
    assert ok is False


# --- DLP secret masking ----------------------------------------------------

def test_sanitize_output_redacts_aws_access_key():
    clean = sanitize_output("creds: AKIAIOSFODNN7EXAMPLE end")
    assert "AKIA" not in clean
    assert "REDACTED_AWS_KEY" in clean


def test_sanitize_output_redacts_private_key_block():
    raw = (
        "config notes before\n"
        "-----BEGIN PRIVATE KEY-----\n"
        "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCB\n"
        "-----END PRIVATE KEY-----\n"
        "trailing text"
    )
    clean = sanitize_output(raw)
    assert "MIIEvQ" not in clean
    assert "BEGIN PRIVATE KEY" not in clean
    assert "REDACTED_PRIVATE_KEY" in clean
    # Text outside the key block is untouched.
    assert "config notes before" in clean
    assert "trailing text" in clean


def test_sanitize_output_leaves_clean_text_untouched():
    text = "perfectly ordinary tool output with no secrets inside"
    assert sanitize_output(text) == text


def test_sanitize_output_passthrough_non_string():
    assert sanitize_output(1234) == 1234
