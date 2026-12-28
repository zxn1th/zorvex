import sys
import subprocess
import json
import re
import time
import os
import shlex
import shutil
import tempfile
import ntpath
from pathlib import Path


def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR         = get_base_dir()
API_CONFIG_PATH  = BASE_DIR / "config" / "api_keys.json"
PROJECTS_DIR     = Path.home() / "Desktop" / "ZorvexProjects"
MAX_FIX_ATTEMPTS = 5
MAX_PLAN_FILES = 50
MAX_FILE_BYTES = 512 * 1024
MAX_PROJECT_BYTES = 5 * 1024 * 1024
# Model choice, timeout and fallback ladder all live in core/gemini.py.
from core import gemini

MODEL_PLANNER    = gemini.SMART
MODEL_WRITER     = gemini.SMART

def _get_api_key() -> str:
    from memory.config_manager import get_gemini_key
    return get_gemini_key() or ""


def _get_model(model_name: str = gemini.SMART):
    """Planning and writing whole files — the reasoning tier, and a long
    deadline because the answer is a source file rather than a sentence."""
    class _W:
        def generate_content(self, contents):
            resp = gemini.call(contents, tier=model_name, timeout_ms=60000)
            if resp is None:
                raise RuntimeError("every Gemini model on the ladder failed")
            return resp

    return _W()


def _strip_fences(text: str) -> str:
    text = text.strip()
    text = re.sub(r"^```[a-zA-Z]*\r?\n?", "", text)
    text = re.sub(r"\r?\n?```\s*$", "", text)
    return text.strip()


def _project_parts(rel_path: str) -> tuple[str, ...]:
    if not isinstance(rel_path, str) or not rel_path or "\x00" in rel_path:
        raise ValueError("Project file path is empty or invalid")
    normalized = rel_path.replace("\\", "/")
    drive, _ = ntpath.splitdrive(normalized)
    if drive or normalized.startswith("/") or any(part == ".." for part in normalized.split("/")):
        raise ValueError(f"Project file path must be relative and contained: {rel_path!r}")
    parts = tuple(part for part in normalized.split("/") if part not in ("", "."))
    if not parts or any(":" in part for part in parts):
        raise ValueError(f"Project file path is invalid: {rel_path!r}")
    return parts


def _resolve_contained_path(project_dir: Path, rel_path: str) -> Path:
    """Resolve a model path below the project root and reject symlink hops."""
    parts = _project_parts(rel_path)
    raw_root = Path(project_dir).absolute()
    if raw_root.is_symlink():
        raise ValueError("Project staging root must not be a symlink")
    root = raw_root.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Project staging root is not a trusted directory")
    target = root.joinpath(*parts)
    cursor = root
    for part in parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise ValueError(f"Project path traverses a symlink: {rel_path!r}")
    resolved = target.resolve(strict=False)
    if resolved == root or not resolved.is_relative_to(root):
        raise ValueError(f"Project file path escapes the project root: {rel_path!r}")
    return resolved


def _validate_project_plan(plan: dict) -> dict:
    if not isinstance(plan, dict):
        raise ValueError("Planner output must be a JSON object")
    if set(plan) != {"project_name", "entry_point", "files", "run_command", "dependencies"}:
        raise ValueError("Planner output has missing or unknown fields")
    if not isinstance(plan.get("project_name"), str) or not 1 <= len(plan["project_name"]) <= 128:
        raise ValueError("Planner returned an invalid project name")
    if not isinstance(plan.get("entry_point"), str):
        raise ValueError("Planner returned an invalid entry point")
    if not isinstance(plan.get("files"), list) or not 1 <= len(plan["files"]) <= MAX_PLAN_FILES:
        raise ValueError(f"Planner must return between 1 and {MAX_PLAN_FILES} files")
    if not isinstance(plan.get("dependencies"), list) or len(plan["dependencies"]) > 50:
        raise ValueError("Planner returned an invalid dependencies list")
    if any(not isinstance(item, str) or not item.strip() or len(item) > 200
           for item in plan["dependencies"]):
        raise ValueError("Planner returned an invalid dependency")
    dependency_pattern = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9._,-]+\])?(?:\s*(?:==|!=|~=|>=|<=|>|<)\s*[A-Za-z0-9.*+!_-]+)?")
    if any(not dependency_pattern.fullmatch(item.strip()) for item in plan["dependencies"]):
        raise ValueError("Planner returned an unsupported dependency specifier")
    command = plan.get("run_command")
    if not isinstance(command, str) or not command.strip() or len(command) > 1024 or "\x00" in command:
        raise ValueError("Planner returned an invalid run command")
    paths = set()
    for item in plan["files"]:
        if not isinstance(item, dict):
            raise ValueError("Planner file entries must be objects")
        path = item.get("path")
        _project_parts(path)
        key = path.replace("\\", "/").casefold()
        if key in paths:
            raise ValueError("Planner returned duplicate file paths")
        paths.add(key)
        if not isinstance(item.get("description", ""), str) or len(item.get("description", "")) > 2000:
            raise ValueError("Planner returned an invalid file description")
        imports = item.get("imports", [])
        if not isinstance(imports, list) or len(imports) > MAX_PLAN_FILES or any(
                not isinstance(name, str) or len(name) > 200 for name in imports):
            raise ValueError("Planner returned an invalid imports list")
    entry = plan["entry_point"].replace("\\", "/").casefold()
    if entry not in paths:
        raise ValueError("Planner entry point is missing from its file list")
    return plan


