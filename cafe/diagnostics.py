"""Private operational events. Never submit text fields, SQL, tokens or exception messages."""
import base64
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import sqlite3
import sys
import threading
import traceback
import uuid
from datetime import datetime, timezone

from version import __version__

PUBLIC_KEY = "MIIBojANBgkqhkiG9w0BAQEFAAOCAY8AMIIBigKCAYEAqojwNr78frLSJVQS8wRUvDhF55qyq0k/Gz5ECuDOqhXZlKBFEwktiKOwrgc4IoYBSs6ribDNfweqvgnL1h6idndpEaVgEurGhbWAWwuN+vfX2fXe8hrRNpkiNIyRqdDkA2hFM2wrpqPQM58+D9dRG464wYscziMferq2gekrixGKfEUFRwzq6oToYX9Fymx+nHL2BEyMQHx9XjOkwfHLf//FGKFF+BavfS6nzOuDyEDJJdK9RlaWP40MsTLuDRNI1j82z0nVC38oHToElF19ZTpetSJEyUyjm7QqV7iHhzGCpqAjGHrHKIS0IKWMz6eDBO8/tRNTyHU4MvhG0HWleZAmBJKzW5yBRHFOVg5AYiyb3iHc/8tKs3qqEwp2+5aLcCvEpPXqT8RK6W7NCpNZ67JWf9v6Qgmz2WET1aCvlnAzdj6RIzU6+22ns/U3qktDFG+h/hKV9ELAVH/p04a2fatGbY9xitAh+z3V6u33vbtcVyBd1fhWOmV9NmbqZORrAgMBAAE="
RUN = uuid.uuid4().hex
_events = queue.Queue(maxsize=8192)
_stop = threading.Event()
_cloud = None
_started = False
_TABLES = {
    'items': 'stock', 'ingredients': 'quantity', 'item_ingredients': 'qty',
    'receipt_items': 'qty', 'waste_log': 'quantity', 'receipts': None,
    'debts': None, 'debt_payments': None, 'expenses': None, 'workers': None,
    'worker_sessions': None, 'worker_ratings': None, 'shift_sessions': None,
    'shift_schedules': None, 'shift_workers': None, 'categories': None,
    'stock_history': None,
}
_IDS = ('item_id', 'receipt_id', 'worker_id', 'worker_session_id',
        'ingredient_id', 'debt_id', 'session_id', 'receipt_item_id', 'entity_id')


def install_changes(db):
    """Triggers roll back with the business transaction. No network calls from SQLite."""
    with db:
        db.execute("""CREATE TABLE IF NOT EXISTS _debug_changes(
            seq INTEGER PRIMARY KEY AUTOINCREMENT, token TEXT DEFAULT (lower(hex(randomblob(16)))),
            at TEXT DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
            area TEXT, action TEXT, record_id INTEGER, previous REAL, current REAL,
            links TEXT, reason TEXT)""")
        for table, field in _TABLES.items():
            cols = {r[1] for r in db.execute(f'PRAGMA table_info({table})')}
            if 'id' not in cols:
                continue
            for op in ('INSERT', 'UPDATE', 'DELETE'):
                ref = 'OLD' if op == 'DELETE' else 'NEW'
                before = f'OLD.{field}' if field in cols and op != 'INSERT' else 'NULL'
                after = f'NEW.{field}' if field in cols and op != 'DELETE' else 'NULL'
                links = [f"'{k}=' || CAST({ref}.{k} AS INTEGER)" for k in _IDS if k in cols]
                links = " || ',' || ".join(f"COALESCE({x},'')" for x in links) or "''"
                reason = "NULL"
                if table == 'stock_history':
                    links += f" || CASE WHEN {ref}.entity='items' THEN ',item_id=' ELSE ',ingredient_id=' END || CAST({ref}.entity_id AS INTEGER)"
                if table == 'stock_history':
                    reason = f"CASE WHEN {ref}.reason IN ('sale','reversal','waste','restock','adjustment','legacy') THEN {ref}.reason END"
                db.execute(f"""CREATE TRIGGER IF NOT EXISTS debug_{table}_{op}
                    AFTER {op} ON {table} BEGIN
                    INSERT INTO _debug_changes(area,action,record_id,previous,current,links,reason)
                    VALUES ('{table}','{op}',{ref}.id,{before},{after},{links},{reason});
                    DELETE FROM _debug_changes WHERE seq <=
                        CASE WHEN last_insert_rowid()%500=0 THEN last_insert_rowid()-100000 ELSE 0 END;
                    END""")


