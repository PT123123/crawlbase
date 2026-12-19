import time
import unittest

from xiaohongshu import perf


class PerfTests(unittest.TestCase):
    def setUp(self):
        self._window = perf.WINDOW
        perf.reset()

    def tearDown(self):
        perf.WINDOW = self._window
        perf.reset()

    def test_window_keeps_last_n(self):
        perf.WINDOW = 3  # 快照 deque 按首个样本时的 WINDOW 建环，先改再打点。
        for i in range(5):
            perf.begin('/api/fake')
            perf.set_bytes(i * 10)
            perf.set_status(200)
            time.sleep(0.002)
            perf.finish()
        snap = perf.snapshot()
        entry = snap['endpoints']['/api/fake']
        self.assertEqual(entry['count'], 3)
        self.assertEqual(entry['bytes_last'], 40)
        self.assertLessEqual(entry['last_ms'], entry['max_ms'])
        self.assertGreaterEqual(entry['p95_ms'], entry['p50_ms'])

    def test_steps_and_excluded_context(self):
        perf.begin('/api/fake')
        with perf.span('a'):
            time.sleep(0.002)
        with perf.span('b'):
            pass
        perf.set_status(200)
        perf.finish()
        perf.begin(None)  # 不入窗的请求（如 /api/timings）不得产生样本
        with perf.span('a'):
            pass
        perf.finish()
        snap = perf.snapshot()
        entry = snap['endpoints']['/api/fake']
        self.assertEqual(entry['count'], 1)
        self.assertIn('a', entry['steps'])
        self.assertIn('b', entry['steps'])
        self.assertGreaterEqual(entry['steps']['a']['last_ms'], 1.0)
        self.assertNotIn('/other', snap['endpoints'])

    def test_marks_outside_request_are_noop(self):
        with perf.span('a'):
            pass
        perf.finish()
        perf.set_bytes(10)
        self.assertEqual(perf.snapshot()['endpoints'], {})


if __name__ == '__main__':
    unittest.main()