def _safe_write_text(target: Path, code: str, remaining_bytes: int = MAX_FILE_BYTES) -> int:
    payload = code.encode("utf-8")
    if len(payload) > MAX_FILE_BYTES or len(payload) > remaining_bytes:
        raise ValueError("Generated project exceeds its per-file or total size limit")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Recheck after creating parent directories, and refuse symlinked output.
    if target.is_symlink():
        raise ValueError("Refusing to write through a project symlink")
    temporary_fd, temporary_name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        if os.name == "posix":
            os.fchmod(temporary_fd, 0o600)
        with os.fdopen(temporary_fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, target)
    except BaseException:
        try:
            os.close(temporary_fd)
        except OSError:
            pass
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise
    return len(payload)


def _is_rate_limit(error: Exception) -> bool:
    msg = str(error).lower()
    return "429" in msg or "quota" in msg or "resource_exhausted" in msg


def _parse_traceback(output: str, project_files: list[str]) -> tuple[str | None, int | None]:

    pattern = re.compile(r'File ["\']([^"\']+\.py)["\'],\s+line\s+(\d+)', re.IGNORECASE)
    matches = pattern.findall(output)

    for raw_path, line_str in reversed(matches):
        raw_name = Path(raw_path).name
        for pf in project_files:
            if Path(pf).name == raw_name or pf == raw_path or raw_path.endswith(pf):
                return pf, int(line_str)

    return None, None


def _classify_error(output: str) -> str:

    low = output.lower()

    if any(x in low for x in ("no module named", "modulenotfounderror", "importerror")):
        return "dependency_error"

    if "syntaxerror" in low or "invalid syntax" in low:
        return "syntax_error"
    
    if "cannot import" in low or "importerror" in low:
        return "import_error"

    if any(x in low for x in (
        "traceback", "exception", "error:", "nameerror", "typeerror",
        "attributeerror", "valueerror", "keyerror", "indexerror",
        "zerodivisionerror", "filenotfounderror", "permissionerror",
    )):
        return "runtime_error"

    return "none"


def _has_error(output: str, run_command: str) -> bool:
    
    low = output.lower()

    if "timed out" in low:
        return False

    if not output.strip():
        return False

    error_type = _classify_error(output)
    return error_type != "none"

class RateLimitError(Exception):
    pass


