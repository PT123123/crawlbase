import tempfile
import time
import unittest
from pathlib import Path
from harvest.safety import FeedState, Limits
from xiaohongshu.policy import InteractiveSafety


class InteractivePolicyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.policy=InteractiveSafety(Limits(),Path(self.tmp.name))
        self.now=time.time()

    def test_manual_start_has_no_scheduled_interval_or_daily_run_cap(self):
        state=FeedState('interactive',runs=[self.now]*100,last_success_at=self.now)
        self.assertEqual(self.policy.should_run(state,now=self.now),(True,'interactive'))

    def test_actual_block_cooldown_and_suspension_are_preserved(self):
        state=FeedState('interactive',blocks=[self.now],cooling_until=self.now+3600)
        self.assertFalse(self.policy.should_run(state,now=self.now)[0])
        self.assertFalse(self.policy.should_run(state,now=self.now,force=True)[0])
        state.blocks.append(self.now)
        state.cooling_until=None
        self.assertTrue(self.policy.should_run(state,now=self.now)[1].startswith('suspended'))

    def test_login_and_disabled_still_block(self):
        state=FeedState('interactive',needs_login=True)
        self.assertFalse(self.policy.should_run(state)[0])
        state.needs_login=False
        self.assertFalse(self.policy.should_run(state,enabled=False)[0])
