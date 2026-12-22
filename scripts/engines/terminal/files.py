"""Safe local file operations with traversal/symlink blocking and atomic commits."""

from __future__ import annotations

import errno
import hashlib
import os
from pathlib import Path
import stat
import tempfile
from typing import Any

from . import DEFAULT_LIST_LIMIT, DEFAULT_READ_LIMIT, TIER_NAME, _err

_FILE_CHUNK_BYTES = 65_536
_MAX_READ_LIMIT = 1_000_000
_MAX_LIST_LIMIT = 10_000
_NO_LINK_ERRNOS = (errno.EPERM, errno.EOPNOTSUPP, errno.EXDEV, getattr(errno, "ENOTSUP", -1))


def _is_link_or_junction(path: Path) -> bool:
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction):
        try:
            return bool(is_junction())
        except OSError:
            return False
    return False


def _validate_safe_path(
    path: str | Path,
    *,
    base_dir: str | Path | None = None,
    allow_symlink: bool = False,
) -> tuple[Path | None, dict[str, Any] | None]:
    """Validate path against null bytes, traversal escapes, and symlinks."""
    raw_str = str(path)
    if "\x00" in raw_str:
        return None, _err("PATH_TRAVERSAL_BLOCKED", "Path contains null byte.")
    if raw_str == "":
        return None, _err("PATH_TRAVERSAL_BLOCKED", "Path must not be empty.")
    raw_path = Path(raw_str)

    if base_dir is not None:
        base_str = str(base_dir)
        if "\x00" in base_str:
            return None, _err("PATH_TRAVERSAL_BLOCKED", "base_dir contains null byte.")
        if base_str == "":
            return None, _err("PATH_TRAVERSAL_BLOCKED", "base_dir must not be empty.")
        base_path = Path(base_str)
        base_resolved = base_path.resolve(strict=False)

        if raw_path.is_absolute():
            rel: Path | None = None
            for anchor in (base_resolved, base_path):
                try:
                    rel = raw_path.relative_to(anchor)
                    break
                except ValueError:
                    continue
            if rel is None:
                return None, _err("PATH_TRAVERSAL_BLOCKED", f"Path '{raw_str}' escapes base_dir '{base_resolved}'.", path=raw_str)
            walk_parts = rel.parts
        else:
            walk_parts = raw_path.parts

        cur = base_resolved
        depth = 0
        for part in walk_parts:
            if part in ("", "."):
                continue
            if part == "..":
                depth -= 1
                if depth < 0:
                    return None, _err("PATH_TRAVERSAL_BLOCKED", f"Path '{raw_str}' traverses outside base_dir '{base_resolved}'.", path=raw_str)
                cur = cur.parent
                continue
            cur = cur / part
            depth += 1
            if not allow_symlink and _is_link_or_junction(cur):
                return None, _err("SYMLINK_BLOCKED", f"Symlink component blocked: '{cur}'.", path=raw_str)

        resolved = cur.resolve(strict=False)
        if not resolved.is_relative_to(base_resolved):
            return None, _err("PATH_TRAVERSAL_BLOCKED", f"Resolved path '{resolved}' escapes base_dir '{base_resolved}'.", path=raw_str)
        if not allow_symlink and resolved.parent != cur.parent.resolve(strict=False):
            return None, _err("SYMLINK_BLOCKED", f"Resolved parent differs for '{raw_str}'.", path=raw_str)
        if not allow_symlink and _is_link_or_junction(resolved):
            return None, _err("SYMLINK_BLOCKED", f"Symlink target blocked: '{resolved}'.", path=raw_str)
        return resolved, None

    # No base_dir specified: walk components from anchor/cwd and block symlinks.
    if raw_path.is_absolute():
        cur, walk_parts = Path(raw_path.anchor), raw_path.parts[1:]
    else:
        cur, walk_parts = Path.cwd().resolve(strict=False), raw_path.parts

    for part in walk_parts:
        if part in ("", "."):
            continue
        if part == "..":
            cur = cur.parent
            continue
        cur = cur / part
        if not allow_symlink and _is_link_or_junction(cur):
            return None, _err("SYMLINK_BLOCKED", f"Symlink component blocked: '{cur}'.", path=raw_str)

    resolved = cur.resolve(strict=False)
    if not allow_symlink and _is_link_or_junction(resolved):
        return None, _err("SYMLINK_BLOCKED", f"Symlink target blocked: '{resolved}'.", path=raw_str)
    if not allow_symlink and resolved.parent != cur.parent:
        check_cur = cur.parent
        while check_cur != check_cur.parent:
            if _is_link_or_junction(check_cur):
                return None, _err("SYMLINK_BLOCKED", f"Symlink parent component blocked: '{check_cur}'.", path=raw_str)
            check_cur = check_cur.parent
    return resolved, None


