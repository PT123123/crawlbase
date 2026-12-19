import json
import tempfile
import unittest
from pathlib import Path

from xiaohongshu.database import Database


def report():
    return {'run_id': 'run1', 'keyword': '电烙铁', 'action': 'research', 'started_at': '2026-10-23T22:00:00+08:00',
            'status': 'running', 'limitations': [], 'notes': [{'id': 'n1', 'title': '工具', 'text': '正文',
            'url': 'https://www.xiaohongshu.com/explore/n1', 'comments': [
                {'id': 'a', 'author': '甲', 'text': '问题', 'root_id': 'a', 'relation_source': 'top_level'},
                {'id': 'b', 'author': '乙', 'text': '回答', 'reply': True, 'root_id': 'a', 'parent_id': 'a', 'relation_source': 'page_state_target'},
                {'id': 'c', 'author': '丙', 'text': '追问', 'reply': True, 'root_id': 'a', 'parent_id': 'b', 'relation_source': 'page_state_target'}]}]}


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = Database(Path(self.tmp.name) / 'data.sqlite3')

    def test_append_deduplicate_and_keep_reply_to_reply(self):
        d = report()
        self.store.save(d)
        self.store.save(d)
        self.assertEqual(self.store.summary()['comments'], 3)
        self.assertEqual(self.store.summary()['observations'], 3)
        d['notes'][0]['comments'][1]['text'] = '更新的回答'
        d['status'] = 'ok'
        self.store.save(d)
        self.assertEqual(self.store.summary()['observations'], 4)
        n = self.store.note('n1')
        self.assertEqual(n['comments'][2]['parent_id'], 'b')
        self.assertEqual(n['comments'][2]['root_id'], 'a')
        self.assertEqual(n['runs'][0]['status'], 'ok')

    def test_unresolved_later_read_does_not_destroy_known_target(self):
        d = report()
        self.store.save(d)
        d['notes'][0]['comments'][2].update(parent_id=None, root_id=None, relation_source='unresolved')
        self.store.save(d)
        self.assertEqual(self.store.note('n1')['comments'][2]['parent_id'], 'b')

    def test_search_cards_are_visible_without_erasing_collected_body(self):
        d=report()
        self.store.save(d)
        self.store.save({'run_id':'search','keyword':'工具','action':'search','status':'ok',
            'cards':[{'id':'n1','url':'https://www.xiaohongshu.com/explore/n1','title':'工具'},
                     {'id':'n2','url':'https://www.xiaohongshu.com/explore/n2','title':'新卡片'}]})
        self.assertEqual(self.store.summary()['notes'],2)
        self.assertEqual(self.store.note('n1')['content'],'正文')
        self.assertEqual(self.store.note('n2')['content'],'')

    def test_missing_parent_is_retained_without_fake_comment(self):
        d = report()
        d['notes'][0]['comments'][2]['parent_id'] = 'missing'
        self.store.save(d)
        self.assertEqual(self.store.summary()['comments'], 3)
        self.assertEqual(self.store.note('n1')['comments'][2]['parent_id'], 'missing')

    def test_page_floor_and_vertical_order_survive_reopen(self):
        d = report()
        d['notes'][0]['comments'][0].update(dom_order=2, dom_depth=0, dom_root_id='a')
        d['notes'][0]['comments'][1].update(dom_order=0, dom_depth=1, dom_root_id='a')
        d['notes'][0]['comments'][2].update(dom_order=1, dom_depth=1, dom_root_id='a')
        self.store.save(d)
        reopened = Database(self.store.path).note('n1')['comments']
        self.assertEqual([c['id'] for c in reopened], ['b', 'c', 'a'])
        self.assertEqual(reopened[1]['dom_root_id'], 'a')
        self.assertEqual(reopened[1]['parent_id'], 'b')

    def test_old_duplicate_files_import_once_and_keep_unknown_relations(self):
        d = report()
        d.pop('run_id')
        d['notes'][0]['comments'] = [{'id': 'old', 'author': '甲', 'text': '历史回复', 'reply': True}]
        for folder in ('first', 'duplicate'):
            p = Path(self.tmp.name) / folder
            p.mkdir()
            (p / 'evidence.json').write_text(json.dumps(d), encoding='utf-8')
        self.store.import_legacy(self.tmp.name)
        self.store.import_legacy(self.tmp.name)
        self.assertEqual(self.store.summary()['runs'], 1)
        self.assertEqual(self.store.summary()['comments'], 1)
        c = self.store.note('n1')['comments'][0]
        self.assertIsNone(c['parent_id'])
        self.assertEqual(c['relation_source'], 'legacy_unknown')

    def test_save_is_transactional_and_search_uses_parameters(self):
        self.store.save(report())
        self.assertEqual(len(self.store.notes('电烙铁')), 1)
        self.assertEqual(self.store.notes("' OR 1=1 --"), [])
        broken = report()
        broken['run_id'] = 'broken'
        broken['notes'][0]['comments'][0]['reply'] = object()
        with self.assertRaises(TypeError):
            self.store.save(broken)
        self.assertEqual(self.store.summary()['runs'], 1)
