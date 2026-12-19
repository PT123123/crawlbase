"""用户启动的持续调研；每批提交 SQLite，风控或错误直接交给调用方结束。"""
import json
import time


def completed_ids(store):
    found = set()
    with store.connect() as db:
        for row in db.execute('SELECT report_json FROM runs'):
            report = json.loads(row[0] or '{}')
            found.update(n['id'] for n in report.get('notes', [])
                         if n.get('id') and n.get('collection_complete'))
    return found


def live_queries(control, fallback):
    # 关键词队列以任务参数为准，每批开始前重读一次，控制台的改动下一批即生效。
    row = control.jobs.get(control.id)
    queries = ((row or {}).get('params') or {}).get('queries')
    return queries if isinstance(queries, list) and queries else fallback


def collect_continuously(client, control, queries, **limits):
    batch = total_notes = total_comments = empty = 0
    while True:
        control.checkpoint()
        updated = live_queries(control, queries)
        if updated != queries:
            queries = updated
            control.log('关键词队列已更新，从下一批按新队列执行：' + ' / '.join(queries))
        keyword = queries[batch % len(queries)]
        batch += 1
        control.progress('持续采集：开始下一批', continuous=True, waiting=False,
                         batch_number=batch, keyword=keyword, notes_completed=0,
                         comments_collected=0, notes_total=0, current_note='',
                         total_notes=total_notes, total_comments=total_comments)
        control.log(f'持续采集第 {batch} 批：{keyword}')
        report = client.run('research', keyword=keyword, exclude=completed_ids(client.store),
                            search_scrolls=3, **limits)
        count = sum(not n.get('relevance_skipped') for n in report['notes'])
        total_notes += count
        total_comments += sum(len(n.get('comments', [])) for n in report['notes'] if not n.get('relevance_skipped'))
        empty = empty + 1 if not count else 0
        # 一轮关键词无新增后延长等待，避免循环刷新同一结果页。
        delay = 120 if empty >= len(queries) else 10
        control.progress('持续采集：等待下一批' if count else '持续采集：暂无新图文，等待继续搜索',
                         waiting=True, batches_completed=batch, total_notes=total_notes,
                         total_comments=total_comments, next_batch_at=time.time()+delay)
        control.log(f'第 {batch} 批已落库：保留 {count} 篇；{delay} 秒后继续')
        control.sleep(delay)
