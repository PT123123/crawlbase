import unittest
from unittest.mock import Mock, patch

from xiaohongshu.client import ResearchClient, ResearchError
from xiaohongshu.continuous import collect_continuously
from xiaohongshu.jobs import JobStopped


class ContinuousTests(unittest.TestCase):
    def test_keeps_running_after_batch_and_stop_interrupts_wait(self):
        client, control = Mock(), Mock()
        control.jobs.get.return_value = {'params': {}}
        client.run.return_value = {'notes': [{'comments': [1, 2]}]}
        control.sleep.side_effect = [None, JobStopped()]
        with patch('xiaohongshu.continuous.completed_ids', return_value={'old'}):
            with self.assertRaises(JobStopped):
                collect_continuously(client, control, ['first', 'second'], notes=5)
        self.assertEqual(client.run.call_count, 2)
        self.assertEqual(client.run.call_args.kwargs['keyword'], 'second')
        self.assertEqual(client.run.call_args.kwargs['exclude'], {'old'})
        self.assertEqual(control.progress.call_args.kwargs['total_comments'], 4)

    def test_queue_edits_apply_from_next_batch(self):
        client, control = Mock(), Mock()
        control.jobs.get.side_effect = [{'params': {'queries': ['a']}},
                                        {'params': {'queries': ['a', '电烙铁 200元 推荐']}}]
        client.run.return_value = {'notes': []}
        control.sleep.side_effect = [None, JobStopped()]
        with patch('xiaohongshu.continuous.completed_ids', return_value=set()):
            with self.assertRaises(JobStopped):
                collect_continuously(client, control, ['a'])
        self.assertEqual([c.kwargs['keyword'] for c in client.run.call_args_list], ['a', '电烙铁 200元 推荐'])
        logged = [c.args[0] for c in control.log.call_args_list if c.args]
        self.assertTrue(any('关键词队列已更新' in m and '电烙铁 200元 推荐' in m for m in logged))

    def test_risk_stops_without_retry(self):
        client, control = Mock(), Mock()
        control.jobs.get.return_value = {'params': {}}
        client.run.side_effect = ResearchError('BLOCKED', 'captcha', 5)
        with patch('xiaohongshu.continuous.completed_ids', return_value=set()):
            with self.assertRaises(ResearchError):
                collect_continuously(client, control, ['query'])
        client.run.assert_called_once()
        control.sleep.assert_not_called()

    def test_known_cards_do_not_open_and_are_not_empty_page(self):
        client = ResearchClient.__new__(ResearchClient)
        client.log = Mock()
        client.report = None
        client.navigate = Mock(return_value={'cards': [
            {'id': 'old', 'media_type': 'image', 'url': 'https://www.xiaohongshu.com/explore/old'}]})
        self.assertEqual(client.search('query', 5, exclude={'old'}), [])
