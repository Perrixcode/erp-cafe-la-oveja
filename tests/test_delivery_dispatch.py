from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from erp import delivery_dispatch as dispatch
from erp.store import Store
from erp.toteat_inbox import Inbox


class DispatchTimingTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'reader.sqlite3'
        self.inbox = Inbox(self.path)
        self.store = Store(Path(directory.name) / 'erp.sqlite3')
        dispatch.initialize(self.store)

    def receive(self, *ids):
        orders = [{'orderId': i, 'channel': 'pos', 'document': {'line': []}} for i in ids]
        self.inbox.apply({'ok': True, 'data': orders}, {'restaurant_id': 'DEMO', 'local_id': '1'}, set())
        return dispatch.board(self.store, self.path)['orders']

    def classify(self, order, mode, promised=None):
        dispatch.classify(self.store, self.path, {'source_key': order['source_key'],
                          'mode': mode, 'promised_at': promised})

    def test_repeated_and_new_order_after_change(self):
        first, = self.receive(101)
        self.classify(first, 'immediate')
        original, = self.receive(101)
        dispatch.change_minutes(self.store, 40)
        first, second = self.receive(101, 102)
        self.classify(second, 'immediate')
        first, second = self.receive(101, 102)
        self.assertEqual(first, original)
        for row, minutes in [(first, 25), (second, 40)]:
            actual = datetime.fromisoformat(row['departure']) - datetime.fromisoformat(row['received_at'])
            self.assertEqual(actual, timedelta(minutes=minutes))
        self.receive()
        restored, = self.receive(101)
        self.assertEqual(restored, original)

    def test_scheduled_order_requires_promised_time_and_supports_correction(self):
        order, = self.receive(201)
        self.assertIsNone(order['departure'])
        self.classify(order, 'scheduled')
        self.assertIsNone(self.receive(201)[0]['departure'])
        for promised, expected in [('14:00', '16:30'), ('14:20', '16:50')]:
            self.classify(order, 'scheduled', '2026-12-09T' + promised + ':00-03:00')
            dispatch.change_minutes(self.store, 40)
            self.assertEqual(self.receive(201)[0]['departure'], '2026-12-09T' + expected + ':00+00:00')
