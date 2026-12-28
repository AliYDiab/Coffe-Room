import json
import queue
import sqlite3
from unittest.mock import MagicMock

import pytest

import diagnostics as log


def test_capture_only_committed_numeric_fields(tmp_path):
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    db.executescript("""
        CREATE TABLE items(id INTEGER PRIMARY KEY, stock INTEGER, name TEXT, barcode_value TEXT);
        CREATE TABLE receipts(id INTEGER PRIMARY KEY, worker_id INTEGER, customer TEXT);
        CREATE TABLE receipt_items(id INTEGER PRIMARY KEY, item_id INTEGER, receipt_id INTEGER, qty REAL);
    """)
    log.install_changes(db)
    log.install_changes(db)
    db.execute("INSERT INTO items VALUES(1,10,'sensitive','12345678')")
    db.execute("INSERT INTO receipts VALUES(8,3,'customer')")
    db.execute("INSERT INTO receipt_items VALUES(2,1,8,2)")
    db.execute("UPDATE items SET stock=8")
    db.commit()
    db.execute("UPDATE items SET stock=4")
    db.rollback()
    events = [dict(row) for row in db.execute("SELECT * FROM _debug_changes ORDER BY seq")]
    assert len(events) == 4
    assert events[3]["previous"] == 10 and events[3]["current"] == 8
    assert events[2]["links"] == "item_id=1,receipt_id=8"
    assert all(value not in json.dumps(events) for value in ("sensitive", "12345678", "customer"))
    spool = log._open_spool(tmp_path / "cafe.db")
    assert log._stage(db, spool, [])
    assert not db.execute("SELECT * FROM _debug_changes").fetchall()
    assert "receipt_items" not in spool.execute("SELECT payload FROM batches").fetchone()[0]
    db.close()
    spool.close()


def test_runtime_event_excludes_raw_errors_and_free_text(monkeypatch):
    monkeypatch.setattr(log, "_started", True)
    monkeypatch.setattr(log, "_events", queue.Queue())
    try:
        raise ValueError("private customer or credentials")
    except ValueError as exc:
        log.event("sync.failed", error=exc, note="secret", password="secret", item_id=2)
    data = log._events.get_nowait()
    assert data["item_id"] == 2 and data["error"] == "ValueError"
    assert data["frames"]
    assert "private customer" not in str(data) and "secret" not in str(data)


def test_lost_ack_keeps_same_encrypted_batch_on_disk(tmp_path):
    path = tmp_path / "cafe.db"
    db = sqlite3.connect(":memory:")
    log.install_changes(db)
    spool = log._open_spool(path)
    pending = [{"event": "checkout.failed"}]
    assert log._stage(db, spool, pending)
    assert not pending
    cloud = MagicMock()
    document = cloud.collection.return_value.document
    document.return_value.set.side_effect = ConnectionError
    with pytest.raises(ConnectionError):
        log._upload(spool, cloud)
    key, payload = spool.execute("SELECT id,payload FROM batches").fetchone()
    spool.close()
    spool = log._open_spool(path)
    document.return_value.set.side_effect = None
    assert log._upload(spool, cloud)
    assert [call.args[0] for call in document.call_args_list] == [key, key]
    assert document.return_value.set.call_args.args[0]["payload"] == payload
    assert "checkout.failed" not in payload
    assert not log._upload(spool, cloud)
    spool.close()
    db.close()
