import sqlite3
import time

import pytest

from qqnt_export_macos.recent import (
    QQRecentReader,
    query_conversations,
    query_group_names,
    query_message_range,
    query_recent,
    query_recent_page,
)


def _schema(connection, table):
    connection.execute(
        f"""CREATE TABLE {table} (
            [40001] INTEGER PRIMARY KEY, [40003] INTEGER, [40020] TEXT,
            [40033] INTEGER, [40050] INTEGER, [40021] TEXT,
            [40030] INTEGER, [40027] INTEGER, [40093] TEXT,
            [40090] TEXT, [40011] INTEGER, [40800] BLOB
        )"""
    )


def test_recent_query_filters_conversation_and_orders():
    connection = sqlite3.connect(":memory:")
    _schema(connection, "c2c_msg_table")
    now = int(time.time())
    connection.executemany(
        "INSERT INTO c2c_msg_table VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, 1, "sender-a", 1, now - 20, "peer-a", 100, 10, "A", "", 1, b"one"),
            (2, 2, "sender-b", 2, now - 10, "peer-b", 200, 20, "B", "", 1, b"two"),
        ],
    )

    rows = query_recent(
        connection, minutes=1, limit=20, conversation_id="c2c:200"
    )

    assert [row["message_id"] for row in rows] == [2]
    assert rows[0]["conversation_key"] == "200"


def test_recent_query_caps_page_at_1000():
    connection = sqlite3.connect(":memory:")
    _schema(connection, "group_msg_table")
    now = int(time.time())
    connection.executemany(
        "INSERT INTO group_msg_table VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (index, index, "sender", index, now, "group", index, 1, "", "", 1, b"")
            for index in range(1250)
        ],
    )

    assert len(query_recent(connection, minutes=1, limit=5000)) == 1000


def test_recent_query_paginates_without_gaps_or_duplicates():
    connection = sqlite3.connect(":memory:")
    _schema(connection, "group_msg_table")
    now = int(time.time())
    connection.executemany(
        "INSERT INTO group_msg_table VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (index, index, "sender", index, now, "group", 42, 42, "", "", 1, b"")
            for index in range(5)
        ],
    )

    first = query_recent_page(connection, minutes=1, limit=2)
    second = query_recent_page(connection, minutes=1, limit=2, cursor=first.next_cursor)
    third = query_recent_page(connection, minutes=1, limit=2, cursor=second.next_cursor)

    assert [row["message_id"] for row in first.rows] == [4, 3]
    assert [row["message_id"] for row in second.rows] == [2, 1]
    assert [row["message_id"] for row in third.rows] == [0]
    assert first.has_more and second.has_more and not third.has_more
    assert third.next_cursor is None
    assert first.cutoff == second.cutoff == third.cutoff


def test_message_range_has_exact_boundaries_and_chronological_order():
    connection = sqlite3.connect(":memory:")
    _schema(connection, "group_msg_table")
    connection.executemany(
        "INSERT INTO group_msg_table VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, 1, "sender", 1, 99, "group", 42, 42, "", "", 2, b""),
            (3, 3, "sender", 1, 101, "group", 42, 42, "", "", 2, b""),
            (2, 2, "sender", 1, 100, "group", 42, 42, "", "", 2, b""),
            (4, 4, "sender", 1, 102, "group", 42, 42, "", "", 2, b""),
            (5, 5, "sender", 1, 100, "group", 43, 43, "", "", 2, b""),
        ],
    )

    rows = query_message_range(
        connection,
        start_timestamp=100,
        end_timestamp=102,
        conversation_id="group:42",
    )

    assert [row["message_id"] for row in rows] == [2, 3]


def test_recent_query_rejects_invalid_cursor():
    connection = sqlite3.connect(":memory:")
    _schema(connection, "group_msg_table")
    with pytest.raises(ValueError, match="invalid message cursor"):
        query_recent_page(connection, cursor="not-a-cursor")


def test_recent_cursor_is_bound_to_conversation():
    connection = sqlite3.connect(":memory:")
    _schema(connection, "group_msg_table")
    now = int(time.time())
    connection.executemany(
        "INSERT INTO group_msg_table VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (index, index, "sender", index, now, "group", 42, 42, "", "", 1, b"")
            for index in range(3)
        ],
    )
    first = query_recent_page(
        connection, minutes=1, limit=1, conversation_id="group:42"
    )

    with pytest.raises(ValueError, match="different conversation"):
        query_recent_page(
            connection,
            minutes=1,
            limit=1,
            conversation_id="group:43",
            cursor=first.next_cursor,
        )


def test_group_names_include_active_and_historical_groups():
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE group_list ([60001] INTEGER, [60007] TEXT)")
    connection.execute(
        "CREATE TABLE group_detail_info_ver1 ([60001] INTEGER, [60007] TEXT)"
    )
    connection.executemany(
        "INSERT INTO group_list VALUES (?, ?)", [(1, "Current"), (2, "")]
    )
    connection.executemany(
        "INSERT INTO group_detail_info_ver1 VALUES (?, ?)",
        [(1, "Current"), (2, "Historical")],
    )

    assert query_group_names(connection) == {"1": "Current", "2": "Historical"}


