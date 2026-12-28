"""Stock mutations operate within the caller's SQLite transaction."""
import math


class StockError(ValueError):
    pass


def init_history(db):
    db.execute("""CREATE TABLE IF NOT EXISTS stock_history (
        id INTEGER PRIMARY KEY, changed_at TEXT DEFAULT CURRENT_TIMESTAMP,
        entity TEXT, entity_id INTEGER, previous REAL, current REAL,
        reason TEXT, receipt_item_id INTEGER)""")
    db.execute("CREATE INDEX IF NOT EXISTS stock_line ON stock_history(receipt_item_id)")
    for table, field in (("items", "stock"), ("ingredients", "quantity")):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS history_{table}
            AFTER UPDATE OF {field} ON {table}
            WHEN OLD.{field} IS NOT NEW.{field}
            BEGIN
                INSERT INTO stock_history(entity,entity_id,previous,current,reason)
                VALUES ('{table}', NEW.id, OLD.{field}, NEW.{field}, 'adjustment');
            END""")


def portions(available, required):
    if not required or required <= 0 or not available or available <= 0:
        return 0
    return math.floor((available + min(1e-9, required * 1e-9)) / required)


def tag_restock(cur, start):
    cur.execute("UPDATE stock_history SET reason='restock' WHERE id>?", (start,))


def history_position(cur):
    return cur.execute("SELECT COALESCE(MAX(id),0) FROM stock_history").fetchone()[0]


def deduct(cur, item_id, qty, line_id=None):
    if not math.isfinite(qty) or qty <= 0:
        raise StockError("كمية غير صحيحة")
    row = cur.execute("SELECT name,type,stock FROM items WHERE id=?", (item_id,)).fetchone()
    if not row:
        raise StockError("العنصر غير موجود")
    name, kind, stock = row
    start = history_position(cur)
    if kind == "fixed":
        if stock is None:
            if line_id:
                cur.execute("""INSERT INTO stock_history(entity,entity_id,reason,receipt_item_id)
                               VALUES ('items',?,'sale',?)""", (item_id, line_id))
            return
        cur.execute("""UPDATE items SET stock=stock-?, available=(stock>?)
                       WHERE id=? AND stock>=?""", (qty, qty, item_id, qty))
        if not cur.rowcount:
            raise StockError(f"الكمية غير كافية لـ {name}")
    else:
        recipe = cur.execute("""SELECT ingredient_id,SUM(qty) FROM item_ingredients
                                WHERE item_id=? GROUP BY ingredient_id""", (item_id,)).fetchall()
        if not recipe:
            raise StockError(f"لا توجد وصفة لـ {name}")
        for ingredient, units in recipe:
            amount = units * qty
            if amount <= 0 or not math.isfinite(amount):
                raise StockError(f"وصفة غير صالحة لـ {name}")
            cur.execute("""UPDATE ingredients SET quantity=MAX(0,quantity-?)
                           WHERE id=? AND quantity>=?""", (amount, ingredient, amount - min(1e-9, amount * 1e-9)))
            if not cur.rowcount:
                raise StockError(f"الكمية غير كافية لـ {name}")
        cur.execute("""UPDATE items SET available=NOT EXISTS (
            SELECT 1 FROM item_ingredients r JOIN ingredients i ON i.id=r.ingredient_id
            WHERE r.item_id=? GROUP BY i.id HAVING SUM(r.qty)>i.quantity+1e-9)
            WHERE id=?""", (item_id, item_id))
    cur.execute("UPDATE stock_history SET reason=?,receipt_item_id=? WHERE id>?",
                ("sale" if line_id else "waste", line_id, start))


def restore_line(cur, line_id):
    row = cur.execute("SELECT item_id,name,qty FROM receipt_items WHERE id=?", (line_id,)).fetchone()
    if not row:
        return
    item_id, name, qty = row
    changes = cur.execute("""SELECT entity,entity_id,SUM(previous-current) FROM stock_history
                             WHERE receipt_item_id=? GROUP BY entity,entity_id""", (line_id,)).fetchall()
    if not changes:
        # Legacy receipts have no saved ingredient usage. Never guess a recipe.
        item = cur.execute("SELECT id FROM items WHERE type='fixed' AND " +
                           ("id=?" if item_id is not None else "name=?"),
                           (item_id if item_id is not None else name,)).fetchone()
        if not item:
            return
        changes = [("items", item[0], qty)]
    start = history_position(cur)
    for entity, key, amount in changes:
        if not amount:
            continue
        if entity == "ingredients":
            cur.execute("UPDATE ingredients SET quantity=quantity+? WHERE id=?", (amount, key))
        else:
            cur.execute("""UPDATE items SET stock=stock+?, available=1
                           WHERE id=? AND stock IS NOT NULL""", (amount, key))
    if any(change[0] == "ingredients" for change in changes):
        cur.execute("""UPDATE items SET available=NOT EXISTS (
            SELECT 1 FROM item_ingredients r JOIN ingredients i ON i.id=r.ingredient_id
            WHERE r.item_id=? GROUP BY i.id HAVING SUM(r.qty)>i.quantity+1e-9)
            WHERE id=? AND type='recipe'""", (item_id, item_id))
    cur.execute("UPDATE stock_history SET reason='reversal',receipt_item_id=? WHERE id>?",
                (line_id, start))

def edit_line(cur, line_id, qty, price):
    row = cur.execute("SELECT item_id,qty FROM receipt_items WHERE id=?", (line_id,)).fetchone()
    if not row or not math.isfinite(qty) or not math.isfinite(price) or qty <= 0 or price < 0:
        raise StockError("بيانات غير صالحة")
    if qty != row[1]:
        # A legacy fixed-stock line needs an opening balance for future reversals.
        if not cur.execute("SELECT 1 FROM stock_history WHERE receipt_item_id=?", (line_id,)).fetchone():
            cur.execute("""INSERT INTO stock_history(entity,entity_id,previous,current,reason,receipt_item_id)
                           SELECT 'items',id,?,0,'legacy',? FROM items
                           WHERE id=? AND type='fixed' AND stock IS NOT NULL""", (row[1], line_id, row[0]))
            if not cur.rowcount and not cur.execute(
                    "SELECT 1 FROM items WHERE id=? AND type='fixed'", (row[0],)).fetchone():
                raise StockError("لا تتوفر بيانات الوصفة الأصلية")
        restore_line(cur, line_id)
        deduct(cur, row[0], qty, line_id)
    cur.execute("UPDATE receipt_items SET qty=?,price=? WHERE id=?", (qty, price, line_id))
