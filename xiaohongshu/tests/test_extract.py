"""在本地空白页面验证真实 JS，不访问小红书或加载用户 profile。"""
import os
import unittest
from pathlib import Path

from xiaohongshu.client import EXTRACT


class DOMTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        exe = Path(os.environ.get('ProgramFiles(x86)', 'C:/Program Files (x86)')) / 'Microsoft/Edge/Application/msedge.exe'
        if not exe.exists():
            raise unittest.SkipTest('需要本机 Edge 进行离线 DOM 测试')
        from playwright.sync_api import sync_playwright
        cls.pw = sync_playwright().start()
        cls.browser = cls.pw.chromium.launch(executable_path=str(exe), headless=True)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()

    def test_direct_target_can_be_another_reply_or_missing_comment(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        comment = lambda cid, author, content, sub='': f'<div class="comment-item {sub}" id="comment-{cid}"><div class="author"><a class="name">{author}</a></div><div class="content">{content}</div></div>'
        page.set_content('<div class="note-container"><div class="parent-comment">' +
            comment('a', '甲', '问题') + '<div class="reply-container">' +
            comment('b', '乙', '回答', 'comment-item-sub') + comment('c', '丙', '追问', 'comment-item-sub') +
            comment('d', '丁', '回复未加载对象', 'comment-item-sub') +
            comment('e', '戊', '未知对象', 'comment-item-sub') + '</div></div></div>')
        page.evaluate('''() => { window.__INITIAL_STATE__ = {note:{noteDetailMap:{blank:{comments:{list:[
          {id:'a',subComments:[
            {id:'b',targetComment:{id:'a',userInfo:{nickname:'甲'}}},
            {id:'c',targetComment:{id:'b',userInfo:{nickname:'乙'}}},
            {id:'d',targetComment:{id:'missing',userInfo:{nickname:'未加载的人'}}}
          ]}
        ]}}}}}; }''')
        data = page.evaluate(EXTRACT)
        rows = {c['id']: c for c in data['note']['comments']}
        self.assertEqual(rows['comment-c']['parent_id'], 'comment-b')
        self.assertEqual(rows['comment-c']['root_id'], 'comment-a')
        self.assertEqual(rows['comment-c']['reply_to_author'], '乙')
        self.assertEqual(rows['comment-d']['parent_id'], 'comment-missing')
        self.assertIsNone(rows['comment-e']['parent_id'])
        self.assertEqual(rows['comment-e']['relation_source'], 'unresolved')
        self.assertEqual(rows['comment-c']['dom_order'], 2)
        self.assertEqual(rows['comment-c']['dom_root_id'], 'comment-a')
        self.assertEqual(rows['comment-c']['dom_depth'], 1)
        self.assertEqual(rows['comment-a']['dom_depth'], 0)

    def test_video_icon_classifies_card_without_opening(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_content('''<section class="note-item" data-note-id="v"><a class="cover" href="https://www.xiaohongshu.com/explore/v"><img><span class="play-icon"></span></a></section>
        <section class="note-item" data-note-id="i"><a class="cover" href="https://www.xiaohongshu.com/explore/i"><img></a></section>''')
        self.assertEqual([c['media_type'] for c in page.evaluate(EXTRACT)['cards']], ['video', 'image'])

    def test_expand_control_is_found_but_comment_text_is_not_clickable(self):
        page = self.browser.new_page()
        self.addCleanup(page.close)
        page.set_content('''<div class="note-container"><div class="parent-comment">
          <div class="comment-item" id="comment-a"><div class="content"><button>展开5条回复</button></div></div>
          <div class="show-more">展开 5 条回复</div>
        </div></div>''')
        controls = page.evaluate(EXTRACT)['expanders']
        self.assertEqual(len(controls), 1)
        self.assertEqual(controls[0]['root_id'], 'comment-a')
        page.locator(controls[0]['selector']).click()
