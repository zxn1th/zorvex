import os
import stat
import shutil
import platform
import subprocess
import tempfile
from pathlib import Path
from datetime import datetime

from core.lazyimport import LazyModule, installed

send2trash = LazyModule("send2trash")
_SEND2TRASH = installed("send2trash")

from core import outcome
from core.undo import push_undo

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"

# Undo keeps a file's previous contents in memory so `write` can be reversed.
# Above this size it does not — a 200 MB log would sit in RAM for the rest of
# the session to protect an edit nobody is going to take back.
_UNDO_CONTENT_LIMIT = 1_000_000


def _undo_move(src: Path, dst: Path):
    """Reverse of a move: put it back where it came from."""
    def _fn():
        if not _is_safe_path(src) or not _is_safe_path(dst):
            return "The original path is no longer safe; nothing moved back."
        if not dst.exists():
            return f"'{dst.name}' is no longer there — nothing moved back."
        if src.exists() or src.is_symlink():
            return f"'{src.name}' now exists at the original location; nothing overwritten."
        src.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dst), str(src))
        return f"'{src.name}' is back in {src.parent.name}/."
    return _fn


def _undo_create(target: Path):
    """Reverse of a create: remove what we made — and only if we still made it.

    Deliberately refuses to touch a directory that has since been filled: the
    undo for 'create a folder' is not 'delete whatever ended up in it'."""
    def _fn():
        if not target.exists():
            return f"'{target.name}' is already gone."
        if target.is_dir():
            if any(target.iterdir()):
                return (f"'{target.name}' is not empty any more — "
                        f"leaving it alone rather than deleting your files.")
            target.rmdir()
        else:
            target.unlink()
        return f"Removed '{target.name}'."
    return _fn


