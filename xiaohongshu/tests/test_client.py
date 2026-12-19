import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from harvest.safety import Limits, Safety
from xiaohongshu.client import ResearchClient, ResearchError, STATE_ID, merge_comments, note_url, comment_lines


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client = ResearchClient.__new__(ResearchClient)
        self.client.cfg = SimpleNamespace(feeds=[], port=9222)
        self.client.safety = Safety(Limits(), Path(self.tmp.name))
        self.client.limits = self.client.safety.limits
        self.client.report = None
        self.client.ensure_browser = Mock()
        self.client.logged_in = Mock(return_value=True)
        self.client.log = Mock()
        self.client.bridge = Mock()

    def test_empty_search_cools_all_keywords(self):
        self.client.navigate = Mock(return_value={'cards': []})
        with self.assertRaises(ResearchError) as cm:
            self.client.run('research', keyword='电烙铁')
        self.assertEqual(cm.exception.code, 'EMPTY_DATA')
        with self.assertRaises(ResearchError) as cm:
            self.client.run('research', keyword='换个关键词')
        self.assertEqual(cm.exception.code, 'SKIPPED')
        self.assertEqual(self.client.navigate.call_count, 1)
        self.assertFalse((Path(self.tmp.name) / '.run.lock').exists())

    def test_login_gate_never_navigates(self):
        self.client.logged_in.return_value = False
        self.client.navigate = Mock()
        with self.assertRaises(ResearchError) as cm:
            self.client.run('research', keyword='电烙铁')
        self.assertEqual(cm.exception.code, 'NEEDS_LOGIN')
        self.client.navigate.assert_not_called()
        self.assertTrue(self.client.safety.load(STATE_ID).needs_login)

    def test_blocked_comment_read_retains_partial_note(self):
        card = {'id': 'abc', 'url': 'https://www.xiaohongshu.com/explore/abc', 'title': '工具', 'media_type': 'image'}
        self.client.search = Mock(return_value=[card])
        self.client.navigate = Mock(return_value={'url': card['url'], 'comment_scroller': True,
            'note': {'title': '工具', 'text': '正文', 'comments': [{'author': '甲', 'text': '建议T12'}]}})
        self.client.call = Mock()
        self.client.read = Mock(side_effect=ResearchError('BLOCKED', '验证码', 5))
        with patch('xiaohongshu.client.human_sleep'):
            with self.assertRaises(ResearchError):
                self.client.run('research', keyword='工具')
        self.assertEqual(self.client.report['status'], 'partial')
        self.assertEqual(self.client.report['notes'][0]['comments'][0]['text'], '建议T12')
        self.assertEqual(self.client.safety.load(STATE_ID).last_status, 'blocked')

    def test_deduplicate_comments_preserves_distinct_authors(self):
        a = {'author': '甲', 'text': 'T12', 'date': '今天'}
        b = {'author': '乙', 'text': 'T12', 'date': '今天'}
        self.assertEqual(merge_comments([a], [a, b], 20), [a, b])

    def test_later_read_resolves_reply_without_duplicate(self):
        old = [{'id': 'c', 'text': '回答', 'relation_source': 'unresolved'}]
        new = [{'id': 'c', 'text': '回答', 'parent_id': 'b', 'relation_source': 'page_state_target'}]
        merged = merge_comments(old, new, 20)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]['parent_id'], 'b')

    def test_reject_foreign_urls(self):
        for url in ('https://evil.test/explore/abc', 'http://www.xiaohongshu.com/explore/abc',
                    'https://www.xiaohongshu.com.evil.test/explore/abc'):
            with self.assertRaises(ValueError):
                note_url(url)

    def test_browser_relaunch_keeps_persistent_profile(self):
        del self.client.ensure_browser
        self.client.cfg.browser = 'edge'
        self.client.bridge.status.side_effect = [
            {'debug_port_open': False},
            {'targets': [{'url': 'https://www.xiaohongshu.com/explore'}]},
        ]
        with patch('xiaohongshu.client.human_sleep'):
            self.client.ensure_browser()
        self.client.bridge.launch.assert_called_once_with(
            port=9222, browser='edge', profile_mode='persistent',
            url='https://www.xiaohongshu.com/explore')

    def test_video_filtered_before_navigation(self):
        video = {'id': 'v', 'url': 'https://www.xiaohongshu.com/explore/v', 'media_type': 'video'}
        image = {'id': 'i', 'url': 'https://www.xiaohongshu.com/explore/i', 'media_type': 'image'}
        self.client.navigate = Mock(return_value={'cards': [video, image]})
        self.client.report = {'skipped': []}
        self.assertEqual(self.client.search('工具', 5), [image])
        self.assertEqual(self.client.report['skipped'][0]['reason'], 'video')
        self.client.navigate.reset_mock()
        with self.assertRaises(ResearchError):
            self.client.detail(video, 20, 2)
        self.client.navigate.assert_not_called()

    def test_all_video_search_does_not_trigger_block(self):
        self.client.navigate = Mock(return_value={'cards': [
            {'id': 'v', 'url': 'https://www.xiaohongshu.com/explore/v', 'media_type': 'video'}]})
        self.assertEqual(self.client.search('工具', 5), [])

    def test_render_reply_to_reply_uses_direct_target(self):
        base = {'likes': '1', 'date': '今天', 'root_id': 'a'}
        comments = [dict(base, id='a', author='甲', text='问题', reply=False, relation_source='top_level'),
                    dict(base, id='b', author='乙', text='回答', reply=True, parent_id='a'),
                    dict(base, id='c', author='丙', text='追问', reply=True, parent_id='b')]
        rendered = '\n'.join(comment_lines(comments))
        self.assertIn('回复 乙（b），原话「回答」', rendered)
        self.assertNotIn('回复 甲（b）', rendered)

    def test_expand_click_adds_reply_and_preserves_target(self):
        card = {'id': 'n', 'url': 'https://www.xiaohongshu.com/explore/n', 'media_type': 'image'}
        initial = {'url': card['url'], 'note': {'title': '工具', 'text': '正文', 'comments': [
            {'id': 'a', 'author': '甲', 'text': '问题'}]},
            'expanders': [{'root_id': 'a', 'text': '展开5条回复', 'selector': '[data-crawlbase-expand="reply-0"]'}]}
        loaded = {'url': card['url'], 'note': {'comments': [
            {'id': 'b', 'author': '乙', 'text': '回答', 'parent_id': 'a', 'root_id': 'a', 'relation_source': 'page_state_target'}]}}
        self.client.report = {'notes': []}
        self.client.navigate = Mock(return_value=initial)
        self.client.read = Mock(return_value=loaded)
        self.client.call = Mock()
        with patch('xiaohongshu.client.human_sleep'):
            note = self.client.detail(card, 20, 0, expand_replies=1)
        self.client.call.assert_called_once_with('click', selector='[data-crawlbase-expand="reply-0"]', mode='mouse')
        self.assertEqual(note['reply_expansion_clicks'], 1)
        self.assertEqual(note['comments'][1]['parent_id'], 'a')
        self.assertEqual(self.client.report['events'][0]['status'], 'loaded')

    def test_expansion_stops_on_no_progress(self):
        card = {'id': 'n', 'url': 'https://www.xiaohongshu.com/explore/n', 'media_type': 'image'}
        data = {'url': card['url'], 'note': {'title': '工具', 'text': '正文', 'comments': []},
                'expanders': [{'root_id': 'a', 'text': '展开5条回复', 'selector': '#expand'}]}
        self.client.report = {'notes': []}
        self.client.navigate = Mock(return_value=data)
        self.client.read = Mock(return_value=data)
        self.client.call = Mock()
        with patch('xiaohongshu.client.human_sleep'):
            self.client.detail(card, 20, 0, expand_replies=5)
        self.assertEqual(self.client.call.call_count, 1)
        self.assertEqual(self.client.report['events'][0]['status'], 'no_progress')


if __name__ == '__main__':
    unittest.main()
