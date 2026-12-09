"""
security.py — Defense-in-depth security guardrails for CogniTree agent operations.

These checks are *guardrails*, not a hardened sandbox. They raise the cost of an
accidental or prompt-injected dangerous action; they do not make untrusted code
safe to run. See the README for the trust model.
"""

import ast
import os
import re
from typing import Optional, Tuple

from python_backend.logger import setup_logger

logger = setup_logger("cognitree.tools.security")


def _default_work_dir() -> str:
    """Resolve the workspace jail at call time so env changes are honoured."""
    try:
        from python_backend.config import workspace_dir

        return workspace_dir()
    except Exception:  # pragma: no cover - config import should always work
        return os.path.abspath(os.getenv("AGENT_WORK_DIR", "./workspace"))


# Kept for backwards compatibility with callers that imported the constant.
DEFAULT_WORK_DIR = os.path.abspath(os.getenv("AGENT_WORK_DIR", "./workspace"))


def is_path_safe(target_path: str, work_dir: Optional[str] = None) -> Tuple[bool, str]:
    """
    Confines all filesystem access strictly within ``work_dir``.

    Uses ``realpath`` so symlinks cannot be used to escape the jail, and rejects
    a curated list of sensitive system locations.
    """
    base_dir = os.path.realpath(os.path.abspath(work_dir or _default_work_dir()))

    try:
        if not os.path.isabs(target_path):
            full_path = os.path.realpath(os.path.join(base_dir, target_path))
        else:
            full_path = os.path.realpath(target_path)

        try:
            inside = os.path.commonpath([base_dir, full_path]) == base_dir
        except ValueError:
            # Different drives on Windows, etc.
            inside = False

        if not inside:
            logger.warning(
                "Security Path Jail Blocked: Target path '%s' escapes workspace base '%s'",
                target_path,
                base_dir,
            )
            return False, f"Access Denied: Path '{target_path}' escapes workspace jail '{base_dir}'."

        forbidden_substrings = [".ssh", ".aws", ".env", "etc/passwd", "windows\\system32", "/etc/"]
        lowered = full_path.lower()
        for forbidden in forbidden_substrings:
            if forbidden.lower() in lowered:
                logger.warning(
                    "Security Path Jail Blocked: System location '%s' detected in '%s'",
                    forbidden,
                    full_path,
                )
                return False, f"Access Denied: System location '{forbidden}' is restricted."

        logger.info("Path security check passed for target '%s' -> resolved '%s'", target_path, full_path)
        return True, full_path
    except Exception as exc:
        logger.error("Path resolution failed for '%s': %s", target_path, str(exc))
        return False, f"Invalid path resolution: {str(exc)}"


# Direct calls that are almost never appropriate for agent-generated snippets.
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "breakpoint", "input"}
# Attribute calls such as ``os.system(...)`` / ``subprocess.run(...)``.
FORBIDDEN_ATTRIBUTES = {
    "system", "popen", "execv", "execve", "execvp", "execvpe", "spawnl", "spawnle",
    "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp", "spawnvpe",
    "fork", "forkpty", "kill", "killpg", "rmtree", "unlink", "remove", "removedirs",
    "rmdir", "socket", "urlopen", "Popen", "check_output", "check_call",
}
# Modules that are either escape hatches or network/process primitives.
FORBIDDEN_MODULES = {
    "ctypes", "pty", "winreg", "subprocess", "socket", "shutil", "multiprocessing",
    "importlib", "builtins", "pickle", "marshal", "tempfile", "fcntl", "resource",
    "signal", "threading", "_thread",
}
FORBIDDEN_NAMES = {"__builtins__", "__loader__", "__spec__"}


def check_python_ast(code_str: str) -> Tuple[bool, str]:
    """
    Parses Python code into an AST to detect dangerous function calls or imports.

    Covers direct calls, attribute calls, and dotted/relative imports. Import
    aliases do not help: the AST still records the real attribute name.
    """
    try:
        tree = ast.parse(code_str)
    except SyntaxError as err:
        logger.warning("AST Inspection: Python Syntax Error in code block: %s", str(err))
        return False, f"Python Syntax Error: {err}"

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in FORBIDDEN_CALLS:
                logger.warning("AST Inspection Blocked: Detected forbidden function call '%s()'", func.id)
                return False, f"Security Violation: Forbidden call '{func.id}()' detected."
            if isinstance(func, ast.Attribute) and func.attr in FORBIDDEN_ATTRIBUTES:
                logger.warning("AST Inspection Blocked: Detected forbidden attribute call '.%s()'", func.attr)
                return False, f"Security Violation: Forbidden call '.{func.attr}()' detected."
        elif isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
            logger.warning("AST Inspection Blocked: Detected forbidden name '%s'", node.id)
            return False, f"Security Violation: Forbidden name '{node.id}' detected."
        elif isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root in FORBIDDEN_MODULES:
                    logger.warning("AST Inspection Blocked: Detected forbidden import '%s'", alias.name)
                    return False, f"Security Violation: Import of module '{alias.name}' is blocked."
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            root = module.split(".")[0]
            if root in FORBIDDEN_MODULES:
                logger.warning("AST Inspection Blocked: Detected forbidden import from module '%s'", module)
                return False, f"Security Violation: Import from module '{module}' is blocked."

    logger.info("AST static code inspection passed.")
    return True, "AST security check passed."


SECRET_PATTERNS = [
    (re.compile(r"sk-[a-zA-Z0-9_\-]{16,}", re.IGNORECASE), "[REDACTED_OPENAI_KEY]"),
    (re.compile(r"ghp_[a-zA-Z0-9]{36}", re.IGNORECASE), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"AKIA[0-9A-Z]{16}", re.IGNORECASE), "[REDACTED_AWS_KEY]"),
    (re.compile(r"-----BEGIN PRIVATE KEY-----[\s\S]+?-----END PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
]


def sanitize_output(text: str) -> str:
    """Redacts sensitive credentials and secret keys from tool output text."""
    if not isinstance(text, str):
        return text

    sanitized = text
    redaction_count = 0
    for pattern, replacement in SECRET_PATTERNS:
        sanitized, count = pattern.subn(replacement, sanitized)
        redaction_count += count

    if redaction_count > 0:
        logger.info("DLP Secret Masking: Redacted %d credential secret pattern(s) from output.", redaction_count)

    return sanitized
