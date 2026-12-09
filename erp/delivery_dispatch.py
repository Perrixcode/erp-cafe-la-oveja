"""Planificación de despacho basada en la primera recepción de una comanda abierta."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import sqlite3

from erp.domain import DomainError


def initialize(store):
    with store.connect() as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS dispatch_kitchen_changes (
                id INTEGER PRIMARY KEY, effective_at TEXT NOT NULL, minutes INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS dispatch_kitchen_time ON dispatch_kitchen_changes(effective_at);
            CREATE TABLE IF NOT EXISTS dispatch_modes (
                source_key TEXT PRIMARY KEY, mode TEXT NOT NULL, promised_at TEXT
            );
        """)


def capture(db, payload, scope, observed):
    """Capture identities independently of the production reader's product filter."""
    restaurant, local = str(scope['restaurant_id']), str(scope['local_id'])
    db.execute('UPDATE dispatch_open_sources SET active=0 WHERE restaurant=? AND local=? AND active=1', (restaurant, local))
    for order in payload['data']:
        order_id = order.get('orderId')
        if type(order_id) not in (int, str) or not str(order_id).strip():
            continue
        if str(order.get('restaurantId', restaurant)) != restaurant or str(order.get('localNumber', local)) != local:
            continue
        key = json.dumps([restaurant, local, str(order_id)], ensure_ascii=False, separators=(',', ':'))
        db.execute("""
            INSERT INTO dispatch_open_sources(source_key, first_seen, restaurant, local, active)
            VALUES (?, COALESCE((SELECT first_seen FROM received_orders WHERE source_key=?), ?), ?, ?, 1)
            ON CONFLICT(source_key) DO UPDATE SET active=1
        """, (key, key, observed, restaurant, local))


def setting(db, at):
    row = db.execute("""
        SELECT minutes FROM dispatch_kitchen_changes WHERE effective_at <= ?
        ORDER BY effective_at DESC, id DESC LIMIT 1
    """, (at,)).fetchone()
    return row[0] if row else 25


def change_minutes(store, minutes):
    if type(minutes) is not int or not 0 <= minutes <= 1440:
        raise DomainError('Ingresa un tiempo de cocina entre 0 y 1440 minutos.')
    with store.connect() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute('INSERT INTO dispatch_kitchen_changes(effective_at,minutes) VALUES(?,?)',
                   (datetime.now(timezone.utc).isoformat(), minutes))
    return {'minutes': minutes}


def sources(path):
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='dispatch_open_sources'").fetchone():
            return []
        return db.execute("""
            SELECT source_key, first_seen FROM dispatch_open_sources
            WHERE active=1
            ORDER BY first_seen, source_key
        """).fetchall()


def classify(store, path, data):
    key, mode = data.get('source_key'), data.get('mode')
    if mode not in ('immediate', 'scheduled', 'pickup', 'review'):
        raise DomainError('Modalidad inválida.')
    if key not in dict(sources(path)):
        raise DomainError('La comanda ya no está en la última lectura.')
    promised = data.get('promised_at') if mode == 'scheduled' else None
    if promised is not None:
        try:
            instant = datetime.fromisoformat(promised)
            if instant.utcoffset() is None:
                raise ValueError()
            promised = instant.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError):
            raise DomainError('Hora de entrega inválida.') from None
    with store.connect() as db:
        db.execute("""
            INSERT INTO dispatch_modes VALUES(?,?,?) ON CONFLICT(source_key)
            DO UPDATE SET mode=excluded.mode,promised_at=excluded.promised_at
        """, (key, mode, promised))
    return {'mode': mode}


def board(store, path):
    orders = []
    with store.connect() as db:
        db.execute('BEGIN')
        current = setting(db, datetime.now(timezone.utc).isoformat())
        for key, first_seen in sources(path):
            minutes = setting(db, first_seen)
            mode, promised = db.execute(
                'SELECT mode,promised_at FROM dispatch_modes WHERE source_key=?', (key,)
            ).fetchone() or ('review', None)
            departure = None
            if mode == 'immediate':
                departure = datetime.fromisoformat(first_seen) + timedelta(minutes=minutes)
            elif mode == 'scheduled' and promised:
                departure = datetime.fromisoformat(promised) - timedelta(minutes=30)
            orders.append({'source_key': key, 'order_id': json.loads(key)[2], 'received_at': first_seen,
                           'mode': mode, 'promised_at': promised, 'minutes': minutes,
                           'departure': departure.isoformat() if departure else None})
    return {'minutes': current, 'orders': orders}