def _plan_project(description: str, language: str) -> dict:
    model = _get_model(MODEL_PLANNER)

    prompt = f"""You are a senior software architect. Create a minimal, complete file plan for this project.

Language: {language}
Description: {description}

Return ONLY valid JSON — no markdown, no explanation:
{{
  "project_name": "snake_case_name",
  "entry_point": "main.py",
  "files": [
    {{
      "path": "main.py",
      "description": "Entry point — what it does and which modules it imports",
      "imports": ["utils.helpers", "core.engine"]
    }},
    {{
      "path": "utils/helpers.py",
      "description": "Helper utilities — what functions it exposes",
      "imports": []
    }}
  ],
  "run_command": "python main.py",
  "dependencies": ["requests"]
}}

Critical rules:
1. List files in DEPENDENCY ORDER — files with no imports come first, entry point comes last.
2. The "imports" field must list every other project module this file imports (dot-notation, e.g. "utils.helpers").
3. Keep it minimal — only files truly needed.
4. Entry point must be in the files list.
5. Use relative paths only (e.g. "utils/helpers.py", not absolute paths).
6. Standard library modules (os, sys, json, etc.) do NOT go in "dependencies".

JSON:"""

    try:
        response = model.generate_content(prompt)
        raw = _strip_fences(response.text)
        return _validate_project_plan(json.loads(raw))
    except json.JSONDecodeError as e:
        raise ValueError(f"Planner returned invalid JSON: {e}\nRaw: {response.text[:300]}")
    except Exception as e:
        if _is_rate_limit(e):
            raise RateLimitError(str(e))
        raise

def _write_file(
    file_info: dict,
    project_description: str,
    all_files: list[dict],
    language: str,
    project_dir: Path,
    already_written: dict[str, str],
    remaining_bytes: int = MAX_PROJECT_BYTES,
) -> str:
    model = _get_model(MODEL_WRITER)

    file_path = file_info["path"]
    file_desc = file_info.get("description", "")
    file_imports = file_info.get("imports", [])

    file_list = "\n".join(
        f"  [{i+1}] {f['path']}: {f.get('description', '')}"
        for i, f in enumerate(all_files)
    )

    dependency_context = ""
    for dep_dotted in file_imports:
        dep_path = dep_dotted.replace(".", "/") + ".py"
        if dep_path in already_written:
            code_snippet = already_written[dep_path][:2000]
            dependency_context += f"\n\n--- {dep_path} (you must import from this) ---\n{code_snippet}"

    lang_rules = ""
    if language.lower() == "python":
        lang_rules = """
Python-specific rules:
- Use type hints for all function signatures.
- Add docstrings for all public functions and classes.
- Use if __name__ == "__main__": guard in the entry point.
- For relative imports within the project, use: from utils.helpers import foo  (match the project structure exactly).
- Do NOT use implicit relative imports (from . import ...) unless it's a proper package with __init__.py.
- If this is a package subdirectory, create __init__.py files where needed."""
    elif language.lower() in ("javascript", "typescript", "js", "ts"):
        lang_rules = """
JS/TS-specific rules:
- Use ES modules (import/export), not CommonJS (require).
- Add JSDoc comments for all exported functions.
- Handle promise rejections with try/catch in async functions."""

    prompt = f"""You are a senior {language} developer writing production-quality code for a real project.

Project goal: {project_description}

Complete project file structure (in dependency order):
{file_list}

{f"Dependencies this file must import from other project files:{dependency_context}" if dependency_context else ""}

Your task: Write the complete, working code for: {file_path}
Purpose of this file: {file_desc}
{f"This file imports from: {', '.join(file_imports)}" if file_imports else "This file has no project-internal imports."}

{lang_rules}

General rules:
- Output ONLY raw code. Absolutely no explanation, no markdown, no triple backticks.
- Write COMPLETE, RUNNABLE code — no placeholders, no "# TODO", no "pass" stubs.
- Every import must either be from the standard library, listed dependencies, or the project files shown above.
- Match import paths EXACTLY to the file paths in the project structure (e.g. if file is "utils/helpers.py", import as "from utils.helpers import ...").
- Use proper error handling (try/except) where I/O or network calls are made.
- The code must work correctly when the project entry point is run from the project root directory.

Code for {file_path}:"""

    try:
        response = model.generate_content(prompt)
        code = _strip_fences(response.text)

        full_path = _resolve_contained_path(project_dir, file_path)
        _safe_write_text(full_path, code, remaining_bytes)

        print(f"[DevAgent] ✅ Written: {file_path} ({len(code)} chars)")
        return code

    except Exception as e:
        if _is_rate_limit(e):
            raise RateLimitError(str(e))
        raise