def _open_read_nofollow(path: Path) -> Any:
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    return os.fdopen(os.open(str(path), flags), "rb")


def _hash_file_nofollow(path: Path) -> tuple[str | None, int, dict[str, Any] | None]:
    hasher = hashlib.sha256()
    total = 0
    try:
        with _open_read_nofollow(path) as handle:
            while chunk := handle.read(_FILE_CHUNK_BYTES):
                hasher.update(chunk)
                total += len(chunk)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return None, 0, _err("SYMLINK_BLOCKED", f"Symlink target blocked: '{path}'.", path=str(path))
        if exc.errno == errno.ENOENT:
            return None, 0, _err("FILE_NOT_FOUND", f"File not found: '{path}'.", path=str(path))
        if exc.errno == errno.EISDIR:
            return None, 0, _err("NOT_A_FILE", f"Path is not a regular file: '{path}'.", path=str(path))
        return None, 0, _err("IO_ERROR", f"Failed to read '{path}': {exc}", path=str(path))
    return hasher.hexdigest(), total, None


def _overwrite_err(dst: Path) -> dict[str, Any]:
    return _err("FILE_EXISTS_OVERWRITE_REQUIRED", f"File already exists; pass overwrite=True to replace '{dst}'.", path=str(dst))


def _commit_temp_file(tmp_path: str, dst_path: Path, *, overwrite: bool) -> dict[str, Any] | None:
    """Commit temp file to ``dst_path`` atomically, honoring ``overwrite``."""
    if overwrite:
        os.replace(tmp_path, dst_path)
        return None
    try:
        os.link(tmp_path, dst_path)
    except FileExistsError:
        return _overwrite_err(dst_path)
    except OSError as exc:
        if exc.errno not in _NO_LINK_ERRNOS:
            raise
        if dst_path.exists() or _is_link_or_junction(dst_path):
            return _overwrite_err(dst_path)
        os.replace(tmp_path, dst_path)
        return None
    os.unlink(tmp_path)
    return None


def _stat_regular(path: Path, label: str = "File") -> tuple[os.stat_result | None, dict[str, Any] | None]:
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None, _err("FILE_NOT_FOUND", f"{label} not found: '{path}'.", path=str(path))
    except OSError as exc:
        return None, _err("IO_ERROR", f"Failed to stat '{path}': {exc}", path=str(path))
    if stat.S_ISLNK(st.st_mode):
        return None, _err("SYMLINK_BLOCKED", f"Symlink {label.lower()} blocked: '{path}'.", path=str(path))
    if not stat.S_ISREG(st.st_mode):
        return None, _err("NOT_A_FILE", f"{label} is not a regular file: '{path}'.", path=str(path))
    return st, None