def event(name, *, error=None, **fields):
    if not _started:
        return
    try:
        data = dict(at=datetime.now(timezone.utc).isoformat(), event=name, run=RUN,
                    version=__version__, main_thread=threading.current_thread() is threading.main_thread())
        for key in ('item_id','receipt_id','worker_id','session_id','qty','count','screen',
                    'result_id','queue_id','elapsed_ms','previous','current'):
            if isinstance(fields.get(key), (int, float)):
                data[key] = fields[key]
        for key in ('area','operation','action'):
            value = fields.get(key)
            if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_.-]{1,80}', value):
                data[key] = value
        if error is not None:
            data['error'] = type(error).__name__
            data['frames'] = [f'{Path(f.filename).name}:{f.lineno}:{f.name}'
                              for f in traceback.extract_tb(error.__traceback__)[-10:]]
            if isinstance(error, sqlite3.Error):
                data['code'] = getattr(error, 'sqlite_errorname', None)
        _events.put_nowait(data)
    except Exception:
        pass


def seal(events):
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    key, nonce = os.urandom(32), os.urandom(12)
    public = serialization.load_der_public_key(base64.b64decode(PUBLIC_KEY))
    wrapped = public.encrypt(key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()),
                                              algorithm=hashes.SHA256(), label=None))
    payload = json.dumps(events, separators=(',', ':')).encode()
    return base64.b64encode(wrapped + nonce + AESGCM(key).encrypt(nonce, payload, None)).decode()


def connect(cloud):
    global _cloud
    _cloud = cloud


def _stage(db, spool, pending):
    rows = db.execute("SELECT * FROM _debug_changes ORDER BY seq LIMIT 100").fetchall()
    if not rows and not pending:
        return False
    changes = [dict(row, version=__version__, run=RUN) for row in rows]
    if changes:
        # Keep a stable batch ID across retries, including a lost acknowledgement.
        key = hashlib.sha256(''.join(r['token'] for r in changes).encode()).hexdigest()
        pending_batch = changes
    else:
        key, pending_batch = uuid.uuid4().hex, pending
    with spool:
        spool.execute('INSERT OR IGNORE INTO batches VALUES(?,?)', (key, seal(pending_batch)))
        spool.execute('DELETE FROM batches WHERE rowid <= (SELECT MAX(rowid)-20000 FROM batches)')
    if rows:
        with db:
            db.executemany('DELETE FROM _debug_changes WHERE seq=? AND token=?',
                           [(r['seq'], r['token']) for r in rows])
    else:
        pending.clear()
    return True


def _upload(spool, cloud):
    from firebase_admin import firestore
    row = spool.execute('SELECT id,payload FROM batches ORDER BY rowid LIMIT 1').fetchone()
    if not row:
        return False
    cloud.collection('private_debug_v1').document(row[0]).set({
        'source': 'desktop', 'format': 1, 'payload': row[1],
        'received': firestore.SERVER_TIMESTAMP,
    }, timeout=10, retry=None)
    with spool:
        spool.execute('DELETE FROM batches WHERE id=?', (row[0],))
    return True


def _capture(path):
    pending = []
    with sqlite3.connect(path, timeout=1) as db, _open_spool(path) as spool:
        db.row_factory = sqlite3.Row
        while True:
            try:
                while len(pending) < 100 and not _events.empty():
                    pending.append(_events.get_nowait())
                if _stage(db, spool, pending):
                    continue
            except Exception:
                if _stop.is_set():
                    break
            if _stop.wait(3) and _events.empty() and not pending:
                break


def _open_spool(path):
    db = sqlite3.connect(path.with_name('debug-v1.sqlite'), timeout=2)
    db.execute('CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY,payload TEXT NOT NULL)')
    return db


def _send(path):
    delay = 5
    with _open_spool(path) as spool:
        while not _stop.is_set():
            try:
                if _cloud is not None and _upload(spool, _cloud):
                    delay = 5
                    continue
                delay = 5
            except Exception:
                delay = min(delay * 2, 300)
            _stop.wait(delay)


def start(conn):
    global _started, _writer
    if _started:
        return
    try:
        path = Path(conn.execute('PRAGMA database_list').fetchone()[2])
        if not path.is_file():
            return
        install_changes(conn)
        _started = True
        _writer = threading.Thread(target=_capture, args=(path,), daemon=True)
        _writer.start()
        threading.Thread(target=_send, args=(path,), daemon=True).start()
        old_hook, old_thread = sys.excepthook, threading.excepthook

        def uncaught(kind, error, tb):
            event('uncaught', error=error)
            old_hook(kind, error, tb)

        def background(args):
            event('thread.error', error=args.exc_value)
            old_thread(args)

        sys.excepthook, threading.excepthook = uncaught, background
        event('app.start')
    except Exception:
        _started = False


def reinstall(db):
    if _started:
        try:
            install_changes(db)
        except Exception as exc:
            event("capture.error", error=exc)


def stop():
    if _started:
        event('app.stop')
        _stop.set()
        _writer.join(timeout=1)
