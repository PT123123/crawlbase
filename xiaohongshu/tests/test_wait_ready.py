import json
import shutil
import subprocess
import unittest

from xiaohongshu.client import WAIT_READY


@unittest.skipUnless(shutil.which('node'), 'Node required for browser wait logic')
class ReadyTests(unittest.TestCase):
    def run_wait(self, mode='page', transition=0, blocked=False):
        data = {'url': 'https://www.xiaohongshu.com/explore/n', 'blocked': False,
                'login': False, 'cards': [], 'expanders': [], 'no_comments': False,
                'note': {'title': 'iron', 'text': 'body', 'comment_total': '2', 'comments': []}}
        options = {'mode': mode, 'before': ['old'] if mode == 'comments' else [],
                   'path': '/explore/n', 'search': False, 'timeout_ms': 6000}
        setup = ('let tick=0; globalThis.performance={now:()=>tick};'
                 'globalThis.setTimeout=(fn,ms)=>{tick+=ms;fn();};'
                 'globalThis.location={pathname:"/explore/n"};'
                 'globalThis.document={querySelector:()=>true};'
                 f'const base={json.dumps(data)};')
        extract = ('(() => {const d=structuredClone(base);'
                   f'd.blocked={str(blocked).lower()} && tick>=600;'
                   f'd.note.comments=tick>={transition}?[{{id:"new"}}]:[{{id:"old"}}];return d;}})()')
        expression = WAIT_READY.replace('__EXTRACT__', extract).replace('__OPTIONS__', json.dumps(options))
        proc = subprocess.run([shutil.which('node'), '--input-type=module'],
                              input=setup+'console.log(JSON.stringify(await '+expression+'));',
                              capture_output=True, text=True, check=True)
        return json.loads(proc.stdout)

    def test_ready_page_returns_early(self):
        self.assertEqual(self.run_wait()['wait_ms'], 1200)

    def test_delayed_reply_waits_for_change_and_stability(self):
        result = self.run_wait(mode='comments', transition=2400)
        self.assertEqual(result['wait_ms'], 3000)
        self.assertEqual(result['note']['comments'][0]['id'], 'new')

    def test_no_new_reply_has_bounded_wait(self):
        self.assertEqual(self.run_wait(mode='comments', transition=99999)['wait_ms'], 6000)

    def test_challenge_returns_immediately(self):
        result = self.run_wait(mode='comments', transition=99999, blocked=True)
        self.assertTrue(result['blocked'])
        self.assertNotIn('wait_ms', result)
