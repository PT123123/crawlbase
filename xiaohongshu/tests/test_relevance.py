import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from xiaohongshu.client import ResearchClient
from xiaohongshu.database import Database
from xiaohongshu.relevance import Relevance, project_files


class RelevanceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = Database(Path(folder.name)/'test.db')

    def test_exact_inputs_cached_but_changed_goal_or_body_rejudged(self):
        runner = Mock(return_value={'decisions':[{'id':'x','decision':'skip','score':10,'reason':'无选购信息'}]})
        judge = Relevance(self.store, 'buy iron', runner)
        item = {'id':'x','title':'日记','text':'内容'}
        judge.evaluate('body',[item])
        judge.evaluate('body',[item])
        self.assertEqual(runner.call_count,1)
        judge.evaluate('body',[{**item,'text':'改变'}])
        Relevance(self.store,'buy mouse',runner).evaluate('body',[item])
        self.assertEqual(runner.call_count,3)

    def test_bad_model_ids_never_skip_and_no_repeated_failures(self):
        runner=Mock(return_value={'decisions':[{'id':'wrong','decision':'skip','score':0,'reason':'bad'}]})
        judge=Relevance(self.store,runner=runner)
        result=judge.evaluate('title',[{'id':'x','title':'maybe'}])
        self.assertEqual(result['x']['decision'],'uncertain')
        self.assertEqual(result['x']['engine'],'unavailable')
        judge.evaluate('title',[{'id':'y','title':'another'}])
        runner.assert_called_once()
        self.assertEqual(len(self.store.relevance_recent()),2)

    def test_inputs_are_committed_before_model_call(self):
        def runner(prompt):
            with self.store.connect() as db:
                self.assertEqual(db.execute('SELECT count(*) FROM relevance_inputs').fetchone()[0],1)
            payload=json.loads(prompt.split('输入：\n')[-1])
            self.assertEqual(payload['items'][0]['title'],'title')
            return {'decisions':[{'id':'x','decision':'keep','score':90,'reason':'useful'}]}
        Relevance(self.store,runner=runner).evaluate('title',[{'id':'x','title':'title'}])

    def test_title_skip_prevents_opening_and_chooses_high_value(self):
        client=ResearchClient.__new__(ResearchClient)
        client.log=Mock();client.report={'skipped':[]};client.control=None
        client.relevance=Relevance(self.store,runner=Mock(return_value={'decisions':[
            {'id':'x','decision':'skip','score':5,'reason':'纯日记'},
            {'id':'y','decision':'keep','score':95,'reason':'求推荐'}]}))
        client.navigate=Mock(return_value={'cards':[
            {'id':'x','title':'日记','media_type':'image','url':'https://www.xiaohongshu.com/explore/x'},
            {'id':'y','title':'买什么','media_type':'image','url':'https://www.xiaohongshu.com/explore/y'}]})
        self.assertEqual([c['id'] for c in client.search('iron',5)],['y'])
        self.assertEqual(client.report['skipped'][0]['reason'],'irrelevant_title')

    def test_body_skip_preserves_evidence_without_click_or_scroll(self):
        client=ResearchClient.__new__(ResearchClient)
        client.log=Mock();client.report={'notes':[]};client.control=None;client.store=self.store
        client.relevance=Relevance(self.store,runner=Mock(return_value={'decisions':[
            {'id':'x','decision':'skip','score':5,'reason':'正文只是收纳教程'}]}))
        card={'id':'x','title':'收纳','media_type':'image','url':'https://www.xiaohongshu.com/explore/x'}
        client.navigate=Mock(return_value={'url':card['url'],'note':{'title':'收纳','text':'3D打印架','comments':[]}})
        client.call=Mock()
        note=client.detail(card,20,2,3)
        client.call.assert_not_called()
        self.assertTrue(note['relevance_skipped'])
        self.assertEqual(self.store.note('x')['content'],'3D打印架')

class ProjectFilesTests(unittest.TestCase):
    def test_goal_and_prompt_loaded_from_database_adjacent_project(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / '课题'
            (project / 'data').mkdir(parents=True)
            db = project / 'data' / 'x.sqlite3'
            (project / 'goal.txt').write_text('测试研究目标', encoding='utf-8')
            (project / 'relevance_prompt.txt').write_text('项目提示词', encoding='utf-8')
            goal, prompt = project_files(db)
            self.assertEqual(goal, '测试研究目标')
            self.assertEqual(prompt, project / 'relevance_prompt.txt')
            judge = Relevance(Database(db), goal, runner=Mock(return_value={'decisions': []}), prompt=prompt)
            self.assertEqual(judge.goal, '测试研究目标')
            self.assertEqual(judge.prompt, '项目提示词')

    def test_missing_project_files_fall_back_to_package_defaults(self):
        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / 'data' / 'x.sqlite3'
            db.parent.mkdir(parents=True)
            goal, prompt = project_files(db)
            self.assertEqual(goal, '')
            self.assertEqual(Path(prompt).resolve(), (Path(__file__).resolve().parent.parent / 'relevance_prompt.txt').resolve())