def _install_dependencies(dependencies: list[str], project_dir: Path, cancellation=None) -> str:
    if not dependencies:
        return "No external dependencies."
    from core.sandbox import run as sandbox_run
    target = project_dir / ".zorvex_packages"
    target.mkdir(mode=0o700, exist_ok=True)
    if os.name == "posix":
        os.chmod(target, 0o700)
    print(f"[DevAgent] 📦 Installing into the project sandbox: {dependencies}")
    try:
        result = sandbox_run(
            [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
             "--no-input", "--target", str(target), *dependencies],
            capture_output=True, text=True, timeout=120, cwd=project_dir,
            cancellation=cancellation, sandboxed=True, allow_network=True,
            env={"PYTHONPATH": str(target)},
        )
        if result.returncode == 0:
            return f"Installed in the project environment: {', '.join(dependencies)}"
        return f"Install error: {result.stderr[:300]}"
    except subprocess.TimeoutExpired:
        return "Dependency install timed out (non-fatal)."
    except Exception as e:
        return f"Install error (non-fatal): {e}"

def _run_project(run_command: str, project_dir: Path, timeout: int = 30, cancellation=None) -> str:
    print(f"[DevAgent] 🚀 Running: {run_command}")
    try:
        from core.sandbox import run as sandbox_run
        parts = shlex.split(run_command, posix=(os.name != "nt"))
        if not parts:
            raise ValueError("Generated run command is empty")
        if parts[0].lower() == "python":
            parts[0] = sys.executable
        extra_env = {}
        packages = project_dir / ".zorvex_packages"
        if packages.is_dir():
            extra_env["PYTHONPATH"] = str(packages)
        result = sandbox_run(
            parts, capture_output=True, text=True, timeout=timeout, cwd=project_dir,
            cancellation=cancellation, sandboxed=True, env=extra_env,
        )

        stdout = result.stdout.strip()
        stderr = result.stderr.strip()

        combined_parts = []
        if stdout:
            combined_parts.append(f"STDOUT:\n{stdout}")
        if stderr:
            combined_parts.append(f"STDERR:\n{stderr}")

        return "\n\n".join(combined_parts) if combined_parts else "Ran with no output."

    except subprocess.TimeoutExpired:
        return f"Timed out after {timeout}s — long-running app (server/GUI) is likely working."
    except FileNotFoundError as e:
        return f"Command not found: {e}"
    except Exception as e:
        return f"Run error: {e}"

def _try_auto_install(error_output: str, project_dir: Path) -> bool:
    """Generated projects never install dependencies outside the reviewed gate."""
    return False

def _fix_files(
    error_output: str,
    project_description: str,
    all_files: list[dict],
    file_codes: dict[str, str],
    language: str,
    project_dir: Path,
    entry_point: str,
) -> dict[str, str]:

    model = _get_model(MODEL_PLANNER)

    error_file, error_line = _parse_traceback(error_output, list(file_codes.keys()))
    error_type = _classify_error(error_output)

    files_to_fix: list[str] = []

    if error_file:
        files_to_fix.append(error_file)
        if error_type == "import_error":
            for fi in all_files:
                if error_file.replace("/", ".").replace(".py", "") in fi.get("imports", []):
                    p = fi["path"]
                    if p not in files_to_fix:
                        files_to_fix.append(p)
    else:
        files_to_fix.append(entry_point)

    updated_codes: dict[str, str] = {}

    for fix_path in files_to_fix:
        current_code = file_codes.get(fix_path, "")

        other_ctx = ""
        for fp, code in file_codes.items():
            if fp != fix_path and code:
                snippet = code[:1500] + ("..." if len(code) > 1500 else "")
                other_ctx += f"\n--- {fp} ---\n{snippet}\n"

        line_hint = f"\nError appears to be near line {error_line} in this file." if (
            error_line and fix_path == error_file
        ) else ""

        prompt = f"""You are an expert {language} debugger. Fix the broken file below.

Project goal: {project_description}

All project files:
{chr(10).join(f"  - {f['path']}: {f.get('description', '')}" for f in all_files)}

Other files for context (read-only — fix only the target file):
{other_ctx[:3500]}

File to fix: {fix_path}{line_hint}
Error type: {error_type}

Error output:
{error_output[:2500]}

Current (broken) code:
{current_code}

Rules:
- Output ONLY the complete fixed code. No explanation, no markdown, no backticks.
- Fix ALL errors visible in the error output.
- Keep all existing correct logic — do not remove working features.
- Ensure import paths match the actual project file structure exactly.
- Do NOT introduce new bugs or remove error handling.

Fixed code for {fix_path}:"""

        try:
            response = model.generate_content(prompt)
            fixed = _strip_fences(response.text)
            full_path = _resolve_contained_path(project_dir, fix_path)
            total = sum(len(code.encode("utf-8")) for name, code in file_codes.items()
                        if name != fix_path) + len(fixed.encode("utf-8"))
            if total > MAX_PROJECT_BYTES:
                raise ValueError("Repaired project exceeds the 5 MiB size limit")
            _safe_write_text(full_path, fixed)

            updated_codes[fix_path] = fixed
            print(f"[DevAgent] 🔧 Fixed: {fix_path}")

        except Exception as e:
            if _is_rate_limit(e):
                raise RateLimitError(str(e))
            print(f"[DevAgent] ⚠️ Could not fix {fix_path}: {e}")

    return updated_codes

