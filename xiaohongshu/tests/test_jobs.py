import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from xiaohongshu.jobs import Jobs, JobControl, JobError, JobStopped, REPO


def eventually(check, timeout=3):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(.01)
    return False


class JobsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.jobs = Jobs(Path(self.tmp.name) / 'db.sqlite3')

    def test_pause_waits_for_acknowledgment_then_resume(self):
        job = self.jobs.create('research', {'query':'工具'}, preflight=False)
        control = JobControl(self.jobs, job['id'])
        self.jobs.command(job['id'], 'pause')
        self.assertEqual(self.jobs.get(job['id'])['status'], 'pausing')
        reached = threading.Event()
        thread = threading.Thread(target=lambda: (control.checkpoint(), reached.set()), daemon=True)
        thread.start()
        try:
            self.assertTrue(eventually(lambda: self.jobs.get(job['id'])['status'] == 'paused'))
            self.assertFalse(reached.is_set())
            self.jobs.command(job['id'], 'resume')
            self.assertTrue(reached.wait(3))
            self.assertEqual(self.jobs.get(job['id'])['status'], 'running')
        finally:
            with self.jobs.store.connect() as db:
                db.execute("UPDATE jobs SET desired='stop' WHERE id=?", (job['id'],))
            thread.join(3)

    def test_stop_works_while_paused_and_never_runs_next_step(self):
        job = self.jobs.create('research', {'query':'工具'}, preflight=False)
        control = JobControl(self.jobs, job['id'])
        self.jobs.command(job['id'], 'pause')
        outcome = []
        def work():
            try:
                control.checkpoint()
                outcome.append('unwanted browser action')
            except JobStopped:
                outcome.append('stopped')
        worker = threading.Thread(target=work, daemon=True)
        worker.start()
        self.assertTrue(eventually(lambda: self.jobs.get(job['id'])['status'] == 'paused'))
        self.jobs.command(job['id'], 'stop')
        worker.join(3)
        self.assertEqual(outcome, ['stopped'])

    def test_only_one_job_and_unknown_id_cannot_control_current_job(self):
        job = self.jobs.create('check', {}, preflight=False)
        with self.assertRaises(JobError):
            self.jobs.create('check', {}, preflight=False)
        with self.assertRaises(JobError):
            self.jobs.command('not-the-job', 'stop')
        self.assertEqual(self.jobs.get(job['id'])['desired'], 'run')
        self.jobs.finish(job['id'], 'completed')
        self.jobs.create('check', {}, preflight=False)

    def test_safety_gate_rejects_start_without_spawning_process(self):
        with patch.object(self.jobs, 'gate', return_value={'allowed':False,'reason':'cooling'}), patch('xiaohongshu.jobs.subprocess.Popen') as spawn:
            with self.assertRaises(JobError):
                self.jobs.start('research', {'query':'工具'})
            spawn.assert_not_called()

    def test_invalid_params_and_claiming_twice(self):
        for params in ([], {'query':'工具','notes':100}, {'query':'工具','comments':True}):
            with self.assertRaises(JobError):
                self.jobs.create('research', params, preflight=False)
        job = self.jobs.create('check', {}, preflight=False)
        JobControl(self.jobs, job['id'])
        with self.assertRaises(JobError):
            JobControl(self.jobs, job['id'])

    def logs(self, job_id):
        with self.jobs.store.connect() as db:
            return [r['message'] for r in db.execute(
                'SELECT message FROM job_logs WHERE job_id=? ORDER BY id', (job_id,))]

    def test_create_records_keyword_queue_in_log(self):
        job = self.jobs.create('research', {'query':'电烙铁 推荐','continuous':True,
                                            'queries':['电烙铁 推荐','T12 焊台 推荐']}, preflight=False)
        self.assertEqual(job['params']['queries'], ['电烙铁 推荐','T12 焊台 推荐'])
        self.assertIn('T12 焊台 推荐', self.logs(job['id'])[-1])
        self.jobs.finish(job['id'], 'completed')
        solo = self.jobs.create('check', {}, preflight=False)
        self.assertFalse(any('任务已创建' in m for m in self.logs(solo['id'])))

    def test_update_queries_replaces_deduplicates_and_logs(self):
        job = self.jobs.create('research', {'query':'电烙铁 推荐','continuous':True,
                                            'queries':['电烙铁 推荐','电烙铁 鼠标维修 型号 推荐']}, preflight=False)
        updated = self.jobs.update_queries(job['id'], [' 电烙铁 推荐 ','电烙铁 200元 推荐','电烙铁 推荐'])
        self.assertEqual(updated['params']['queries'], ['电烙铁 推荐','电烙铁 200元 推荐'])
        self.assertIn('关键词队列已更新', self.logs(job['id'])[-1])
        self.assertIn('电烙铁 200元 推荐', self.logs(job['id'])[-1])

    def test_update_queries_rejects_invalid_input_and_finished_jobs(self):
        job = self.jobs.create('research', {'query':'电烙铁 推荐'}, preflight=False)
        for bad in ([], '电烙铁', ['ok', ''], [201 * '长'], ['a'] * 21):
            with self.assertRaises(JobError):
                self.jobs.update_queries(job['id'], bad)
        self.jobs.finish(job['id'], 'completed')
        with self.assertRaises(JobError):
            self.jobs.update_queries(job['id'], ['新关键词'])
        with self.assertRaises(JobError) as ctx:
            self.jobs.update_queries('missing', ['a'])
        self.assertEqual(ctx.exception.status, 404)

    def test_failed_launch_releases_slot_and_process_death_is_detected(self):
        with patch('xiaohongshu.jobs.subprocess.Popen', side_effect=OSError('cannot launch')):
            with self.assertRaises(OSError):
                self.jobs.start('check', {})
        with self.jobs.store.connect() as db:
            self.assertEqual(db.execute('SELECT status FROM jobs').fetchone()[0], 'failed')
        job = self.jobs.create('check', {}, preflight=False)
        JobControl(self.jobs, job['id'])
        with patch('xiaohongshu.jobs.alive', return_value=False):
            self.jobs.reap()
        self.assertEqual(self.jobs.get(job['id'])['status'], 'interrupted')

    def test_progress_logs_and_desired_state_survive_registry_reopen(self):
        job = self.jobs.create('check', {}, preflight=False)
        control = JobControl(self.jobs, job['id'])
        control.progress('正在读取', comments_collected=12, run_id='r')
        control.log('已保存12条评论')
        self.jobs.command(job['id'], 'pause')
        reopened = Jobs(self.jobs.store.path)
        state = reopened.get(job['id'])
        self.assertEqual(state['progress']['comments_collected'], 12)
        self.assertEqual(state['desired'], 'pause')
        self.assertEqual(state['pid'], os.getpid())

    def test_real_worker_pauses_before_browser_and_stops_cleanly(self):
        job = self.jobs.create('check', {}, preflight=False)
        self.jobs.command(job['id'], 'pause')
        proc = subprocess.Popen([sys.executable,'-m','xiaohongshu','--db',str(self.jobs.store.path),
                                 'check','--job-id',job['id']], cwd=REPO,
                                stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        try:
            self.assertTrue(eventually(lambda:self.jobs.get(job['id'])['status']=='paused',timeout=8))
            # Windows venv 的 python.exe 可能是启动器，实际 worker 的 PID 不同。
            from xiaohongshu.jobs import alive
            self.assertTrue(alive(self.jobs.get(job['id'])['pid']))
            self.assertNotEqual(self.jobs.get(job['id'])['pid'],os.getpid())
            self.jobs.command(job['id'],'stop')
            stdout,stderr=proc.communicate(timeout=8)
            self.assertEqual(proc.returncode,0,stderr.decode('utf-8',errors='replace'))
            self.assertEqual(self.jobs.get(job['id'])['status'],'stopped')
            self.assertIn(b'"stopped"',stdout)
        finally:
            if proc.poll() is None:
                state=self.jobs.get(job['id'])
                if state['status'] in ('queued','running','pausing','paused','stopping'):
                    self.jobs.command(job['id'],'stop')
                proc.communicate(timeout=8)