def test_conversation_counts_cover_the_full_window():
    connection = sqlite3.connect(":memory:")
    _schema(connection, "group_msg_table")
    now = int(time.time())
    connection.executemany(
        "INSERT INTO group_msg_table VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (index, index, "sender", index, now, "group", group, group, "", "", 1, b"")
            for index, group in enumerate([1] * 250 + [2] * 75)
        ],
    )

    rows = query_conversations(connection, minutes=1, limit=10)

    assert [(row["conversation_key"], row["message_count"]) for row in rows] == [
        ("1", 250),
        ("2", 75),
    ]


def test_group_name_resolution_requires_unique_match():
    reader = object.__new__(QQRecentReader)
    reader.group_names = lambda: {"1": "Green Lab", "2": "Green Lab Alumni"}

    assert reader.resolve_group_name("Green Lab") == ("group:1", "Green Lab")
    with pytest.raises(ValueError, match="ambiguous"):
        reader.resolve_group_name("green")
    with pytest.raises(ValueError, match="no QQ group matches"):
        reader.resolve_group_name("missing")
    assert reader.resolve_group_name("alumni", {"group:2"}) == (
        "group:2",
        "Green Lab Alumni",
    )
    with pytest.raises(ValueError, match="no QQ group matches"):
        reader.resolve_group_name("group:1", {"group:2"})


def test_resolve_local_pic_prefers_ori_and_uses_month_fast_path(tmp_path):
    from datetime import datetime
    from qqnt_export_macos.recent import resolve_local_pic

    pic_root = tmp_path / "nt_data/Pic"
    md5 = "0123456789abcdef0123456789abcdef"
    ts = int(datetime(2026, 12, 15, 10, 0).timestamp())
    ori = pic_root / "2026-12/Ori" / f"{md5.upper()}.jpg"
    thumb = pic_root / "2026-12/Thumb" / f"{md5}_720.jpg"
    thumb.parent.mkdir(parents=True)
    thumb.write_bytes(b"small")
    assert resolve_local_pic(pic_root, md5, timestamp=ts) == (str(thumb), "thumb")

    ori.parent.mkdir(parents=True)
    ori.write_bytes(b"larger-original")
    assert resolve_local_pic(pic_root, md5, timestamp=ts) == (str(ori), "ori")
    assert resolve_local_pic(pic_root, "not-an-md5", timestamp=ts) == (None, None)


def test_recent_media_paths_opt_in_and_separates_stickers(tmp_path):
    def _varint(value: int) -> bytes:
        out = bytearray()
        while value > 0x7F:
            out.append((value & 0x7F) | 0x80)
            value >>= 7
        out.append(value)
        return bytes(out)

    def _field(number: int, value: int | bytes) -> bytes:
        if isinstance(value, int):
            return _varint(number << 3) + _varint(value)
        return _varint((number << 3) | 2) + _varint(len(value)) + value

    md5_img = "11112222333344445555666677778888"
    md5_stk = "aaaabbbbccccddddeeeeffff00001111"
    body = _field(
        40800,
        _field(45002, 2) + _field(45424, md5_img.encode()) + _field(45411, 320),
    ) + _field(
        40800,
        _field(45002, 2)
        + _field(45424, md5_stk.encode())
        + _field(45815, "[动画表情]".encode()),
    )

    nt_db = tmp_path / "nt_qq_demo/nt_db"
    nt_db.mkdir(parents=True)
    now = int(time.time())
    from datetime import datetime

    month = datetime.fromtimestamp(now).astimezone().strftime("%Y-%m")
    img_path = tmp_path / "nt_qq_demo/nt_data/Pic" / month / "Ori" / f"{md5_img}.png"
    img_path.parent.mkdir(parents=True)
    img_path.write_bytes(b"png")

    connection = sqlite3.connect(":memory:")
    for table in ("c2c_msg_table", "group_msg_table", "dataline_msg_table"):
        _schema(connection, table)
    connection.execute(
        "INSERT INTO c2c_msg_table VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (1, 1, "u_peer", 1, now, "peer", 100, 100, "Peer", "", 1, body),
    )

    reader = object.__new__(QQRecentReader)
    reader.nt_db = nt_db
    reader.group_mirror = None
    reader._connection = lambda: sqlite3.connect(":memory:")

    # Use a non-closing proxy around our populated in-memory DB
    class _ConnProxy:
        def execute(self, *args, **kwargs):
            return connection.execute(*args, **kwargs)

        def close(self):
            pass

    reader._connection = lambda: _ConnProxy()

    default_res = reader.recent(minutes=5)
    assert "media" not in default_res["messages"][0]
    assert "sticker_count" not in default_res["messages"][0]

    media_res = reader.recent(minutes=5, include_media_paths=True)
    msg = media_res["messages"][0]
    assert msg["sticker_count"] == 1
    assert len(msg["media"]) == 1
    assert msg["media"][0]["kind"] == "image"
    assert msg["media"][0]["local_path"] == str(img_path)
    assert msg["media"][0]["variant"] == "ori"

    all_res = reader.recent(minutes=5, include_media_paths=True, include_stickers=True)
    assert "sticker_count" not in all_res["messages"][0]
    assert [item["kind"] for item in all_res["messages"][0]["media"]] == [
        "image",
        "sticker",
    ]
