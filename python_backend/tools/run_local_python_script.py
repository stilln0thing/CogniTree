"""
run_local_python_script.py — Subprocess Python execution tool with AST checks.

The snippet runs in a separate process, in an isolated interpreter (``-I``),
with the workspace as its working directory and a stripped-down environment so
API keys are not inherited accidentally. This is still not a security sandbox;
see ``security.py`` for the trust model.
"""

import os
import subprocess
import sys

from langchain_core.tools import tool

from python_backend.tools.security import _default_work_dir, check_python_ast, sanitize_output


def _safe_env() -> dict:
    """Return a minimal environment without secrets/tokens."""
    allow = {"PATH", "LANG", "LC_ALL", "PYTHONIOENCODING", "SYSTEMROOT"}
    env = {k: v for k, v in os.environ.items() if k in allow}
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


@tool
def run_local_python_script(code_str: str, timeout_seconds: int = 10) -> str:
    """
    Executes Python code in a safe subprocess after AST security inspection.
    """
    # Step 1: Pre-execution AST Security Inspection
    safe, msg = check_python_ast(code_str)
    if not safe:
        return f"AST Security Check Failed: {msg}"

    work_dir = _default_work_dir()
    os.makedirs(work_dir, exist_ok=True)

    # Step 2: Execute code in isolated subprocess
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-c", code_str],
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            cwd=work_dir,
            env=_safe_env(),
        )

        output = ""
        if proc.stdout:
            output += f"STDOUT:\n{proc.stdout}\n"
        if proc.stderr:
            output += f"STDERR:\n{proc.stderr}\n"
        if proc.returncode != 0:
            output += f"Process exited with code {proc.returncode}"

        return sanitize_output(output or "Script executed with no output.")

    except subprocess.TimeoutExpired:
        return f"Execution Error: Script timed out after {timeout_seconds} seconds."
    except Exception as exc:
        return f"Execution Error: {str(exc)}"