def _atomic_write_bytes(target: Path, payload: bytes,
                        mode: int | None = None) -> None:
    """Replace a file atomically so a failed write never leaves it truncated."""
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".zorvex-tmp", dir=str(target.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            os.chmod(temp_path, mode)
        os.replace(temp_path, target)
    finally:
        try:
            temp_path.unlink(missing_ok=True)
        except OSError:
            pass


def _undo_write(target: Path, previous: bytes | None,
                mode: int | None = None, expected: bytes | None = None):
    """Reverse of a write: restore the old contents, or remove a file that did
    not exist before the write created it."""
    def _fn():
        if not _is_safe_path(target) or target.is_symlink():
            return f"'{target.name}' is no longer a safe file; nothing changed."
        if expected is not None and (not target.is_file() or target.read_bytes() != expected):
            return f"'{target.name}' changed after the action; leaving your newer contents alone."
        if previous is None:
            if target.exists():
                target.unlink()
                return f"Removed '{target.name}' — it did not exist before."
            return f"'{target.name}' is already gone."
        target.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(target, previous, mode)
        return f"Restored the previous contents of '{target.name}'."
    return _fn


def _copy_snapshot(target: Path):
    """Remember the exact copied tree so undo cannot remove later user edits."""
    entries = [target]
    if target.is_dir():
        entries.extend(target.rglob("*"))
    snapshot = {}
    for item in entries:
        if item.is_symlink():
            raise ValueError("Copied tree now contains a symbolic link")
        info = item.stat()
        snapshot[str(item.relative_to(target))] = (
            info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns)
    return snapshot


def _restore_from_trash(original: Path) -> str:
    """Best-effort undelete.

    delete_file uses send2trash, which is the right call: the file lands in the
    Recycle Bin / Trash where the person can also find it themselves. Getting it
    back out again is shell work and only reliable on Windows, where pywin32 is
    already a dependency. Everywhere else this says where the file is instead of
    pretending it failed — the file is not lost either way."""
    if _OS == "Windows":
        try:
            import win32com.client
            shell = win32com.client.Dispatch("Shell.Application")
            bin_folder = shell.NameSpace(10)      # ssfBITBUCKET
            for item in bin_folder.Items():
                if str(bin_folder.GetDetailsOf(item, 1)).strip().lower() == \
                        str(original.parent).strip().lower():
                    if str(item.Name).strip().lower() == original.name.strip().lower():
                        item.InvokeVerb("UNDELETE")
                        return f"'{original.name}' restored from the Recycle Bin."
        except Exception as e:
            print(f"[file] Recycle Bin restore failed: {e}")
    return (f"'{original.name}' is in the Recycle Bin — I could not pull it back "
            f"automatically, but it is there and can be restored by hand.")


_SAFE_ROOTS: list[Path] = [
    # Keep system and hidden home configuration outside model-driven file
    # access. Normal personal folders and the assistant's project workspace
    # are the supported roots; callers cannot add roots through tool arguments.
    *(Path.home() / name for name in
      ("Desktop", "Downloads", "Documents", "Pictures", "Music", "Videos")),
    Path(__file__).resolve().parent.parent / "projects",
]

def _is_safe_path(target: Path) -> bool:
    """Is the given path inside _SAFE_ROOTS? If not, reject the operation."""
    try:
        resolved = target.resolve()
        return any(
            resolved == root.resolve() or resolved.is_relative_to(root.resolve())
            for root in _SAFE_ROOTS
        )
    except Exception:
        return False

def _get_desktop() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_DESKTOP_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Desktop"

def _get_downloads() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_DOWNLOAD_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Downloads"

def _get_documents() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_DOCUMENTS_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Documents"

def _get_pictures() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_PICTURES_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Pictures"

def _get_music() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_MUSIC_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Music"

def _get_videos() -> Path:
    if _OS == "Linux":
        xdg = os.environ.get("XDG_VIDEOS_DIR", "")
        if xdg and Path(xdg).exists():
            return Path(xdg)
    return Path.home() / "Videos"


def _resolve_case_insensitive(path: Path) -> Path:
    """Match existing path components without regard to letter case.

    Missing tail components keep the spelling the user supplied, so this also
    works for create operations. Case-fold collisions fail clearly instead of
    selecting an arbitrary path on a case-sensitive volume.
    """
    path = path.expanduser()
    if path.is_absolute():
        current = Path(path.anchor)
        parts = path.parts[1:]
    else:
        current = Path.cwd()
        parts = path.parts

    for part in parts:
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent
            continue
        exact = current / part
        if exact.exists() or exact.is_symlink():
            current = exact
        elif current.is_dir():
            matches = [entry for entry in current.iterdir()
                       if entry.name.casefold() == part.casefold()]
            if len(matches) > 1:
                raise ValueError(
                    f"'{part}' matches more than one path on this volume; "
                    "use its exact capitalization"
                )
            current = matches[0] if matches else current / part
        else:
            current = current / part
    return current


def _resolve_path(raw: str) -> Path:
    shortcuts: dict[str, Path] = {
        "desktop":   _get_desktop(),
        "downloads": _get_downloads(),
        "documents": _get_documents(),
        "pictures":  _get_pictures(),
        "music":     _get_music(),
        "videos":    _get_videos(),
        "home":      Path.home(),
    }
    raw   = raw.strip().strip('"').strip("'")
    lower = raw.casefold()
    if lower in shortcuts:
        return _resolve_case_insensitive(shortcuts[lower])

    # "desktop/notes/a.md" and "desktop\notes\a.md" — a shortcut followed by a
    # sub-path.  Without this branch the whole string falls through to the
    # relative-path return below and is resolved against the process CWD instead
    # of the real Desktop: an "Access denied" when the project lives outside the
    # home directory, or — worse — a silent write into a stray "desktop" folder
    # inside the project when it lives inside it.
    head, sep, rest = raw.replace("\\", "/").partition("/")
    if sep and head.casefold() in shortcuts:
        rest = rest.strip("/")
        base = shortcuts[head.casefold()]
        return _resolve_case_insensitive(base / rest) if rest else _resolve_case_insensitive(base)

    return _resolve_case_insensitive(Path(raw))


def open_folder(path: str) -> str:
    """Open an existing folder in the platform's native file manager."""
    target = _resolve_path(path)
    if not target.exists():
        return outcome.failed("open_folder", "folder was not found", path=str(target))
    if not target.is_dir():
        return outcome.failed("open_folder", "the requested path is a file, not a folder", path=str(target))

    try:
        if _OS == "Darwin":
            result = subprocess.run(["open", str(target)], capture_output=True, timeout=10)
            if result.returncode != 0:
                detail = (result.stderr or b"").decode("utf-8", errors="replace").strip()
                raise RuntimeError(detail or "Finder did not accept the folder")
            opener = "Finder"
        elif _OS == "Windows":
            os.startfile(str(target))
            opener = "File Explorer"
        else:
            executable = shutil.which("xdg-open")
            if not executable:
                raise RuntimeError("xdg-open is not installed")
            subprocess.Popen([executable, str(target)], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            opener = "file manager"
    except Exception as exc:
        return outcome.failed("open_folder", f"could not open the folder: {exc}", path=str(target))

    return f"Folder open request accepted by {opener}: {target}"

def _format_size(b: int) -> str:
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        if b < 1024:
            return f"{b:.1f} {unit}"
        b /= 1024
    return f"{b:.1f} TB"

def _safe_trash(target: Path) -> str:

    if not _SEND2TRASH:
        return (
            "send2trash is not installed. "
            "Run: pip install send2trash — "
            "Permanent deletion is disabled for safety."
        )
    send2trash.send2trash(str(target))
    return f"Moved to Trash: {target.name}"


def list_files(path: str = "desktop", show_hidden: bool = False) -> str:
    try:
        target = _resolve_path(path)
        if not _is_safe_path(target):
            return outcome.failed("list_files", "The directory is outside the supported file locations")

        items = []
        for item in sorted(target.iterdir()):
            if not show_hidden and item.name.startswith("."):
                continue
            info = item.lstat()
            if stat.S_ISLNK(info.st_mode):
                items.append(f"🔗 {item.name} (symbolic link)")
            elif stat.S_ISDIR(info.st_mode):
                items.append(f"📁 {item.name}/")
            else:
                items.append(f"📄 {item.name} ({_format_size(info.st_size)})")

        receipt = outcome.done("list_files", verified=True, item_count=len(items),
                               hidden_included=show_hidden)
        scope = "items" if show_hidden else "visible items"
        listing = "\n".join([f"Contents of {target.name}/ ({len(items)} {scope})", *items])
        return receipt + "\n" + outcome.untrusted("directory_listing", listing)
    except PermissionError:
        return outcome.failed("list_files", "Permission denied while reading the directory")
    except NotADirectoryError:
        return outcome.failed("list_files", "The requested path is not a directory")
    except FileNotFoundError:
        return outcome.failed("list_files", "The directory or one of its entries could not be found")
    except (OSError, ValueError, RuntimeError) as exc:
        return (outcome.failed("list_files", "The directory listing could not be completed")
                + "\n" + outcome.untrusted("filesystem_error", str(exc)))


def create_file(path: str, name: str = "", content: str = "") -> str:
    # Creating a named file can replace one that already exists. Use the same
    # bounded byte snapshot and atomic replacement as write; otherwise create
    # was a second route around write's recovery and symlink protections.
    return write_file(path, name=name, content=content)


def create_folder(path: str, name: str = "") -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        already = target.exists()
        target.mkdir(parents=True, exist_ok=True)
        # Only offer to undo a folder we actually made. "mkdir -p" on something
        # that was already there is not a change, and undoing it would delete a
        # directory the user has had for years.
        if not already:
            push_undo(f"created folder {target.name}", _undo_create(target))
        return f"Folder created: {target.name}"
    except Exception as e:
        return f"Could not create folder: {e}"


def delete_file(path: str, name: str = "") -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Not found: {target.name}"

        # Safe-directory check — protect critical user folders
        protected = {
            _get_desktop(), _get_downloads(), _get_documents(),
            _get_pictures(), _get_music(), _get_videos(), Path.home(), *_SAFE_ROOTS
        }
        if target.resolve() in {p.resolve() for p in protected}:
            return f"Protected directory, cannot delete: {target.name}"

        original = target.resolve()
        result   = _safe_trash(target)
        if result.startswith("Moved to Trash"):
            push_undo(f"deleted {original.name}",
                      lambda p=original: _restore_from_trash(p))
        return result

    except PermissionError:
        return f"Permission denied: {path}"
    except Exception as e:
        return f"Could not delete: {e}"


def move_file(path: str, name: str = "", destination: str = "") -> str:
    try:
        base   = _resolve_path(path)
        src    = (base / name) if name else base
        dst    = _resolve_path(destination) if destination else None

        if not src.exists():
            return f"Source not found: {src.name}"
        if dst is None:
            return "No destination specified."
        if not _is_safe_path(src):
            return f"Access denied (source): {src}"
        if not _is_safe_path(dst):
            return f"Access denied (destination): {dst}"

        if dst.is_dir():
            dst = dst / src.name

        if not _is_safe_path(dst):
            return f"Access denied (destination): {dst}"
        if src.resolve() in {root.resolve() for root in _SAFE_ROOTS}:
            return f"Protected directory, cannot move: {src.name}"
        if dst.exists() or dst.is_symlink():
            return f"Destination already exists; nothing overwritten: {dst.name}"

        dst.parent.mkdir(parents=True, exist_ok=True)
        origin = src.resolve()
        shutil.move(str(src), str(dst))
        push_undo(f"moved {origin.name} to {dst.parent.name}/",
                  _undo_move(origin, dst.resolve()))
        return f"Moved: {src.name} → {dst.parent.name}/"

    except Exception as e:
        return f"Could not move: {e}"


def copy_file(path: str, name: str = "", destination: str = "") -> str:
    try:
        base = _resolve_path(path)
        src  = (base / name) if name else base
        dst  = _resolve_path(destination) if destination else None

        if not src.exists():
            return f"Source not found: {src.name}"
        if dst is None:
            return "No destination specified."
        if not _is_safe_path(src):
            return f"Access denied (source): {src}"
        if not _is_safe_path(dst):
            return f"Access denied (destination): {dst}"

        if dst.is_dir():
            dst = dst / src.name

        if not _is_safe_path(dst):
            return f"Access denied (destination): {dst}"
        if dst.exists() or dst.is_symlink():
            return f"Destination already exists; nothing overwritten: {dst.name}"
        if src.is_symlink() or (src.is_dir() and any(item.is_symlink() for item in src.rglob("*"))):
            return "Refusing to copy symbolic links; select the real files inside a supported folder."

        dst.parent.mkdir(parents=True, exist_ok=True)

        if src.is_dir():
            shutil.copytree(str(src), str(dst))
        else:
            shutil.copy2(str(src), str(dst))

        # The undo for a copy is deleting the copy — never the original.
        _copy = dst.resolve()
        copied_state = _copy_snapshot(_copy)
        def _undo_copy():
            if not _copy.exists():
                return f"The copy '{_copy.name}' is already gone."
            if not _is_safe_path(_copy) or _copy.is_symlink():
                return "The copy's path is no longer safe; nothing removed."
            if _copy_snapshot(_copy) != copied_state:
                return f"The copy '{_copy.name}' changed; leaving your newer files alone."
            if _copy.is_dir():
                shutil.rmtree(_copy)
            else:
                _copy.unlink()
            return f"Removed the copy in {_copy.parent.name}/."
        push_undo(f"copied {src.name} to {dst.parent.name}/", _undo_copy)

        return f"Copied: {src.name} → {dst.parent.name}/"

    except Exception as e:
        return f"Could not copy: {e}"


def rename_file(path: str, name: str = "", new_name: str = "") -> str:
    try:
        base     = _resolve_path(path)
        target   = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Not found: {target.name}"
        if not new_name:
            return "No new name provided."
        if new_name in (".", "..") or "/" in new_name or "\\" in new_name:
            return "New name must be a single file or folder name, without path separators."
        if target.resolve() in {root.resolve() for root in _SAFE_ROOTS}:
            return f"Protected directory, cannot rename: {target.name}"

        new_path = target.parent / new_name
        if not _is_safe_path(new_path):
            return f"Access denied: {new_path}"
        if new_path.exists() or new_path.is_symlink():
            return f"A file named '{new_name}' already exists here."

        old_path = target.resolve()
        target.rename(new_path)
        push_undo(f"renamed {old_path.name} to {new_name}",
                  _undo_move(old_path, new_path.resolve()))
        return f"Renamed: {target.name} → {new_name}"

    except Exception as e:
        return f"Could not rename: {e}"


def read_file(path: str, name: str = "", max_chars: int = 4000) -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"File not found: {target.name}"
        if not target.is_file():
            return f"Not a file: {target.name}"

        max_chars = max(1, min(int(max_chars), 32_000))
        with target.open("r", encoding="utf-8", errors="replace") as stream:
            content = stream.read(max_chars + 1)
        if len(content) > max_chars:
            content = content[:max_chars] + f"\n\n[Truncated after {max_chars} chars]"
        return content

    except Exception as e:
        return f"Could not read file: {e}"


def write_file(path: str, name: str = "", content: str = "",
               append: bool = False) -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        target.parent.mkdir(parents=True, exist_ok=True)

        # Refuse symlinks and special files. resolve() above also prevents a
        # parent symlink from escaping the allowed home directory.
        if target.is_symlink():
            return f"Refusing to write through a symbolic link: {target.name}"
        if target.exists() and not target.is_file():
            return f"Refusing to overwrite a non-regular file: {target.name}"

        # Snapshot before writing. None means "did not exist", which is a
        # different undo (delete it) from "existed and had this in it".
        previous_bytes: bytes | None = None
        previous_mode: int | None = None
        if target.exists():
            try:
                info = target.stat()
                if info.st_size > _UNDO_CONTENT_LIMIT:
                    return (f"Refusing to overwrite {target.name}: it is larger "
                            "than the safe undo limit, so I cannot preserve its contents.")
                previous_bytes = target.read_bytes()
                previous_bytes.decode("utf-8", errors="strict")
                previous_mode = stat.S_IMODE(info.st_mode)
            except (OSError, UnicodeError) as exc:
                return (f"Refusing to overwrite {target.name}: its original contents "
                        f"cannot be safely preserved ({type(exc).__name__}).")

        current = previous_bytes if previous_bytes is not None else b""
        new_content = content.encode("utf-8")
        payload = current + new_content if append else new_content
        _atomic_write_bytes(target, payload, previous_mode)

        action = "Appended to" if append else "Written to"
        push_undo(f"wrote to {target.name}",
                  _undo_write(target, previous_bytes, previous_mode, expected=payload))
        return f"{action}: {target.name}"
    except Exception as e:
        return f"Could not write file: {e}"


def find_files(name: str = "", extension: str = "",
               path: str = "desktop", max_results: int = 20) -> str:
    try:
        search_path = _resolve_path(path)
        if not _is_safe_path(search_path):
            return f"Access denied: {search_path}"
        if not search_path.exists():
            return f"Search path not found: {path}"

        results    = []
        dir_count  = 0
        max_dirs   = 500  # performance + safety limit

        for item in search_path.rglob("*"):
            if item.is_dir():
                dir_count += 1
                if dir_count > max_dirs:
                    break
                continue
            if not item.is_file():
                continue
            if extension and item.suffix.lower() != extension.lower():
                continue
            if name and name.lower() not in item.name.lower():
                continue
            size = _format_size(item.stat().st_size)
            results.append(f"📄 {item.name} ({size}) — {item.parent}")
            if len(results) >= max_results:
                break

        if not results:
            query = name or extension or "files"
            return f"No {query} found in {search_path.name}/"

        return f"Found {len(results)} file(s):\n" + "\n".join(results)

    except Exception as e:
        return f"Search error: {e}"


def get_largest_files(path: str = "downloads", count: int = 10) -> str:
    count = min(count, 50)  # maksimum 50
    try:
        search_path = _resolve_path(path)
        if not _is_safe_path(search_path):
            return f"Access denied: {search_path}"
        if not search_path.exists():
            return f"Path not found: {path}"

        files = []
        for item in search_path.rglob("*"):
            if item.is_file():
                try:
                    files.append((item.stat().st_size, item))
                except Exception:
                    continue

        files.sort(reverse=True)
        top = files[:count]

        if not top:
            return "No files found."

        lines = [f"Top {len(top)} largest files in {search_path.name}/:"]
        for size, f in top:
            lines.append(f"  {_format_size(size):>10}  {f.name}  ({f.parent})")

        return "\n".join(lines)

    except Exception as e:
        return f"Error: {e}"


def get_disk_usage(path: str = "home") -> str:
    try:
        target = _resolve_path(path)
        usage  = shutil.disk_usage(target)
        pct    = usage.used / usage.total * 100
        return (
            f"Disk usage ({target}):\n"
            f"  Total : {_format_size(usage.total)}\n"
            f"  Used  : {_format_size(usage.used)} ({pct:.1f}%)\n"
            f"  Free  : {_format_size(usage.free)}"
        )
    except Exception as e:
        return f"Could not get disk usage: {e}"


def organize_desktop() -> str:
    type_map = {
        "Images":    {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp", ".svg", ".ico", ".heic"},
        "Documents": {".pdf", ".doc", ".docx", ".txt", ".xls", ".xlsx",
                      ".ppt", ".pptx", ".csv", ".odt", ".ods", ".odp"},
        "Videos":    {".mp4", ".avi", ".mkv", ".mov", ".wmv", ".flv", ".webm", ".m4v"},
        "Music":     {".mp3", ".wav", ".flac", ".aac", ".ogg", ".wma", ".m4a"},
        "Archives":  {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz"},
        "Code":      {".py", ".js", ".ts", ".html", ".css", ".json", ".xml",
                      ".cpp", ".java", ".cs", ".go", ".rs", ".sh"},
    }

    desktop = _get_desktop()
    moved, skipped = [], []
    journal: list[tuple[Path, Path]] = []   # (where it was, where it went)

    try:
        for item in desktop.iterdir():
            # Leave folders, hidden files and organize-folders untouched
            if item.is_dir() or item.name.startswith("."):
                continue
            if item.name in {k for k in type_map}:
                continue

            ext        = item.suffix.lower()
            target_dir = desktop / "Others"
            for folder, exts in type_map.items():
                if ext in exts:
                    target_dir = desktop / folder
                    break

            target_dir.mkdir(exist_ok=True)
            new_path = target_dir / item.name

            if new_path.exists():
                skipped.append(item.name)
                continue

            origin = item.resolve()
            shutil.move(str(item), str(new_path))
            journal.append((origin, new_path.resolve()))
            moved.append(f"{item.name} → {target_dir.name}/")

        # One command, dozens of moves — so one undo that reverses all of them.
        # Without this, "organize my desktop" is the single least reversible
        # thing the assistant can do to a person's files, and it was completely
        # ungated.
        if journal:
            def _undo_organize(entries=tuple(journal)):
                restored = 0
                for origin, moved_to in entries:
                    try:
                        if moved_to.exists():
                            origin.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(moved_to), str(origin))
                            restored += 1
                    except Exception as e:
                        print(f"[file] undo organize: {moved_to.name}: {e}")
                # Clear away the folders we created, but only while they are
                # empty — anything the user put in since stays.
                for folder in {m.parent for _o, m in entries}:
                    try:
                        if folder.exists() and folder.is_dir() and not any(folder.iterdir()):
                            folder.rmdir()
                    except Exception:
                        pass
                return f"{restored} file(s) put back on the desktop."
            push_undo(f"organized the desktop ({len(journal)} files)", _undo_organize)

        result = f"Desktop organized: {len(moved)} files moved."
        if moved:
            preview = moved[:8]
            result += "\n" + "\n".join(preview)
            if len(moved) > 8:
                result += f"\n... and {len(moved) - 8} more."
        if skipped:
            result += f"\n{len(skipped)} file(s) skipped (name conflict)."
        return result

    except Exception as e:
        return f"Could not organize desktop: {e}"


def get_file_info(path: str, name: str = "") -> str:
    try:
        base   = _resolve_path(path)
        target = (base / name) if name else base
        if not _is_safe_path(target):
            return f"Access denied: {target}"
        if not target.exists():
            return f"Not found: {target.name}"

        stat = target.stat()
        info = {
            "Name":      target.name,
            "Type":      "Folder" if target.is_dir() else "File",
            "Size":      _format_size(stat.st_size),
            "Location":  str(target.parent),
            "Created":   datetime.fromtimestamp(stat.st_ctime).strftime("%Y-%m-%d %H:%M"),
            "Modified":  datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
            "Extension": target.suffix or "—",
        }
        return "\n".join(f"  {k}: {v}" for k, v in info.items())

    except Exception as e:
        return f"Could not get file info: {e}"

def file_controller(
    parameters: dict = None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    params = parameters or {}
    action = params.get("action", "").lower().strip()
    path   = params.get("path", "desktop")
    name   = params.get("name", "")

    if player:
        print(f"[File] {action} {name or path}")  # terminal, not the HUD

    try:
        if action == "list":
            return list_files(path)

        elif action == "open_folder":
            return open_folder(path)

        elif action == "create_file":
            return create_file(path, name=name, content=params.get("content", ""))

        elif action == "create_folder":
            return create_folder(path, name=name)

        elif action == "delete":
            return delete_file(path, name=name)

        elif action == "move":
            return move_file(path, name=name, destination=params.get("destination", ""))

        elif action == "copy":
            return copy_file(path, name=name, destination=params.get("destination", ""))

        elif action == "rename":
            return rename_file(path, name=name, new_name=params.get("new_name", ""))

        elif action == "read":
            return read_file(path, name=name)

        elif action == "write":
            return write_file(
                path, name=name,
                content=params.get("content", ""),
                append=params.get("append", False)
            )

        elif action == "find":
            return find_files(
                name=name or params.get("name", ""),
                extension=params.get("extension", ""),
                path=path,
                max_results=min(int(params.get("max_results", 20)), 50),
            )

        elif action == "largest":
            return get_largest_files(
                path=path,
                count=int(params.get("count", 10)),
            )

        elif action == "disk_usage":
            return get_disk_usage(path)

        elif action == "organize_desktop":
            return organize_desktop()

        elif action == "info":
            return get_file_info(path, name=name)

        else:
            return f"Unknown action: '{action}'"

    except Exception as e:
        return f"File controller error ({action}): {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "file_controller",
    "description": "Manages files inside Desktop, Downloads, Documents, Pictures, Music, Videos and Zorvex projects: list, create, trash, move, copy, rename, read, write, find, disk usage. Home configuration and system paths are outside the allowed roots. Existing path components match case-insensitively; ambiguous case collisions are reported instead of guessed. Move/copy never overwrite an existing destination.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "open_folder | list | create_file | create_folder | delete | move | copy | rename | read | write | find | largest | disk_usage | organize_desktop | info"
            },
            "path": {
                "type": "STRING",
                "description": "File/folder path in a supported root, or shortcut: desktop, downloads, documents, pictures, music, videos"
            },
            "destination": {
                "type": "STRING",
                "description": "Destination path for move/copy"
            },
            "new_name": {
                "type": "STRING",
                "description": "New name for rename"
            },
            "content": {
                "type": "STRING",
                "description": "Content for create_file/write"
            },
            "name": {
                "type": "STRING",
                "description": "File name to search for"
            },
            "extension": {
                "type": "STRING",
                "description": "File extension to search (e.g. .pdf)"
            },
            "count": {
                "type": "INTEGER",
                "description": "Number of results for largest"
            },
            "max_results": {
                "type": "INTEGER", "minimum": 1, "maximum": 50,
                "description": "Maximum matches returned by find"
            },
            "append": {
                "type": "BOOLEAN",
                "description": "Append to existing text for write instead of replacing it"
            }
        },
        "required": [
            "action"
        ]
    },
    "handler": file_controller,
}