def _build_project(
    description: str,
    language: str,
    project_name: str,
    timeout: int,
    speak=None,
    player=None,
    authority=None,
) -> str:
    from core import outcome
    from core import confirm as confirm_gate

    def log(msg: str):
        print(f"[DevAgent] {msg}")
        if player:
            player.write_log(f"[DevAgent] {msg}")

    if authority is None:
        return outcome.failed("dev_agent", "owner authority is unavailable")
    try:
        authority.check(write=True, admin=True)
    except PermissionError:
        return outcome.failed("dev_agent", "owner session is no longer authorized")

    log("Planning project structure...")
    try:
        plan = _validate_project_plan(_plan_project(description, language))
    except RateLimitError:
        return outcome.failed("dev_agent", "planner rate limit reached")
    except (ValueError, TypeError) as exc:
        return outcome.failed("dev_agent", f"invalid project plan: {exc}")

    proposed_name = project_name or plan["project_name"]
    proj_name = re.sub(r"[^A-Za-z0-9_-]", "_", proposed_name).strip("._-")[:64]
    if not proj_name:
        proj_name = "zorvex_project"
    files = plan["files"]
    entry_point = plan["entry_point"]
    run_command = plan["run_command"]
    dependencies = plan["dependencies"]
    timeout = max(1, min(int(timeout), 300))

    try:
        home = Path.home().resolve(strict=True)
        requested_root = Path(os.path.abspath(PROJECTS_DIR.expanduser()))
        relative_root = requested_root.relative_to(home)
        cursor = home
        for part in relative_root.parts:
            cursor = cursor / part
            if cursor.is_symlink():
                raise ValueError("Project workspace contains a symlink")
        requested_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if requested_root.resolve(strict=True) != requested_root:
            raise ValueError("Project workspace did not resolve to its checked path")
        if os.name == "posix":
            os.chmod(requested_root, 0o700)
    except Exception as exc:
        return outcome.failed("dev_agent", f"project workspace is not safe: {exc}")

    # Never replace an existing user project. Pick an unused name before staging.
    candidate = requested_root / proj_name
    suffix = 2
    while candidate.exists() or candidate.is_symlink():
        candidate = requested_root / f"{proj_name}_{suffix}"
        suffix += 1
    project_dir = candidate
    staging = Path(tempfile.mkdtemp(prefix=f".zorvex_{proj_name}_", dir=requested_root))
    os.chmod(staging, 0o700)
    log(f"Project: {project_dir.name} | Files: {len(files)} | Entry: {entry_point}")

    file_codes: dict[str, str] = {}
    written_bytes = 0
    try:
        sorted_files = sorted(files, key=lambda item: len(item.get("imports", [])))
        for file_info in sorted_files:
            file_path = file_info["path"]
            authority.check(write=True, admin=True)
            log(f"Writing {file_path}...")
            code = _write_file(
                file_info=file_info,
                project_description=description,
                all_files=files,
                language=language,
                project_dir=staging,
                already_written=file_codes,
                remaining_bytes=MAX_PROJECT_BYTES - written_bytes,
            )
            written_bytes += len(code.encode("utf-8"))
            if written_bytes > MAX_PROJECT_BYTES:
                raise ValueError("Generated project exceeds the 5 MiB size limit")
            file_codes[file_path] = code
        if len(file_codes) != len(files) or entry_point not in file_codes:
            raise ValueError("Not every validated project file was generated")
        # Recheck all paths immediately before publishing the staged directory.
        for file_path in file_codes:
            target = _resolve_contained_path(staging, file_path)
            if not target.is_file() or target.is_symlink():
                raise ValueError(f"Generated file failed containment check: {file_path}")
        authority.check(write=True, admin=True)
        if project_dir.exists() or project_dir.is_symlink():
            raise FileExistsError("Project directory appeared before staging completed")
        os.replace(staging, project_dir)
        staging = None
    except Exception as exc:
        if staging is not None:
            import shutil
            shutil.rmtree(staging, ignore_errors=True)
        return outcome.failed("dev_agent", f"project staging failed: {exc}")

    def execute_after_approval():
        from core.sandbox import CancellationToken
        import threading
        cancellation = CancellationToken()
        stop_watcher = threading.Event()

        def watch_authority():
            while not stop_watcher.wait(0.1):
                try:
                    authority.check(write=True, admin=True)
                except PermissionError:
                    cancellation.cancel("owner authorization revoked")
                    return

        watcher = threading.Thread(target=watch_authority, daemon=True,
                                   name="dev-agent-authority-watch")
        watcher.start()
        try:
            return _execute_approved_project(cancellation)
        finally:
            stop_watcher.set()
            watcher.join(timeout=0.25)

    def _execute_approved_project(cancellation):
        authority.check(write=True, admin=True)
        install_result = _install_dependencies(dependencies, project_dir, cancellation)
        if dependencies and any(word in install_result.lower() for word in ("warning", "error", "timed out")):
            return outcome.failed("dev_agent", "dependency installation did not complete",
                                  project=project_dir, installation=install_result[:300])
        authority.check(write=True, admin=True)
        output = _run_project(run_command, project_dir, timeout, cancellation)
        authority.check(write=True, admin=True)
        if player:
            player.write_log(f"[DevAgent] Approved execution finished: {output[:500]}")
        return outcome.unverified("dev_agent", "generated code was run but its behavior was not independently verified",
                                  project=project_dir, command=run_command, output=output[:800])

    detail = (
        f"Project folder: {project_dir}\n"
        f"Files: {len(files)} ({written_bytes} bytes)\n"
        f"Dependencies to install: {', '.join(dependencies) if dependencies else 'none'}\n"
        f"Command to run: {run_command}\n"
        "Generated files are staged for review. Confirming will install the listed dependencies and execute the command."
    )
    result = confirm_gate.request(
        key=f"dev_agent_{project_dir.name}",
        title=f"Install dependencies and run generated project {project_dir.name}",
        detail=detail[:4000],
        run=execute_after_approval,
    )
    return f"status=staged project=\"{project_dir}\" files={len(files)} bytes={written_bytes} approval_required=true\n{result}"