def _check_src_dst(
    src: str, dst: str, *, base_dir: str | None, overwrite: bool,
) -> tuple[Path | None, Path | None, os.stat_result | None, bool, dict[str, Any] | None]:
    src_path, src_err = _validate_safe_path(src, base_dir=base_dir, allow_symlink=False)
    if src_err is not None or src_path is None:
        return None, None, None, False, src_err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid source path.")
    dst_path, dst_err = _validate_safe_path(dst, base_dir=base_dir, allow_symlink=False)
    if dst_err is not None or dst_path is None:
        return None, None, None, False, dst_err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid destination path.")
    st, st_err = _stat_regular(src_path, "Source file")
    if st_err is not None or st is None:
        return None, None, None, False, st_err
    if dst_path.exists() and dst_path.is_dir():
        return None, None, None, False, _err("IS_A_DIRECTORY", f"Destination is a directory: '{dst_path}'.", path=str(dst_path))
    overwritten = dst_path.exists()
    if overwritten and not overwrite:
        return None, None, None, False, _overwrite_err(dst_path)
    return src_path, dst_path, st, overwritten, None


def file_read(
    path: str, *, base_dir: str | None = None, offset: int = 0, limit: int = DEFAULT_READ_LIMIT, encoding: str = "utf-8",
) -> dict[str, Any]:
    """Read a text file with paging and SHA-256."""
    target, err = _validate_safe_path(path, base_dir=base_dir, allow_symlink=False)
    if err is not None or target is None:
        return err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid path.")
    _, st_err = _stat_regular(target, "File")
    if st_err is not None:
        return st_err

    safe_offset = max(0, int(offset))
    safe_limit = max(0, min(int(limit), _MAX_READ_LIMIT))
    sha256_hex, size_bytes, hash_err = _hash_file_nofollow(target)
    if hash_err is not None or sha256_hex is None:
        return hash_err or _err("IO_ERROR", f"Failed to hash '{target}'.", path=str(target))

    chunks: list[str] = []
    collected = total_chars = 0
    try:
        with _open_read_nofollow(target) as raw_handle:
            with open(raw_handle.fileno(), "r", encoding=encoding, closefd=False) as text_handle:
                while block := text_handle.read(_FILE_CHUNK_BYTES):
                    block_start, block_end = total_chars, total_chars + len(block)
                    total_chars = block_end
                    if collected < safe_limit and block_end > safe_offset:
                        start_idx = max(0, safe_offset - block_start)
                        part = block[start_idx : start_idx + (safe_limit - collected)]
                        chunks.append(part)
                        collected += len(part)
    except UnicodeDecodeError as exc:
        return _err("DECODE_ERROR", f"Failed to decode '{target}' as {encoding}: {exc}", path=str(target))
    except LookupError as exc:
        return _err("INVALID_ENCODING", f"Invalid encoding '{encoding}': {exc}", path=str(target))
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return _err("SYMLINK_BLOCKED", f"Symlink target blocked: '{target}'.", path=str(target))
        return _err("IO_ERROR", f"Failed to read '{target}': {exc}", path=str(target))

    content = "".join(chunks)
    next_offset = safe_offset + len(content)
    return {
        "ok": True, "tier": TIER_NAME, "path": str(target), "content": content,
        "offset": safe_offset, "limit": safe_limit, "next_offset": next_offset,
        "eof": next_offset >= total_chars, "total_chars": total_chars,
        "size_bytes": size_bytes, "sha256": sha256_hex, "encoding": encoding,
    }


