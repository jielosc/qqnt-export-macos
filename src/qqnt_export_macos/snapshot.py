"""Create private, immutable-in-practice copies of QQNT data."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from typing import Literal


DEFAULT_QQ_ROOT = (
    Path.home()
    / "Library/Containers/com.tencent.qq/Data/Library/Application Support/QQ"
)

DEFAULT_EXCLUDED_TOP_LEVEL_DIRS = frozenset(
    {"Cache", "Code Cache", "log", "packages", "dynamic_shiply_res"}
)
DEFAULT_EXCLUDED_NT_DATA_DIRS = frozenset({"Pic", "Video", "File", "Emoji"})

_LIBC_CLONEFILE = None
if sys.platform == "darwin":
    try:
        _libc = ctypes.CDLL(None, use_errno=True)
        _candidate = _libc.clonefile
        _candidate.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
        _candidate.restype = ctypes.c_int
        _LIBC_CLONEFILE = _candidate
    except (AttributeError, OSError):
        _LIBC_CLONEFILE = None


def _clone_or_copy(
    source: str | os.PathLike[str],
    destination: str | os.PathLike[str],
    *,
    use_clone: bool = True,
) -> str:
    """Copy a file, using APFS copy-on-write clonefile(2) on macOS when available."""
    source_path = os.fspath(source)
    destination_path = os.fspath(destination)
    if use_clone and _LIBC_CLONEFILE is not None:
        try:
            if os.path.lexists(destination_path):
                os.unlink(destination_path)
            if (
                _LIBC_CLONEFILE(
                    os.fsencode(source_path), os.fsencode(destination_path), 0
                )
                == 0
            ):
                return destination_path
        except OSError:
            pass
    return shutil.copyfile(source_path, destination_path)


def _make_full_ignore(source: Path):
    source_resolved = source.resolve()

    def _ignore(directory: str, names: list[str]) -> set[str]:
        current = Path(directory).resolve()
        ignored = {".DS_Store"} if ".DS_Store" in names else set()
        if current == source_resolved:
            ignored.update(DEFAULT_EXCLUDED_TOP_LEVEL_DIRS.intersection(names))
        elif current.name == "nt_data" and current.parent.name.startswith("nt_qq_"):
            ignored.update(DEFAULT_EXCLUDED_NT_DATA_DIRS.intersection(names))
        return ignored

    return _ignore


def qq_is_running() -> bool:
    result = subprocess.run(
        ["pgrep", "-f", "^/Applications/QQ.app/Contents/MacOS/QQ$"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    return result.returncode == 0


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(8 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _database_manifest(destination: Path) -> dict:
    entries = []
    for path in sorted(destination.rglob("*.db")):
        if path.is_file() and not path.is_symlink():
            entries.append(
                {
                    "path": str(path.relative_to(destination)),
                    "bytes": path.stat().st_size,
                    "sha256": _sha256(path),
                }
            )
    return {"format": 1, "databases": entries}


def create_snapshot(
    destination: Path,
    source: Path = DEFAULT_QQ_ROOT,
    mode: Literal["full", "databases"] = "databases",
    *,
    use_clone: bool = True,
    exclude_caches: bool = False,
) -> dict:
    """Copy stopped QQ data into a new mode-0700 destination."""
    os.umask(0o077)
    if qq_is_running():
        raise RuntimeError("QQ is running; quit it completely before snapshotting")
    source = source.expanduser().resolve()
    destination = destination.expanduser().resolve()
    if not source.is_dir():
        raise FileNotFoundError(source)
    if destination.exists():
        raise FileExistsError(f"refusing to overwrite {destination}")
    if source == destination or source in destination.parents:
        raise ValueError("destination must not be inside the source")

    live_journals = [
        path
        for account in source.glob("nt_qq_*")
        for path in (account / "nt_db").glob("*.db-*")
        if path.name.endswith(("-wal", "-journal"))
        and path.is_file()
        and path.stat().st_size
    ]
    if live_journals:
        raise RuntimeError(
            f"found {len(live_journals)} non-empty database journals; "
            "wait for QQ to finish exiting"
        )

    destination.mkdir(mode=0o700, parents=True)

    def _copy(src: str, dst: str) -> str:
        return _clone_or_copy(src, dst, use_clone=use_clone)

    if mode == "full":
        target_root = destination / "Library/Application Support/QQ"
        ignore = (
            _make_full_ignore(source)
            if exclude_caches
            else shutil.ignore_patterns(".DS_Store")
        )
        shutil.copytree(
            source,
            target_root,
            dirs_exist_ok=False,
            symlinks=True,
            ignore=ignore,
            copy_function=_copy,
        )
        if exclude_caches:
            for dir_name in DEFAULT_EXCLUDED_TOP_LEVEL_DIRS:
                if (source / dir_name).is_dir():
                    (target_root / dir_name).mkdir(mode=0o700, exist_ok=True)
            for account in source.glob("nt_qq_*"):
                src_nt_data = account / "nt_data"
                if src_nt_data.is_dir():
                    dst_nt_data = target_root / account.name / "nt_data"
                    dst_nt_data.mkdir(mode=0o700, parents=True, exist_ok=True)
                    for sub_name in DEFAULT_EXCLUDED_NT_DATA_DIRS:
                        if (src_nt_data / sub_name).is_dir():
                            (dst_nt_data / sub_name).mkdir(mode=0o700, exist_ok=True)
    else:
        accounts = sorted(
            path for path in source.glob("nt_qq_*") if (path / "nt_db").is_dir()
        )
        if not accounts:
            raise RuntimeError("no nt_qq_*/nt_db account directories found")
        for account in accounts:
            shutil.copytree(
                account / "nt_db",
                destination / account.name / "nt_db",
                symlinks=True,
                ignore=shutil.ignore_patterns(".DS_Store"),
                copy_function=_copy,
            )

    manifest = _database_manifest(destination)
    manifest_path = destination / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    os.chmod(manifest_path, 0o600)
    for path in destination.rglob("*"):
        if path.is_symlink():
            continue
        try:
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        except OSError:
            pass
    return manifest


def discover_accounts(root: Path) -> list[Path]:
    return sorted(
        path / "nt_db"
        for path in root.glob("nt_qq_*")
        if (path / "nt_db/nt_msg.db").is_file()
    )


def find_runtime_wrapper(qq_data_root: Path, qq_app: Path | None = None) -> Path:
    """Prefer the active QQ hot-update wrapper, then fall back to the app bundle."""
    config = qq_data_root / "versions/config.json"
    if config.is_file():
        try:
            current = json.loads(config.read_text(encoding="utf-8")).get("curVersion")
        except (OSError, json.JSONDecodeError):
            current = None
        if current:
            candidate = (
                qq_data_root
                / "versions"
                / current
                / "QQUpdate.app/Contents/Resources/app/wrapper.node"
            )
            if candidate.is_file():
                return candidate
    if qq_app:
        candidates = sorted(qq_app.rglob("wrapper.node"))
        if candidates:
            return candidates[0]
    raise FileNotFoundError("could not find the active wrapper.node")
