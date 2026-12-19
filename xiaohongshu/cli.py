import argparse
import json
import sys

from harvest.bridge_client import BridgeError
from .client import HOME, ResearchClient, ResearchError, save_report
from .database import Database, DEFAULT_DB
from .jobs import Jobs, JobControl, JobStopped


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8', errors='replace')
    p = argparse.ArgumentParser(description='小红书搜索、笔记与评论调研（第 2 档、持久登录）')
    p.add_argument('--db', default=str(DEFAULT_DB), help='SQLite 数据库路径')
    sub = p.add_subparsers(dest='action', required=True)
    for action in ('login', 'check', 'plan'):
        sp = sub.add_parser(action)
        if action != 'plan':
            sp.add_argument('--job-id', help=argparse.SUPPRESS)
    sub.add_parser('stats')
    imp = sub.add_parser('import-legacy', help='离线导入旧 evidence.json，重复导入不重复计数')
    imp.add_argument('--folder', default=str(DEFAULT_DB.parent.parent / 'out'))
    viewer = sub.add_parser('serve', help='启动本地数据库查看器，不发起采集')
    viewer.add_argument('--port', type=int, default=8766)
    for action in ('search', 'research', 'note'):
        sp = sub.add_parser(action)
        sp.add_argument('query', help='关键词；note 命令接受完整笔记 URL')
        sp.add_argument('--notes', type=int, default=5)
        sp.add_argument('--comments', type=int, default=20)
        sp.add_argument('--scrolls', type=int, default=2)
        sp.add_argument('--expand-replies', type=int, default=3, help='每篇最多点击展开回复次数，0..5')
        sp.add_argument('--job-id', help=argparse.SUPPRESS)
        sp.add_argument('--continuous', action='store_true', help='持续采集新图文，直到暂停、停止或出错')
    args = p.parse_args(argv)
    client = None
    jobs = control = None
    result = {'protocol': 'xiaohongshu/1', 'action': args.action, 'ok': False}
    code = 0
    try:
        if args.action in ('research', 'search', 'note') or getattr(args, 'job_id', None):
            jobs = Jobs(args.db)
            job_id = getattr(args, 'job_id', None)
            if not job_id:
                params = {'query':args.query, 'notes':args.notes, 'comments':args.comments,
                          'scrolls':args.scrolls, 'expand_replies':args.expand_replies, 'continuous':args.continuous}
                job_id = jobs.create(args.action, params, preflight=False)['id']
            control = JobControl(jobs, job_id)
            control.checkpoint()
        if args.action == 'serve':
            from .viewer import serve
            serve(args.db, args.port)
            return 0
        if args.action == 'import-legacy':
            data = Database(args.db).import_legacy(args.folder)
        elif args.action == 'stats':
            data = Database(args.db).summary()
        else:
            client = ResearchClient(database=args.db, control=control)
        if args.action in ('import-legacy', 'stats'):
            pass
        elif args.action == 'plan':
            data = client.plan()
        elif args.action == 'login':
            client.ensure_browser()
            data = client.check()
            if not data['logged_in']:
                client.call('navigate', url=HOME)
                data['hint'] = '请在 Edge 扫码登录，然后运行 python -m xiaohongshu check；登录态持久保存'
        elif args.action == 'check':
            data = client.check()
        elif getattr(args, 'continuous', False):
            from .continuous import collect_continuously
            params = jobs.get(control.id)['params']
            data = collect_continuously(client, control, params.get('queries') or [args.query],
                                        notes=args.notes, comments=args.comments, scrolls=args.scrolls,
                                        expand_replies=args.expand_replies)
        else:
            data = client.run(args.action, keyword='' if args.action == 'note' else args.query,
                              url=args.query if args.action == 'note' else '', notes=args.notes,
                              comments=args.comments, scrolls=args.scrolls, expand_replies=args.expand_replies)
        if control and args.action in ('check','login'):
            control.progress(logged_in=bool(data.get('logged_in')))
        result.update(ok=True, data=data)
    except JobStopped as exc:
        result.update(ok=True, data={'status':'stopped', 'message':str(exc)})
    except (ResearchError, BridgeError) as exc:
        code = exc.exit_code or 1
        result['error'] = {'code': exc.code, 'message': str(exc)}
    except ValueError as exc:
        code = 2
        result['error'] = {'code': 'BAD_REQUEST', 'message': str(exc)}
    except Exception as exc:
        code = 1
        result['error'] = {'code': 'RUNTIME_ERROR', 'message': f'{type(exc).__name__}: {exc}'}
    if client and client.report is not None:
        try:
            result['artifacts'] = save_report(client.report, args.db)
        except Exception as exc:
            code = 1
            result.update(ok=False, error={'code': 'DATABASE_ERROR', 'message': str(exc)})
    if control:
        status = 'completed' if code == 0 else ('blocked' if code in (2,5) else 'needs_login' if code == 3 else 'failed')
        if result.get('data', {}).get('status') == 'stopped':
            status = 'stopped'
        elif args.action in ('login','check') and result.get('data', {}).get('logged_in') is False:
            status = 'needs_login'
        jobs.finish(control.id, status, result.get('error', {}).get('message'))
    print(json.dumps(result, ensure_ascii=False))
    return code