def file_write(
    path: str, content: str, *, base_dir: str | None = None, overwrite: bool = False, mkdirs: bool = False, encoding: str = "utf-8",
) -> dict[str, Any]:
    """Atomically write text content, refusing overwrite unless explicitly allowed."""
    target, err = _validate_safe_path(path, base_dir=base_dir, allow_symlink=False)
    if err is not None or target is None:
        return err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid path.")
    if target.exists() and target.is_dir():
        return _err("IS_A_DIRECTORY", f"Destination is a directory: '{target}'.", path=str(target))

    overwritten = target.exists()
    if overwritten and not overwrite:
        return _overwrite_err(target)

    try:
        raw = content.encode(encoding)
    except UnicodeEncodeError as exc:
        return _err("ENCODE_ERROR", f"Failed to encode content as {encoding}: {exc}", path=str(target))
    except LookupError as exc:
        return _err("INVALID_ENCODING", f"Invalid encoding '{encoding}': {exc}", path=str(target))

    if not target.parent.exists():
        if not mkdirs:
            return _err("PARENT_DIR_NOT_FOUND", f"Parent directory does not exist: '{target.parent}'.", path=str(target))
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return _err("IO_ERROR", f"Failed to create parent directory: {exc}", path=str(target))
        target, err = _validate_safe_path(path, base_dir=base_dir, allow_symlink=False)
        if err is not None or target is None:
            return err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid path.")

    sha256_hex = hashlib.sha256(raw).hexdigest()
    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=str(target.parent), prefix=".agenteye_", suffix=".tmp", delete=False) as tmp:
            tmp_path = tmp.name
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
        if (commit_err := _commit_temp_file(tmp_path, target, overwrite=overwrite)) is not None:
            return commit_err
        tmp_path = None
    except OSError as exc:
        return _err("IO_ERROR", f"Failed to write '{target}': {exc}", path=str(target))
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return {
        "ok": True, "tier": TIER_NAME, "path": str(target),
        "bytes_written": len(raw), "sha256": sha256_hex, "overwritten": overwritten, "encoding": encoding,
    }


def file_copy(src: str, dst: str, *, base_dir: str | None = None, overwrite: bool = False) -> dict[str, Any]:
    """Atomically copy a regular file without symlink escape or silent overwrite."""
    src_path, dst_path, st, overwritten, err = _check_src_dst(src, dst, base_dir=base_dir, overwrite=overwrite)
    if err is not None or src_path is None or dst_path is None or st is None:
        return err  # type: ignore[return-value]

    if src_path == dst_path:
        sha256_hex, size_bytes, hash_err = _hash_file_nofollow(src_path)
        if hash_err is not None or sha256_hex is None:
            return hash_err or _err("IO_ERROR", f"Failed to read '{src_path}'.", path=str(src_path))
        return {"ok": True, "tier": TIER_NAME, "src": str(src_path), "dst": str(dst_path), "bytes_copied": size_bytes, "sha256": sha256_hex, "overwritten": True}

    if not dst_path.parent.exists():
        return _err("PARENT_DIR_NOT_FOUND", f"Destination parent directory does not exist: '{dst_path.parent}'.", path=str(dst_path))

    hasher = hashlib.sha256()
    bytes_copied = 0
    tmp_path: str | None = None
    try:
        with _open_read_nofollow(src_path) as src_handle:
            with tempfile.NamedTemporaryFile(mode="wb", dir=str(dst_path.parent), prefix=".agenteye_", suffix=".tmp", delete=False) as tmp:
                tmp_path = tmp.name
                while chunk := src_handle.read(_FILE_CHUNK_BYTES):
                    tmp.write(chunk)
                    hasher.update(chunk)
                    bytes_copied += len(chunk)
                tmp.flush()
                os.fsync(tmp.fileno())
        try:
            os.chmod(tmp_path, stat.S_IMODE(st.st_mode))
        except OSError:
            pass
        if (commit_err := _commit_temp_file(tmp_path, dst_path, overwrite=overwrite)) is not None:
            return commit_err
        tmp_path = None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            return _err("SYMLINK_BLOCKED", f"Symlink source blocked: '{src_path}'.", path=str(src_path))
        return _err("IO_ERROR", f"Failed to copy '{src_path}' -> '{dst_path}': {exc}", path=str(dst_path))
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    return {"ok": True, "tier": TIER_NAME, "src": str(src_path), "dst": str(dst_path), "bytes_copied": bytes_copied, "sha256": hasher.hexdigest(), "overwritten": overwritten}


