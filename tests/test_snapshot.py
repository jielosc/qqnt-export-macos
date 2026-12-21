import json
from pathlib import Path

import pytest

import qqnt_export_macos.snapshot as snapshot_module
from qqnt_export_macos.snapshot import (
    create_snapshot,
    discover_accounts,
    find_runtime_wrapper,
)


def test_find_hot_update_wrapper(tmp_path: Path):
    root = tmp_path / "QQ"
    wrapper = (
        root
        / "versions/7.0.1-test/QQUpdate.app/Contents/Resources/app/wrapper.node"
    )
    wrapper.parent.mkdir(parents=True)
    wrapper.write_bytes(b"macho")
    (root / "versions/config.json").write_text(
        json.dumps({"curVersion": "7.0.1-test"}), encoding="utf-8"
    )
    assert find_runtime_wrapper(root) == wrapper


def test_discover_accounts(tmp_path: Path):
    valid = tmp_path / "nt_qq_example/nt_db"
    valid.mkdir(parents=True)
    (valid / "nt_msg.db").write_bytes(b"db")
    (tmp_path / "nt_qq_empty").mkdir()
    assert discover_accounts(tmp_path) == [valid]


def test_database_snapshot_is_private(tmp_path: Path, monkeypatch):
    source = tmp_path / "source"
    database = source / "nt_qq_demo/nt_db/nt_msg.db"
    database.parent.mkdir(parents=True)
    database.write_bytes(b"database")
    monkeypatch.setattr(snapshot_module, "qq_is_running", lambda: False)

    destination = tmp_path / "snapshot"
    manifest = create_snapshot(destination, source, "databases")
    copied = destination / "nt_qq_demo/nt_db/nt_msg.db"
    assert copied.read_bytes() == b"database"
    assert manifest["databases"][0]["path"] == "nt_qq_demo/nt_db/nt_msg.db"
    assert copied.stat().st_mode & 0o077 == 0


def test_snapshot_rejects_live_wal(tmp_path: Path, monkeypatch):
    source = tmp_path / "source"
    database = source / "nt_qq_demo/nt_db/nt_msg.db"
    database.parent.mkdir(parents=True)
    database.write_bytes(b"database")
    (database.parent / "nt_msg.db-wal").write_bytes(b"live")
    monkeypatch.setattr(snapshot_module, "qq_is_running", lambda: False)

    with pytest.raises(RuntimeError, match="non-empty database journals"):
        create_snapshot(tmp_path / "snapshot", source, "databases")


def test_clone_or_copy_falls_back_when_clonefile_fails(tmp_path: Path, monkeypatch):
    source = tmp_path / "src.bin"
    destination = tmp_path / "dst.bin"
    source.write_bytes(b"payload")
    monkeypatch.setattr(snapshot_module, "_LIBC_CLONEFILE", lambda *_args: -1)

    result = snapshot_module._clone_or_copy(source, destination, use_clone=True)
    assert result == str(destination)
    assert destination.read_bytes() == b"payload"


def test_full_snapshot_exclude_caches_skips_media_and_runtime_caches(
    tmp_path: Path, monkeypatch
):
    source = tmp_path / "QQ"
    (source / "nt_qq_demo/nt_db").mkdir(parents=True)
    (source / "nt_qq_demo/nt_db/nt_msg.db").write_bytes(b"db")
    (source / "nt_qq_demo/nt_data/Pic/2026-12/Ori").mkdir(parents=True)
    (source / "nt_qq_demo/nt_data/Pic/2026-12/Ori/big.jpg").write_bytes(b"img")
    (source / "nt_qq_demo/nt_data/Emoji").mkdir(parents=True)
    (source / "nt_qq_demo/nt_data/Emoji/e.png").write_bytes(b"emoji")
    (source / "nt_qq_demo/nt_data/mmkv").mkdir(parents=True)
    (source / "nt_qq_demo/nt_data/mmkv/state").write_bytes(b"mmkv")
    (source / "Cache").mkdir(parents=True)
    (source / "Cache/blob").write_bytes(b"cache")
    (source / "versions").mkdir(parents=True)
    (source / "versions/config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(snapshot_module, "qq_is_running", lambda: False)

    destination = tmp_path / "snapshot"
    manifest = create_snapshot(
        destination, source, "full", use_clone=False, exclude_caches=True
    )
    target = destination / "Library/Application Support/QQ"
    assert (target / "nt_qq_demo/nt_db/nt_msg.db").read_bytes() == b"db"
    assert (target / "nt_qq_demo/nt_data/mmkv/state").read_bytes() == b"mmkv"
    assert (target / "versions/config.json").read_text(encoding="utf-8") == "{}"
    assert (target / "Cache").is_dir()
    assert list((target / "Cache").iterdir()) == []
    assert (target / "nt_qq_demo/nt_data/Pic").is_dir()
    assert list((target / "nt_qq_demo/nt_data/Pic").iterdir()) == []
    assert (target / "nt_qq_demo/nt_data/Emoji").is_dir()
    assert list((target / "nt_qq_demo/nt_data/Emoji").iterdir()) == []
    assert manifest["databases"][0]["path"].endswith("nt_qq_demo/nt_db/nt_msg.db")
