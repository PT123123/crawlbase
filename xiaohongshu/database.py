"""SQLite 增量证据库：当前记录 + 不可变采集观察，关系未知时不猜测。"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import perf

DEFAULT_DB = Path(__file__).resolve().parent / 'data' / 'xiaohongshu.sqlite3'

SCHEMA = '''
CREATE TABLE IF NOT EXISTS runs (
 id TEXT PRIMARY KEY, keyword TEXT NOT NULL, action TEXT, started_at TEXT,
 status TEXT, limitations_json TEXT NOT NULL, error_json TEXT, report_json TEXT);
CREATE TABLE IF NOT EXISTS notes (
 id TEXT PRIMARY KEY, url TEXT, title TEXT, author TEXT, content TEXT,
 media_type TEXT, likes TEXT, comment_total TEXT, first_seen TEXT, last_seen TEXT);
CREATE TABLE IF NOT EXISTS run_notes (
 run_id TEXT REFERENCES runs(id), note_id TEXT REFERENCES notes(id),
 PRIMARY KEY(run_id,note_id));
CREATE TABLE IF NOT EXISTS comments (
 note_id TEXT REFERENCES notes(id), id TEXT, author TEXT, content TEXT,
 likes TEXT, date_label TEXT, is_reply INTEGER, root_id TEXT, parent_id TEXT,
 reply_to_author TEXT, reply_to_user_id TEXT, relation_source TEXT,
 first_seen TEXT, last_seen TEXT, PRIMARY KEY(note_id,id));
CREATE INDEX IF NOT EXISTS comments_root ON comments(note_id,root_id);
CREATE INDEX IF NOT EXISTS comments_parent ON comments(note_id,parent_id);
CREATE TABLE IF NOT EXISTS observations (
 id INTEGER PRIMARY KEY, run_id TEXT REFERENCES runs(id),
 note_id TEXT, comment_id TEXT, observed_at TEXT, digest TEXT, payload_json TEXT,
 UNIQUE(run_id,note_id,comment_id,digest));
CREATE TABLE IF NOT EXISTS events (
 id INTEGER PRIMARY KEY, run_id TEXT REFERENCES runs(id), note_id TEXT,
 occurred_at TEXT, kind TEXT, payload_json TEXT, digest TEXT,
 UNIQUE(run_id,digest));
PRAGMA user_version=1;
CREATE TABLE IF NOT EXISTS relevance_inputs (
 input_hash TEXT PRIMARY KEY, prompt_hash TEXT, stage TEXT, note_id TEXT,
 title TEXT, payload_json TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS relevance_decisions (
 id INTEGER PRIMARY KEY, input_hash TEXT REFERENCES relevance_inputs(input_hash),
 decision TEXT, score INTEGER, reason TEXT, engine TEXT, elapsed_ms INTEGER, created_at TEXT);
CREATE INDEX IF NOT EXISTS relevance_cache ON relevance_decisions(input_hash,id);
'''


def packed(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def digest(value):
    return hashlib.sha256(packed(value).encode('utf-8')).hexdigest()


class Database:
    def __init__(self, path=DEFAULT_DB):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(SCHEMA)
            columns = {r[1] for r in db.execute('PRAGMA table_info(comments)')}
            for name, kind in [('dom_order', 'INTEGER'), ('dom_depth', 'INTEGER'), ('dom_root_id', 'TEXT')]:
                if name not in columns:
                    db.execute(f'ALTER TABLE comments ADD COLUMN {name} {kind}')
            db.execute('PRAGMA user_version=2')

    @contextmanager
    def connect(self):
        with perf.span('db_connect'):
            db = sqlite3.connect(self.path, timeout=15)
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA journal_mode=WAL')
        try:
            with db:
                yield db
        finally:
            db.close()

    def relevance_input(self, key, version, stage, payload):
        with self.connect() as db:
            db.execute('INSERT OR IGNORE INTO relevance_inputs VALUES (?,?,?,?,?,?,?)',
                       (key, version, stage, payload['id'], payload.get('title', ''), packed(payload),
                        datetime.now().astimezone().isoformat()))

    def relevance_cached(self, key):
        with self.connect() as db:
            row = db.execute("SELECT decision,score,reason,engine FROM relevance_decisions WHERE input_hash=? AND engine!='unavailable' ORDER BY id DESC LIMIT 1", (key,)).fetchone()
            return dict(row) if row else None

    def relevance_save(self, key, decision, engine, elapsed_ms):
        with self.connect() as db:
            db.execute('INSERT INTO relevance_decisions(input_hash,decision,score,reason,engine,elapsed_ms,created_at) VALUES (?,?,?,?,?,?,?)',
                       (key, decision['decision'], decision['score'], decision['reason'], engine, elapsed_ms,
                        datetime.now().astimezone().isoformat()))

    def relevance_recent(self, limit=30):
        with self.connect() as db:
            with perf.span('query'):
                return [dict(r) for r in db.execute('''SELECT d.*,i.note_id,i.title,i.stage FROM relevance_decisions d
                    JOIN relevance_inputs i ON i.input_hash=d.input_hash ORDER BY d.id DESC LIMIT ?''', (limit,))]

    def save(self, report):
        run_id = report.get('run_id') or digest({k: report.get(k) for k in ('keyword', 'action', 'started_at')})
        report['run_id'] = run_id
        now = datetime.now().astimezone().isoformat()
        with self.connect() as db:
            db.execute('''INSERT INTO runs VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                status=excluded.status,limitations_json=excluded.limitations_json,error_json=excluded.error_json,
                report_json=excluded.report_json''',
                (run_id, report.get('keyword', ''), report.get('action'), report.get('started_at'),
                 report.get('status'), packed(report.get('limitations', [])), packed(report.get('error')), packed(report)))
            # 搜索卡片也是证据；只更新摘要，不能用未读正文覆盖已采集正文。
            for card in report.get('cards', []):
                nid = card.get('id') or urlsplit(card['url']).path.rsplit('/', 1)[-1]
                db.execute('''INSERT INTO notes VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    url=excluded.url,title=CASE WHEN excluded.title!='' THEN excluded.title ELSE notes.title END,
                    author=CASE WHEN excluded.author!='' THEN excluded.author ELSE notes.author END,
                    media_type=COALESCE(excluded.media_type,notes.media_type),likes=excluded.likes,last_seen=excluded.last_seen''',
                    (nid,card.get('url'),card.get('title',''),card.get('author',''),'',card.get('media_type'),
                     str(card.get('likes','')),None,now,now))
                db.execute('INSERT OR IGNORE INTO run_notes VALUES (?,?)', (run_id,nid))
            for note in report.get('notes', []):
                nid = note.get('id') or urlsplit(note['url']).path.rsplit('/', 1)[-1]
                db.execute('''INSERT INTO notes VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                    url=excluded.url,title=excluded.title,author=excluded.author,content=excluded.content,
                    media_type=COALESCE(excluded.media_type,notes.media_type),likes=excluded.likes,
                    comment_total=excluded.comment_total,last_seen=excluded.last_seen''',
                    (nid, note.get('url'), note.get('title', ''), note.get('author', ''), note.get('text', ''),
                     note.get('media_type'), str(note.get('likes', '')), note.get('comment_total'), now, now))
                db.execute('INSERT OR IGNORE INTO run_notes VALUES (?,?)', (run_id, nid))
                for c in note.get('comments', []):
                    cid = c.get('id') or 'synthetic:' + digest([c.get(k) for k in ('author', 'text', 'date', 'root_id')])
                    previous = db.execute('SELECT * FROM comments WHERE note_id=? AND id=?', (nid, cid)).fetchone()
                    source = c.get('relation_source', 'legacy_unknown')
                    relation = {k: c.get(k) for k in ('root_id', 'parent_id', 'reply_to_author', 'reply_to_user_id')}
                    # 后续局部 DOM 看不到关系时，保留先前从 targetComment 明确读到的关系。
                    if previous and previous['relation_source'] == 'page_state_target' and source != 'page_state_target':
                        relation = {k: previous[k] for k in relation}
                        source = previous['relation_source']
                    db.execute('''INSERT INTO comments
                        (note_id,id,author,content,likes,date_label,is_reply,root_id,parent_id,
                         reply_to_author,reply_to_user_id,relation_source,first_seen,last_seen)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(note_id,id) DO UPDATE SET author=excluded.author,content=excluded.content,
                        likes=excluded.likes,date_label=excluded.date_label,is_reply=excluded.is_reply,
                        root_id=excluded.root_id,parent_id=excluded.parent_id,reply_to_author=excluded.reply_to_author,
                        reply_to_user_id=excluded.reply_to_user_id,relation_source=excluded.relation_source,last_seen=excluded.last_seen''',
                        (nid, cid, c.get('author', ''), c.get('text', ''), str(c.get('likes', '')), c.get('date', ''),
                         int(bool(c.get('reply'))), relation['root_id'], relation['parent_id'], relation['reply_to_author'],
                         relation['reply_to_user_id'], source, previous['first_seen'] if previous else now, now))
                    db.execute('''UPDATE comments SET dom_order=COALESCE(?,dom_order),
                        dom_depth=COALESCE(?,dom_depth),dom_root_id=COALESCE(?,dom_root_id)
                        WHERE note_id=? AND id=?''',
                        (c.get('dom_order'), c.get('dom_depth'), c.get('dom_root_id'), nid, cid))
                    db.execute('''INSERT OR IGNORE INTO observations
                        (run_id,note_id,comment_id,observed_at,digest,payload_json) VALUES (?,?,?,?,?,?)''',
                        (run_id, nid, cid, now, digest(c), packed(c)))
            for event in report.get('events', []):
                db.execute('''INSERT OR IGNORE INTO events
                    (run_id,note_id,occurred_at,kind,payload_json,digest) VALUES (?,?,?,?,?,?)''',
                    (run_id, event.get('note_id'), event.get('at', now), event.get('kind'), packed(event), digest(event)))
        return {'database': str(self.path), 'run_id': run_id}

    def summary(self):
        with self.connect() as db:
            with perf.span('query'):
                result = {t: db.execute(f'SELECT count(*) FROM {t}').fetchone()[0]
                          for t in ('notes', 'comments', 'runs', 'observations', 'events')}
                result['resolved_replies'] = db.execute("SELECT count(*) FROM comments WHERE parent_id IS NOT NULL").fetchone()[0]
                result['unknown_relations'] = db.execute("SELECT count(*) FROM comments WHERE relation_source IN ('legacy_unknown','unresolved')").fetchone()[0]
                return result

    def notes(self, query='', limit=100, offset=0):
        pattern = '%' + query + '%'
        with self.connect() as db:
            with perf.span('query'):
                return [dict(r) for r in db.execute('''SELECT n.*,
                    (SELECT count(*) FROM comments c WHERE c.note_id=n.id) AS loaded_comments
                    FROM notes n WHERE n.title LIKE ? OR n.content LIKE ? OR n.author LIKE ?
                    OR EXISTS(SELECT 1 FROM run_notes rn JOIN runs r ON r.id=rn.run_id
                              WHERE rn.note_id=n.id AND r.keyword LIKE ?)
                    ORDER BY n.last_seen DESC,n.id LIMIT ? OFFSET ?''', (pattern, pattern, pattern, pattern, limit, offset))]

    def note(self, nid):
        with self.connect() as db:
            with perf.span('note_row'):
                note = db.execute('SELECT * FROM notes WHERE id=?', (nid,)).fetchone()
            if note is None:
                return None
            result = dict(note)
            with perf.span('comments'):
                result['comments'] = [dict(r) for r in db.execute('SELECT * FROM comments WHERE note_id=? ORDER BY COALESCE(dom_order,2147483647),first_seen,rowid', (nid,))]
            with perf.span('runs'):
                result['runs'] = [dict(r) for r in db.execute('SELECT r.* FROM runs r JOIN run_notes rn ON r.id=rn.run_id WHERE rn.note_id=? ORDER BY started_at DESC', (nid,))]
            with perf.span('events'):
                result['events'] = [dict(r) for r in db.execute('SELECT * FROM events WHERE note_id=? ORDER BY id DESC LIMIT 100', (nid,))]
            with perf.span('observations'):
                result['observations'] = [dict(r) for r in db.execute('SELECT * FROM observations WHERE note_id=? ORDER BY id DESC LIMIT 100', (nid,))]
            with perf.span('relevance'):
                result['relevance'] = [dict(r) for r in db.execute('''SELECT d.*,i.stage FROM relevance_decisions d
                    JOIN relevance_inputs i ON i.input_hash=d.input_hash WHERE i.note_id=? ORDER BY d.id DESC LIMIT 10''', (nid,))]
            return result

    def runs(self):
        with self.connect() as db:
            with perf.span('query'):
                return [dict(r) for r in db.execute('SELECT * FROM runs ORDER BY started_at DESC LIMIT 100')]

    def import_legacy(self, folder):
        imported = []
        for path in sorted(Path(folder).glob('*/evidence.json')):
            report = json.loads(path.read_text(encoding='utf-8'))
            imported.append(self.save(report))
        return {'files': len(imported), 'summary': self.summary(), 'database': str(self.path)}