def file_move(src: str, dst: str, *, base_dir: str | None = None, overwrite: bool = False) -> dict[str, Any]:
    """Atomically move a regular file without symlink escape or silent overwrite."""
    src_path, dst_path, _, overwritten, err = _check_src_dst(src, dst, base_dir=base_dir, overwrite=overwrite)
    if err is not None or src_path is None or dst_path is None:
        return err  # type: ignore[return-value]

    sha256_hex, size_bytes, hash_err = _hash_file_nofollow(src_path)
    if hash_err is not None or sha256_hex is None:
        return hash_err or _err("IO_ERROR", f"Failed to read '{src_path}'.", path=str(src_path))
    if src_path == dst_path:
        return {"ok": True, "tier": TIER_NAME, "src": str(src_path), "dst": str(dst_path), "bytes_moved": size_bytes, "sha256": sha256_hex, "overwritten": True}
    if not dst_path.parent.exists():
        return _err("PARENT_DIR_NOT_FOUND", f"Destination parent directory does not exist: '{dst_path.parent}'.", path=str(dst_path))

    try:
        if overwrite:
            try:
                os.replace(src_path, dst_path)
            except OSError as exc:
                if exc.errno != errno.EXDEV:
                    raise
                if not (copy_res := file_copy(str(src_path), str(dst_path), base_dir=base_dir, overwrite=True)).get("ok"):
                    return copy_res
                os.unlink(src_path)
        else:
            try:
                os.link(src_path, dst_path)
            except FileExistsError:
                return _overwrite_err(dst_path)
            except OSError as exc:
                if exc.errno not in _NO_LINK_ERRNOS:
                    raise
                if not (copy_res := file_copy(str(src_path), str(dst_path), base_dir=base_dir, overwrite=False)).get("ok"):
                    return copy_res
                os.unlink(src_path)
            else:
                os.unlink(src_path)
    except OSError as exc:
        return _err("IO_ERROR", f"Failed to move '{src_path}' -> '{dst_path}': {exc}", path=str(dst_path))

    return {"ok": True, "tier": TIER_NAME, "src": str(src_path), "dst": str(dst_path), "bytes_moved": size_bytes, "sha256": sha256_hex, "overwritten": overwritten}


def file_list(path: str = ".", *, base_dir: str | None = None, max_entries: int = DEFAULT_LIST_LIMIT) -> dict[str, Any]:
    """List directory entries safely without following symlinks."""
    target, err = _validate_safe_path(path, base_dir=base_dir, allow_symlink=False)
    if err is not None or target is None:
        return err or _err("PATH_TRAVERSAL_BLOCKED", "Invalid path.")
    if not target.exists():
        return _err("FILE_NOT_FOUND", f"Directory not found: '{target}'.", path=str(target))
    if not target.is_dir():
        return _err("NOT_A_DIRECTORY", f"Path is not a directory: '{target}'.", path=str(target))

    safe_max = max(1, min(int(max_entries), _MAX_LIST_LIMIT))
    entries: list[dict[str, Any]] = []
    truncated = False
    try:
        with os.scandir(target) as it:
            for entry in it:
                if len(entries) >= safe_max:
                    truncated = True
                    break
                try:
                    is_sym = entry.is_symlink()
                    st = entry.stat(follow_symlinks=False)
                    kind = "symlink" if is_sym else "dir" if stat.S_ISDIR(st.st_mode) else "file" if stat.S_ISREG(st.st_mode) else "other"
                    entries.append({
                        "name": entry.name, "type": kind, "is_symlink": is_sym,
                        "size_bytes": st.st_size if kind == "file" else 0, "mtime": round(st.st_mtime, 3),
                    })
                except OSError:
                    entries.append({"name": entry.name, "type": "unknown", "is_symlink": False, "size_bytes": 0, "mtime": 0.0})
    except OSError as exc:
        return _err("IO_ERROR", f"Failed to list directory '{target}': {exc}", path=str(target))

    entries.sort(key=lambda item: (item["type"] != "dir", item["name"].lower()))
    return {"ok": True, "tier": TIER_NAME, "path": str(target), "entries": entries, "count": len(entries), "truncated": truncated}
