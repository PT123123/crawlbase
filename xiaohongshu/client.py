"""只读页面 DOM；不调用站内 API，不导出 cookie，不切换档位。"""
from __future__ import annotations

import json
import random
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4

from harvest.bridge_client import BridgeClient, BridgeError
from harvest.config import load_config
from harvest.safety import Limits, Safety, human_sleep
from .database import Database, DEFAULT_DB
from .jobs import JobStopped
from .policy import InteractiveSafety

ROOT = Path(__file__).resolve().parent
HOME = 'https://www.xiaohongshu.com/explore'
STATE_ID = 'xhs-research'  # 所有关键词共用风控、登录与运行历史
EXTRACT = (ROOT / 'extract.js').read_text(encoding='utf-8')
WAIT_READY = (ROOT / 'wait_ready.js').read_text(encoding='utf-8')


class ResearchError(RuntimeError):
    def __init__(self, code, message, exit_code=1):
        super().__init__(message)
        self.code, self.exit_code = code, exit_code


def note_url(value):
    p = urlsplit(value)
    if p.scheme != 'https' or p.hostname != 'www.xiaohongshu.com' or not p.path.startswith(('/explore/', '/search_result/')):
        raise ValueError('请提供 www.xiaohongshu.com 的 HTTPS 笔记完整链接（保留分享参数）')
    return value


def merge_comments(old, new, limit):
    def key(c):
        return c.get('id') or (c.get('author'), c['text'], c.get('date'), c.get('root_id'), c.get('parent_id'))
    seen = {key(c): c for c in old}
    for c in new:
        identity = key(c)
        if identity not in seen:
            old.append(c)
            seen[identity] = c
        elif c.get('relation_source') == 'page_state_target':
            # 滚动后 state 可能才补齐 targetComment，更新原记录而不重复计数。
            seen[identity].update(c)
    return old[:limit]


def comment_lines(comments):
    """按所属讨论分组；明确显示直接回复对象，绝不按相邻顺序猜关系。"""
    by_id = {c['id']: c for c in comments if c.get('id')}
    groups = {}
    for c in comments:
        groups.setdefault(c.get('root_id') or c.get('id') or 'unresolved', []).append(c)
    lines = []
    for root_id, group in groups.items():
        lines += ['', f'讨论串：{root_id}']
        for c in group:
            parent = by_id.get(c.get('parent_id'))
            if c.get('reply'):
                target = c.get('reply_to_author') or (parent or {}).get('author')
                relation = f'回复 {target or "对象未知"}（{c.get("parent_id") or "具体评论未确定"}）'
                if parent:
                    relation += f'，原话「{parent["text"]}」'
                elif c.get('parent_id'):
                    relation += '，被回复原文未加载'
            else:
                relation = '主评论' if c.get('relation_source') == 'top_level' else '关系未记录'
            lines += [f'- {c["author"]} [{c.get("id", "")}] · {relation}（点赞显示：{c["likes"]}，{c["date"]}）：{c["text"]}']
    return lines


