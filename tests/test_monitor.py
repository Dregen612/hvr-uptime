import contextlib
import datetime
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

import monitor


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / 'state.txt'
        self.now = 2000000000
        self.good = ('live', 1, 'live')
        self.bad = ('notlive', 1, 'notlive')

    def run_check(self, readings, now=None):
        return monitor.check(self.state, self.now if now is None else now, readings=readings)

    def test_healthy_suspect_down_repeat_and_recovery(self):
        with patch.object(monitor, 'notify', return_value=True) as send:
            self.assertTrue(self.run_check(self.good))
            self.assertEqual(self.state.read_text(), 'up 0 0\n')
            self.assertTrue(self.run_check(self.bad))
            self.assertEqual(self.state.read_text(), f'suspect {self.now} 0\n')
            self.assertTrue(self.run_check(self.bad, self.now + 1))
            self.assertEqual(send.call_count, 1)
            self.assertTrue(self.run_check(self.bad, self.now + 3599))
            self.assertEqual(send.call_count, 1)
            self.assertTrue(self.run_check(self.bad, self.now + 3601))
            self.assertEqual(send.call_count, 2)
            self.assertTrue(self.run_check(self.good, self.now + 3602))
            self.assertEqual(send.call_count, 3)
            self.assertEqual(self.state.read_text(), 'up 0 0\n')

    def test_unknown_after_down_preserves_state(self):
        original = f'down {self.now - 10} {self.now - 5}\n'
        self.state.write_text(original)
        with patch.object(monitor, 'notify') as send:
            self.assertFalse(self.run_check(('unknown', None, 'unknown')))
            self.assertEqual(self.state.read_text(), original)
            send.assert_not_called()

    def test_failed_alert_and_recovery_retry(self):
        self.state.write_text(f'suspect {self.now - 5} 0\n')
        with patch.object(monitor, 'notify', side_effect=[False, True, False, True]) as send:
            self.assertFalse(self.run_check(self.bad))
            self.assertEqual(self.state.read_text(), f'down {self.now - 5} 0\n')
            self.assertTrue(self.run_check(self.bad, self.now + 1))
            delivered = self.state.read_text()
            self.assertFalse(self.run_check(self.good, self.now + 2))
            self.assertEqual(self.state.read_text(), delivered)
            self.assertTrue(self.run_check(self.good, self.now + 3))
            self.assertEqual(send.call_count, 4)

    def test_public_live_overrides_stale_heartbeat(self):
        self.assertTrue(self.run_check(('notlive', 45, 'live')))
        self.assertEqual(self.state.read_text(), 'up 0 0\n')

    def test_fresh_heartbeat_is_positive_recovery(self):
        self.state.write_text(f'down {self.now - 10} {self.now - 5}\n')
        with patch.object(monitor, 'notify', return_value=True):
            self.assertTrue(self.run_check(('live', 1, 'unknown')))

    def test_heartbeat_validation(self):
        for body in [b'{}', b'bad', b'{"ts":"123","youtube":"live"}',
                     json.dumps({'ts': self.now + 301, 'youtube': 'live'}).encode(),
                     json.dumps({'ts': self.now, 'youtube': None}).encode(),
                     b'{"ts":NaN,"youtube":"live"}']:
            with self.subTest(body=body), patch.object(monitor, 'fetch', return_value=(200, body)):
                self.assertEqual(monitor.heartbeat(self.now), ('unknown', None))
        with patch.object(monitor, 'fetch', side_effect=OSError('offline')):
            self.assertEqual(monitor.heartbeat(self.now), ('unknown', None))

    def test_producer_youtube_values(self):
        for source, expected in [('live', 'live'), ('none', 'notlive'),
                                 ('upcoming', 'notlive'), ('notlive', 'notlive'),
                                 ('unknown', 'unknown')]:
            body = json.dumps({'ts': self.now, 'encoders': 1, 'youtube': source}).encode()
            with self.subTest(source=source), patch.object(monitor, 'fetch', return_value=(200, body)):
                self.assertEqual(monitor.heartbeat(self.now),
                                 (expected, None if source == 'unknown' else 0))

    def test_atomic_state_replacement_and_invalid_state(self):
        self.state.write_text('down 10 20\n')
        with patch.object(monitor.os, 'replace', side_effect=OSError('failed')):
            with self.assertRaises(OSError):
                monitor.save_state(self.state, 'up', 0, 0)
        self.assertEqual(self.state.read_text(), 'down 10 20\n')
        self.assertEqual(list(self.state.parent.iterdir()), [self.state])
        self.state.write_text('invalid state\n')
        with self.assertRaises(ValueError):
            self.run_check(self.good)
        self.assertEqual(self.state.read_text(), 'invalid state\n')

    def test_recovery_uses_channel_link(self):
        self.state.write_text(f'down {self.now - 10} {self.now - 5}\n')
        with patch.object(monitor, 'notify', return_value=True) as send:
            self.assertTrue(self.run_check(self.good))
            self.assertIn(monitor.PUBLIC, send.call_args.args[0])
            self.assertNotIn('same link', send.call_args.args[0])

    def test_receipt_for_real_evaluations_only(self):
        original_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, original_cwd)
        class Clock(datetime.datetime):
            date_value = datetime.datetime(2026, 12, 20, tzinfo=datetime.timezone.utc)
            @classmethod
            def now(cls, tz=None):
                return cls.date_value
        with patch.object(monitor.datetime, 'datetime', Clock), patch.object(monitor, 'check', return_value=False), patch.object(monitor.sys, 'argv', ['monitor.py']):
            self.assertEqual(monitor.main(), 1)
            receipt = Path('last-check.txt')
            self.assertEqual(receipt.read_text(), '2026-12-20 error\n')
            Clock.date_value = datetime.datetime(2026, 12, 21, tzinfo=datetime.timezone.utc)
            self.assertEqual(monitor.main(), 1)
            self.assertEqual(receipt.read_text(), '2026-12-21 error\n')
            with patch.object(monitor, 'check', return_value=True):
                self.assertEqual(monitor.main(), 0)
                self.assertEqual(receipt.read_text(), '2026-12-21 ok\n')
                with patch.object(Path, 'write_text', side_effect=AssertionError('receipt churn')):
                    self.assertEqual(monitor.main(), 0)
            with patch.object(monitor.sys, 'argv', ['monitor.py', '--dry-run']):
                Clock.date_value = datetime.datetime(2026, 12, 22, tzinfo=datetime.timezone.utc)
                self.assertEqual(monitor.main(), 1)
                self.assertEqual(receipt.read_text(), '2026-12-21 ok\n')

    def test_telegram_receipts_and_failures(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(monitor.notify('test'))
            self.assertFalse(monitor.notify('test', dry_run=True))
        failures = [(200, b'{"ok":false}'), (200, b'{"ok":true,"result":{}}'),
                    (403, b'{}'), (429, b'{}'), OSError('secret must not be printed')]
        with patch.dict(os.environ, {'TG_TOKEN': 'secret-token', 'TG_CHAT': 'secret-chat'}):
            for failure in failures:
                with self.subTest(failure=failure), patch.object(monitor, 'fetch', side_effect=failure if isinstance(failure, Exception) else None, return_value=None if isinstance(failure, Exception) else failure):
                    output = io.StringIO()
                    with contextlib.redirect_stdout(output):
                        self.assertFalse(monitor.notify('test'))
                    self.assertNotIn('secret', output.getvalue())
            with patch.object(monitor, 'fetch', return_value=(200, b'{"ok":true,"result":{"message_id":42}}')):
                self.assertTrue(monitor.notify('test'))

    def test_notification_test_isolated_and_labeled(self):
        original_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.addCleanup(os.chdir, original_cwd)
        Path('state.txt').write_text('down 1 2\n')
        Path('last-check.txt').write_text('receipt sentinel\n')
        with patch.object(monitor, 'notify', return_value=True) as send, patch.object(monitor, 'heartbeat', side_effect=AssertionError), patch.object(monitor, 'public_status', side_effect=AssertionError), patch.object(monitor.sys, 'argv', ['monitor.py', '--notification-test']):
            self.assertEqual(monitor.main(), 0)
            self.assertEqual(send.call_count, 2)
            for call in send.call_args_list:
                self.assertTrue(call.args[0].startswith('[TEST — no real outage]'))
            self.assertEqual(Path('state.txt').read_text(), 'down 1 2\n')
            self.assertEqual(Path('last-check.txt').read_text(), 'receipt sentinel\n')

    def test_notification_test_stops_on_failed_first_delivery(self):
        with patch.object(monitor, 'notify', return_value=False) as send:
            self.assertFalse(monitor.notification_test())
            self.assertEqual(send.call_count, 1)


if __name__ == '__main__':
    unittest.main()