def dev_agent(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
    speak=None,
    authority=None,
) -> str:
    p            = parameters or {}
    description  = p.get("description", "")
    language     = p.get("language", "python")
    project_name = p.get("project_name", "")
    if not isinstance(description, str) or not isinstance(language, str) or not isinstance(project_name, str):
        return "status=failed action=dev_agent reason=invalid_input"
    description, language, project_name = description.strip(), language.strip(), project_name.strip()
    try:
        timeout = int(p.get("timeout", 30))
    except (TypeError, ValueError):
        return "status=failed action=dev_agent reason=invalid_timeout"

    if not description:
        return "Please describe the project you want me to build, sir."

    return _build_project(
        description  = description,
        language     = language,
        project_name = project_name,
        timeout      = timeout,
        speak        = speak,
        player       = player,
        authority    = authority,
    )


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "dev_agent",
    "description": "Generates a bounded project into a new reviewable folder. Dependency installation and generated-code execution require a separate on-screen owner confirmation.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "description": {
                "type": "STRING",
                "description": "What the project should do"
            },
            "language": {
                "type": "STRING",
                "description": "Programming language (default: python)"
            },
            "project_name": {
                "type": "STRING",
                "description": "Optional project folder name"
            },
            "timeout": {
                "type": "INTEGER",
                "description": "Run timeout in seconds (default: 30)"
            }
        },
        "required": [
            "description"
        ]
    },
    "handler": dev_agent,
}