class ResearchClient:
    def __init__(self, bridge=None, database=DEFAULT_DB, control=None):
        self.cfg = load_config()
        self.bridge = bridge or BridgeClient()
        self.safety = InteractiveSafety(Limits.from_dict(self.cfg.limits), self.cfg.state_dir)
        self.limits = self.safety.limits
        self.report = None
        self.store = Database(database)
        self.control = control
        from .relevance import Relevance, DEFAULT_GOAL, project_files
        job_goal = control.jobs.get(control.id)['params'].get('goal') if control else None
        project_goal, prompt = project_files(database)
        self.relevance = Relevance(self.store, job_goal or project_goal or DEFAULT_GOAL, prompt=prompt)

    def control_point(self):
        if getattr(self, 'control', None):
            self.control.checkpoint()

    def sleep(self):
        if getattr(self, 'control', None):
            self.control.sleep(random.uniform(*self.limits.step_delay_s))
        else:
            human_sleep(default=self.limits.step_delay_s)

    def action_pause(self):
        # 只在动作前保留短间隔；动作后按 DOM 加载状态等待。
        delay = random.uniform(1.5, 3.0)
        if getattr(self, 'control', None):
            self.control.sleep(delay)
        else:
            human_sleep(default=(1.5, 3.0))

    def checkpoint(self):
        if getattr(self, 'control', None) and self.report:
            notes = self.report['notes']
            completed = len(self.report.get('cards', [])) if self.report['action'] == 'search' and self.report['status'] == 'ok' else sum(bool(n.get('collection_complete')) for n in notes)
            self.control.progress(run_id=self.report['run_id'], notes_completed=completed,
                                  comments_collected=sum(len(n.get('comments', [])) for n in notes),
                                  skipped=len(self.report.get('skipped', [])),
                                  relevance_skipped=sum(s.get('reason') in ('irrelevant_title','irrelevant_body') for s in self.report.get('skipped', [])),
                                  notes_kept=sum(bool(n.get('collection_complete')) and not n.get('relevance_skipped') for n in notes),
                                  expansions=sum(e.get('status') == 'loaded' for e in self.report.get('events', [])))
        if getattr(self, 'store', None) is not None and self.report is not None:
            return self.store.save(self.report)

    def log(self, value):
        print(value, file=sys.stderr, flush=True)
        if getattr(self, 'control', None):
            self.control.log(value)

    def call(self, action, **params):
        self.control_point()
        if getattr(self, 'control', None):
            phases = {'navigate':'正在打开页面','eval':'正在读取页面','scroll':'正在滚动评论区','click':'正在展开回复','open':'正在打开登录页'}
            self.control.progress(phases.get(action, action))
        return self.bridge.call(2, action, {'port': self.cfg.port, 'url_contains': 'www.xiaohongshu.com', **params}).data

    def ensure_browser(self):
        self.control_point()
        if not self.bridge.status(self.cfg.port).get('debug_port_open'):
            self.bridge.launch(port=self.cfg.port, browser=self.cfg.browser, profile_mode='persistent', url=HOME)
            self.sleep()
        targets = self.bridge.status(self.cfg.port).get('targets', [])
        if not any(urlsplit(t.get('url', '')).hostname == 'www.xiaohongshu.com' for t in targets):
            self.call('open', url=HOME)
            self.sleep()

    def logged_in(self):
        cookies = self.bridge.cookies(port=self.cfg.port, urls=[HOME], include_values=False)
        return any(c.get('name') == 'web_session' and c.get('value') not in (None, '', '<0 chars>') for c in cookies)

    def check(self):
        self.ensure_browser()
        logged = self.logged_in()
        st = self.safety.load(STATE_ID)
        self.safety.record_login(st, logged)
        return {'logged_in': logged, 'profile_mode': 'persistent', 'port': self.cfg.port}

    def plan(self):
        st = self.safety.load(STATE_ID)
        due, reason = self.safety.should_run(st)
        return {'would_run': due, 'reason': reason, 'mode': 'interactive', 'daily_cap': None,
                'runs_today': st.runs_today(time.time()), 'state': str(self.safety._path(STATE_ID).resolve())}

    def read(self, *, mode=None, before=None, url=''):
        expression = EXTRACT
        if mode:
            options = {'mode': mode, 'before': before or [], 'path': urlsplit(url).path,
                       'search': '/search_result' == urlsplit(url).path,
                       'timeout_ms': 12000 if mode == 'page' else 6000}
            expression = WAIT_READY.replace('__EXTRACT__', EXTRACT).replace('__OPTIONS__', json.dumps(options, ensure_ascii=True))
        raw = self.call('eval', expression=expression).get('result')
        data = json.loads(raw) if isinstance(raw, str) else raw
        if not isinstance(data, dict):
            raise ResearchError('PARSE_ERROR', 'DOM 提取结果不是对象，停止采集')
        if data.get('blocked'):
            raise ResearchError('BLOCKED', '页面出现验证或访问限制，已停止；请人工检查', 5)
        if data.get('login'):
            raise ResearchError('NEEDS_LOGIN', '登录弹窗可见，请在专用 Edge 窗口登录后重试', 3)
        if getattr(self, 'control', None) and 'wait_ms' in data:
            self.control.progress(last_load_wait_ms=data['wait_ms'], pacing='adaptive')
        return data

    def navigate(self, url):
        self.action_pause()
        self.call('navigate', url=url, wait_until='domcontentloaded')
        return self.read(mode='page', url=url)

    def judge(self, stage, items):
        if not getattr(self, 'relevance', None):
            return {c['id']: {'decision': 'uncertain', 'score': 0, 'reason': '未启用判断'} for c in items}
        self.control_point()
        if self.control:
            self.control.progress('正在快速判断标题' if stage == 'title' else '正在判断正文是否值得采评论')
        results = self.relevance.evaluate(stage, items)
        self.control_point()
        for item in items:
            d = results[item['id']]
            self.log(f'{"标题" if stage == "title" else "正文"}判断：{item.get("title") or item["id"]} → {d["decision"]}；{d["reason"]}')
            if self.control:
                self.control.progress(last_decision=f'{item.get("title", "")}：{d["reason"]}', relevance_engine=d.get('engine'))
        return results

    def search(self, keyword, limit, exclude=None, search_scrolls=0):
        self.log(f'搜索：{keyword}')
        data = self.navigate('https://www.xiaohongshu.com/search_result?keyword=' + quote(keyword, safe='') + '&source=web_explore_feed')
        cards = []
        seen = set()
        if not data.get('cards'):
            raise ResearchError('EMPTY_DATA', '搜索页未提取到笔记，已停止，不重试或换档', 5)
        for screen in range(search_scrolls + 1):
            fresh = []
            for c in data['cards']:
                if c['id'] in seen:
                    continue
                seen.add(c['id'])
                note_url(c['url'])
                if c.get('media_type') != 'image':
                    if self.report is not None:
                        self.report['skipped'].append({**c, 'reason': 'video' if c.get('media_type') == 'video' else 'media_type_unknown'})
                elif c['id'] not in (exclude or set()):
                    fresh.append(c)
            decisions = self.judge('title', fresh) if fresh else {}
            for c in fresh:
                d = decisions[c['id']]
                if d['decision'] == 'skip':
                    if self.report is not None:
                        self.report['skipped'].append({**c, 'reason': 'irrelevant_title', 'judgment': d})
                else:
                    cards.append({**c, 'relevance': d} if getattr(self, 'relevance', None) else c)
            if len(cards) >= limit or screen == search_scrolls:
                break
            self.action_pause()
            self.call('scroll', delta_y=700)
            more = self.read(mode='cards', before=list(seen))
            if not more.get('cards'):
                raise ResearchError('EMPTY_DATA', '滚动后搜索卡片为空，停止采集', 5)
            if not any(c['id'] not in seen for c in more['cards']):
                break
            data = more
        return sorted(cards, key=lambda c: c.get('relevance', {}).get('score', 0), reverse=True)[:limit]

    def detail(self, card, comment_limit, scrolls, expand_replies=3):
        if card.get('media_type') != 'image':
            raise ResearchError('MEDIA_TYPE_UNKNOWN', '只进入已确认为图文的笔记；请先搜索获取类型', 2)
        self.log(f'读取笔记：{card.get("title") or card["url"]}')
        data = self.navigate(note_url(card['url']))
        note = {**card, **data['note'], 'url': data['url']}
        if not note['title'] and not note['text']:
            raise ResearchError('EMPTY_DATA', '笔记正文为空，已停止，不重试或换档', 5)
        if urlsplit(data['url']).path.rsplit('/', 1)[-1] != urlsplit(card['url']).path.rsplit('/', 1)[-1]:
            raise ResearchError('TARGET_CHANGED', '笔记地址发生变化，请确认浏览器页面后再采集')
        comments = merge_comments([], note['comments'], comment_limit)
        self.report['notes'].append(note)
        note['comments'] = comments
        self.checkpoint()
        decision = self.judge('body', [note])[note['id']]
        note['relevance'] = decision
        if decision['decision'] == 'skip':
            note.update(collection_complete=True, relevance_skipped=True, comments_scope='正文判为无关，保留首屏证据，不继续展开或滚动评论')
            self.report.setdefault('skipped', []).append({**card, 'reason': 'irrelevant_body', 'judgment': decision})
            self.checkpoint()
            return note
        if getattr(self, 'relevance', None):
            # 正文推理期间评论可能加载完成，重新取当前 DOM 再选择展开控件。
            data = self.read()
            if data['url'] != note['url']:
                raise ResearchError('TARGET_CHANGED', '正文判断期间页面地址变化，停止采集')
            comments = merge_comments(comments, data['note']['comments'], comment_limit)
            note['comments'] = comments
            self.checkpoint()
        clicks = 0
        attempted = set()

        def expand(data):
            nonlocal comments, clicks
            while clicks < expand_replies and len(comments) < comment_limit:
                button = next((b for b in data.get('expanders', [])
                               if (b['root_id'], b['text']) not in attempted), None)
                if button is None:
                    break
                attempted.add((button['root_id'], button['text']))
                before = len(comments)
                event = {'at': datetime.now().astimezone().isoformat(), 'note_id': card.get('id') or urlsplit(card['url']).path.rsplit('/', 1)[-1],
                         'kind': 'expand_replies', 'root_id': button['root_id'], 'label': button['text'], 'status': 'attempted'}
                self.report.setdefault('events', []).append(event)
                self.checkpoint()
                self.log(f'展开回复：{button["text"]}')
                self.action_pause()
                self.call('click', selector=button['selector'], mode='mouse')
                clicks += 1
                data = self.read(mode='comments', before=[c.get('id') or c['text'] for c in comments])
                if data['url'] != note['url']:
                    raise ResearchError('TARGET_CHANGED', '展开回复时页面地址变化，停止采集')
                comments = merge_comments(comments, data['note']['comments'], comment_limit)
                note['comments'] = comments
                event.update(status='loaded' if len(comments) > before else 'no_progress',
                             new_comments=len(comments) - before)
                self.log(f'展开后新增 {len(comments) - before} 条评论')
                self.checkpoint()
                if len(comments) == before:
                    break
            return data

        data = expand(data)
        for scroll_index in range(scrolls):
            if len(comments) >= comment_limit or not data.get('comment_scroller') or data.get('no_comments'):
                break
            self.action_pause()
            self.log(f'滚动评论区：{scroll_index + 1}/{scrolls}')
            self.call('scroll', selector='.note-scroller', delta_y=650)
            data = self.read(mode='comments', before=[c.get('id') or c['text'] for c in comments])
            count = len(comments)
            comments = merge_comments(comments, data['note']['comments'], comment_limit)
            note['comments'] = comments
            self.checkpoint()
            data = expand(data)
            if len(comments) == count:
                break
        note['comments_loaded'] = len(comments)
        note['reply_expansion_clicks'] = clicks
        note['collection_complete'] = True
        note['comments_scope'] = f'已加载评论及有限展开回复（点击 {clicks} 次）；受评论数/滚动/点击上限约束，不代表全部评论'
        self.checkpoint()
        return note

    def run(self, action, *, keyword='', url='', notes=5, comments=20, scrolls=2, expand_replies=3, exclude=None, search_scrolls=0):
        self.report = None
        self.control_point()
        if not 1 <= notes <= 5 or not 1 <= comments <= 50 or not 0 <= scrolls <= 3 or not 0 <= expand_replies <= 5:
            raise ValueError('notes 限 1..5，comments 限 1..50，scrolls 限 0..3，expand-replies 限 0..5')
        if action == 'note':
            note_url(url)
        elif not keyword.strip():
            raise ValueError('关键词不能为空')
        lock = self.safety.acquire_run_lock()
        if not lock:
            raise ResearchError('BUSY', 'harvest 正在运行，稍后再试', 2)
        st = self.safety.load(STATE_ID)
        started = False
        try:
            # 与已有小红书订阅共用冷却和登录门禁，不绕过旧状态。
            for feed in self.cfg.feeds:
                if feed.platform == 'xiaohongshu':
                    other = self.safety.load(feed.id)
                    limits = Limits.from_dict(self.cfg.limits_for(feed))
                    if other.is_cooling(time.time()) or other.is_suspended(time.time(), limits.max_blocks_per_day):
                        raise ResearchError('BLOCKED', f'{feed.id} 正在冷却或停机，禁止研究采集', 5)
            due, reason = self.safety.should_run(st)
            if not due and not reason.startswith('needs_login'):
                raise ResearchError('SKIPPED', reason, 5 if reason.startswith(('cooling', 'suspended')) else 2)
            self.ensure_browser()
            logged = self.logged_in()
            self.safety.record_login(st, logged)
            if not logged:
                raise ResearchError('NEEDS_LOGIN', '请在专用 Edge 窗口登录；之后持久复用', 3)
            due, reason = self.safety.should_run(st)
            if not due:
                raise ResearchError('SKIPPED', reason, 2)
            self.safety.record_run_start(st)
            started = True
            self.report = {'run_id': uuid4().hex, 'keyword': keyword, 'action': action, 'started_at': datetime.now().astimezone().isoformat(),
                           'tier': 2, 'status': 'running', 'cards': [], 'notes': [], 'skipped': [],
                           'limitations': ['小样本选购线索；评论可能含推广，点赞数不等于质量',
                                           '正文仅提取文字，图片与视频内容未转录；未读取所有评论']}
            self.checkpoint()
            if action == 'note':
                # 单篇链接也要先从已加载卡片确认类型，不能打开后才发现是视频。
                nid = urlsplit(url).path.rsplit('/', 1)[-1]
                match = next((c for c in self.read().get('cards', []) if c.get('id') == nid), None)
                if not match or match.get('media_type') == 'unknown':
                    raise ResearchError('MEDIA_TYPE_UNKNOWN', '当前卡片中无法确认笔记类型，请先搜索；未打开该链接', 2)
                if match.get('media_type') == 'video':
                    self.report['skipped'].append({**match, 'reason': 'video'})
                    cards = []
                else:
                    cards = [match]
            else:
                cards = self.search(keyword, notes, exclude=exclude, search_scrolls=search_scrolls)
                self.report['cards'] = cards
            if getattr(self, 'control', None):
                self.control.progress(notes_total=len(cards))
            if action != 'search':
                for index, card in enumerate(cards):
                    self.control_point()
                    if getattr(self, 'control', None):
                        self.control.progress('正在读取笔记', note_index=index+1, notes_total=len(cards),
                                              current_note=card.get('title') or card.get('id'))
                    self.detail(card, comments, scrolls, expand_replies)
            self.control_point()
            self.report['status'] = 'ok'
            self.safety.record_success(st, len(self.report['notes']))
            return self.report
        except JobStopped:
            if self.report is not None:
                self.report['status'] = 'stopped'
            raise
        except (ResearchError, BridgeError) as exc:
            if started:
                if exc.code in ('BLOCKED', 'CHALLENGE_DETECTED', 'EMPTY_DATA', 'HTTP_ERROR') or exc.exit_code == 5:
                    self.safety.record_block(st)
                elif exc.code == 'NEEDS_LOGIN':
                    self.safety.record_login(st, False)
                else:
                    self.safety.record_error(st, str(exc))
            if self.report is not None:
                self.report.update(status='partial', error={'code': exc.code, 'message': str(exc)})
            raise
        except Exception as exc:
            if started:
                self.safety.record_error(st, str(exc))
            if self.report is not None:
                self.report.update(status='partial', error={'code': 'RUNTIME_ERROR', 'message': str(exc)})
            raise
        finally:
            try:
                if self.report is not None and self.report.get('status') == 'running':
                    self.report['status'] = 'interrupted'
                self.checkpoint()
            finally:
                self.safety.release_run_lock(lock)


def save_report(report, database=DEFAULT_DB):
    return Database(database).save(report)
