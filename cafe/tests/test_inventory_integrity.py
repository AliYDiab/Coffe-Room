import sqlite3
from unittest.mock import MagicMock

import pytest

import adb
import firebase_sync as sync
from stock_control import deduct, edit_line, restore_line, StockError


@pytest.fixture
def db(monkeypatch):
    with sqlite3.connect(":memory:") as conn:
        monkeypatch.setattr(adb, "conn", conn)
        monkeypatch.setattr(adb, "cur", conn.cursor())
        adb.init_db()
        sync.ensure_processed_mobile_requests(conn)
        sync.ensure_sync_queue_and_triggers(conn)
        conn.execute("INSERT INTO categories(name) VALUES ('C')")
        conn.execute("""INSERT INTO items(id,name,category,type,price,stock,available)
                        VALUES (1,'Tea','C','fixed',5,10,1)""")
        conn.commit()
        yield conn
    conn.close()


def request(**payload):
    remote, doc = MagicMock(), MagicMock()
    doc.to_dict.return_value = {"operation_id": "key", **payload}
    remote.collection.return_value.where.return_value.get.return_value = [doc]
    return remote, doc


def stock(db):
    return db.execute("SELECT stock FROM items WHERE id=1").fetchone()[0]


@pytest.mark.parametrize("old_phone", [True, False])
def test_old_count_on_price_edit(db, old_phone):
    with db:
        deduct(db.cursor(), 1, 3, 10)
    remote, _ = request(action="update", item_id=1, name="Tea", category="C", price=8,
                        stock=10, **({} if old_phone else {"original_stock": 10}))
    assert sync.import_mobile_inventory_requests(db, remote) == 1
    assert stock(db) == 7
    assert db.execute("SELECT price FROM items").fetchone()[0] == 8


def test_conflicting_count(db):
    remote, doc = request(action="update", item_id=1, name="Tea", category="C",
                          price=8, stock=15, original_stock=9)
    assert sync.import_mobile_inventory_requests(db, remote) == 0
    assert doc.reference.set.call_args.args[0]["status"] == "error"
    assert stock(db) == 10


@pytest.mark.parametrize("kind", ["receipt", "expense", "inventory"])
def test_failed_ack_retry(db, kind):
    remote, doc = request(items=[{"item_id": 1, "qty": 2}], amount=5, category="C",
                          action="increment_stock" if kind == "inventory" else "create",
                          item_id=1, quantity_delta=3)
    importer = getattr(sync, f"import_mobile_{kind}_requests")
    doc.reference.set.side_effect = ConnectionError
    with pytest.raises(ConnectionError):
        importer(db, remote)
    doc.reference.set.side_effect = None
    assert importer(db, remote) == 0
    assert stock(db) == {"receipt": 8, "expense": 10, "inventory": 13}[kind]
    assert db.execute("SELECT count(*) FROM processed_mobile_requests").fetchone()[0] == 1
    if kind != "inventory":
        assert db.execute(f"SELECT count(*) FROM {kind}s").fetchone()[0] == 1


def test_oversell_rolls_back_whole_receipt(db):
    remote, _ = request(items=[{"item_id": 1, "qty": 7}, {"item_id": 1, "qty": 4}])
    assert sync.import_mobile_receipt_requests(db, remote) == 0
    assert stock(db) == 10
    for table in ("receipts", "receipt_items", "processed_mobile_requests", "stock_history"):
        assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_line_edit_delete_and_waste(db):
    remote, _ = request(items=[{"item_id": 1, "qty": 2}])
    assert sync.import_mobile_receipt_requests(db, remote) == 1
    with db:
        edit_line(db.cursor(), 1, 4, 5)
    assert stock(db) == 6
    with pytest.raises(StockError), db:
        edit_line(db.cursor(), 1, 20, 5)
    assert stock(db) == 6
    with db:
        restore_line(db.cursor(), 1)
        deduct(db.cursor(), 1, 1)
    assert stock(db) == 9


def test_recipe_uses_original_consumption(db):
    db.executescript("""
        UPDATE items SET type='recipe',stock=NULL;
        INSERT INTO ingredients(id,name,quantity,cost) VALUES(1,'Milk',5,1);
        INSERT INTO item_ingredients(item_id,ingredient_id,qty) VALUES(1,1,2);
    """)
    remote, _ = request(items=[{"item_id": 1, "qty": 2}])
    assert sync.import_mobile_receipt_requests(db, remote) == 1
    assert db.execute("SELECT quantity FROM ingredients").fetchone()[0] == 1
    with db:
        db.execute("UPDATE item_ingredients SET qty=3")
        restore_line(db.cursor(), 1)
    assert db.execute("SELECT quantity FROM ingredients").fetchone()[0] == 5


def test_cashier_ignores_cached_stock_and_keeps_cart(db):
    from modules.cashier import save_checkout
    cart = {"Tea": {"id": 1, "qty": 3, "stock": 10, "price": 5}}
    with db:
        db.execute("UPDATE items SET stock=1")
    with pytest.raises(StockError):
        save_checkout(db, cart, 2, 3, "2026-01-10")
    assert stock(db) == 1
    assert cart["Tea"]["qty"] == 3
    assert db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0


