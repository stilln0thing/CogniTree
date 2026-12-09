"""Security guardrail tests."""

import os

from python_backend.tools.security import check_python_ast, is_path_safe, sanitize_output


def test_relative_path_is_allowed(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORK_DIR", str(tmp_path))
    ok, resolved = is_path_safe("notes.txt")
    assert ok is True
    assert resolved == os.path.realpath(str(tmp_path / "notes.txt"))


def test_path_traversal_is_blocked(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORK_DIR", str(tmp_path))
    ok, msg = is_path_safe("../../etc/passwd")
    assert ok is False
    assert "escapes workspace jail" in msg


def test_absolute_outside_path_is_blocked(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORK_DIR", str(tmp_path))
    ok, _ = is_path_safe("/etc/passwd")
    assert ok is False


def test_symlink_escape_is_blocked(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    link = workspace / "link.txt"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError):
        return  # platform without symlink support
    monkeypatch.setenv("AGENT_WORK_DIR", str(workspace))
    ok, msg = is_path_safe("link.txt")
    assert ok is False


def test_ast_allows_safe_code():
    ok, _ = check_python_ast("result = sum([i * 2 for i in range(10)])\nprint(result)")
    assert ok is True


def test_ast_blocks_direct_forbidden_calls():
    for code in ("eval('1+1')", "exec('x=1')", "__import__('os')", "compile('1', '<s>', 'eval')"):
        ok, msg = check_python_ast(code)
        assert ok is False, code
        assert "Security Violation" in msg


def test_ast_blocks_attribute_calls():
    for code in ("import os\nos.system('rm -rf /')", "import os\nos.popen('ls')"):
        ok, msg = check_python_ast(code)
        assert ok is False, code
        assert "Security Violation" in msg


def test_ast_blocks_forbidden_modules():
    for code in ("import ctypes", "import subprocess", "from socket import socket", "import shutil"):
        ok, msg = check_python_ast(code)
        assert ok is False, code


def test_sanitize_output_redacts_secrets():
    raw = "key=sk-proj-1234567890abcdef1234567890abcdef token=ghp_" + "a" * 36
    clean = sanitize_output(raw)
    assert "sk-proj-" not in clean
    assert "ghp_" not in clean
    assert "REDACTED" in clean