@pytest.mark.parametrize("debt", [True, False])
def test_cashier_worker_and_payment_flow(db, debt):
    from modules.cashier import save_checkout
    db.execute("""CREATE TABLE debts(id INTEGER PRIMARY KEY,customer,amount,paid,note,
                                     created_at,receipt_id)""")
    cart = {"Tea": {"id": 1, "qty": 3, "price": 5}}
    save_checkout(db, cart, 2, 3, "2026-01-10", debt, "Customer" if debt else None)
    assert stock(db) == 7
    assert db.execute("SELECT total,worker_id,worker_session_id,status,income_date FROM receipts").fetchone() == (
        15, 2, 3, "debt" if debt else "paid", None if debt else "2026-01-10")
    assert db.execute("SELECT count(*) FROM debts").fetchone()[0] == int(debt)


def test_cashier_shared_ingredient_cannot_be_sold_twice(db):
    from modules.cashier import save_checkout
    db.executescript("""
        UPDATE items SET type='recipe',stock=NULL;
        INSERT INTO items VALUES(2,'Coffee','C',5,0,1,'recipe',NULL,NULL);
        INSERT INTO ingredients(id,name,quantity,cost) VALUES(1,'Milk',3,1);
        INSERT INTO item_ingredients(item_id,ingredient_id,qty) VALUES(1,1,2),(2,1,2);
    """)
    cart = {"Tea": {"id": 1, "qty": 1, "price": 5}, "Coffee": {"id": 2, "qty": 1, "price": 5}}
    with pytest.raises(StockError):
        save_checkout(db, cart, 2, 3, "2026-01-10")
    assert db.execute("SELECT quantity FROM ingredients").fetchone()[0] == 3
    assert db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0] == 0


def test_manual_phone_line_price_and_real_stock_edit(db):
    remote, _ = request(action="update", item_id=1, name="Tea", category="C",
                        price=8, stock=15, original_stock=10)
    assert sync.import_mobile_inventory_requests(db, remote) == 1
    assert stock(db) == 15
    remote, _ = request(operation_id="sale", items=[{"item_id": 1, "qty": 2, "price": 4}])
    assert sync.import_mobile_receipt_requests(db, remote) == 1
    assert db.execute("SELECT total FROM receipts").fetchone()[0] == 8
    assert stock(db) == 13


def test_debt_edits_and_payments_stay_consistent(db):
    from modules.receipts import update_receipt_total
    db.execute("CREATE TABLE debts(id INTEGER PRIMARY KEY,amount,paid,receipt_id)")
    db.execute("INSERT INTO debts VALUES(1,10,5,1)")
    db.execute("INSERT INTO receipts(id,total,status) VALUES(1,10,'partial')")
    db.execute("INSERT INTO receipt_items(receipt_id,item_id,qty,price) VALUES(1,1,3,5)")
    db.commit()
    with db:
        update_receipt_total(db.cursor(), 1)
    assert db.execute("SELECT amount FROM debts").fetchone()[0] == 15
    with pytest.raises(StockError), db:
        db.execute("DELETE FROM receipt_items")
        update_receipt_total(db.cursor(), 1)
    assert db.execute("SELECT total FROM receipts").fetchone()[0] == 15


def test_new_stock_history_for_mobile_restock(db):
    remote, _ = request(action="increment_stock", item_id=1, quantity_delta=5)
    assert sync.import_mobile_inventory_requests(db, remote) == 1
    assert db.execute("SELECT previous,current,reason FROM stock_history").fetchall() == [(10,15,"restock")]


def test_legacy_shift_memberships_and_full_upload(db, monkeypatch):
    db.executescript("""
        DROP TABLE shift_workers;
        INSERT INTO workers(id,name) VALUES(1,'Worker');
        INSERT INTO shift_schedules(id,name,shift_type,start_hour,end_hour)
            VALUES(1,'AM','morning',6,16);
        INSERT INTO shift_sessions(schedule_id,worker_id,date,start_time)
            VALUES(1,1,'2026-01-10','2026-01-10T09:00');
        CREATE TABLE debts(id INTEGER PRIMARY KEY,customer,amount,paid,note,created_at,receipt_id);
        CREATE TABLE debt_payments(id INTEGER PRIMARY KEY,debt_id,amount,paid_at,note);
        CREATE TABLE waste_log(id INTEGER PRIMARY KEY,item_id,item_name,quantity,reason,logged_at);
    """)
    adb.init_db()
    adb.init_db()
    assert db.execute("SELECT count(*) FROM shift_workers").fetchone()[0] == 1
    db.row_factory = sqlite3.Row
    cloud = MagicMock()
    monkeypatch.setattr(sync, "load_device_token", lambda remote: None)
    monkeypatch.setattr(sync, "send_notification", MagicMock())
    sync.initial_full_sync(db, cloud, {})
    assert cloud.collection.return_value.document.return_value.set.called


def test_fractional_recipe_portions():
    from stock_control import portions
    assert portions(0.3, 0.1) == 3
    assert portions(0.29, 0.1) == 2
    assert portions(5, 0) == 0
