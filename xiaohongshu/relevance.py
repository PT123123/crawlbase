"""对落库的标题/正文执行 Prompt 语义判断；缓存结果，不访问站点。"""
from __future__ import annotations

import json
import os
import platform
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import tomllib

from .database import digest, packed

ROOT = Path(__file__).resolve().parent
DEFAULT_GOAL = '比较候选选项的真实使用优缺点、整套费用与配件兼容性，保留对选购决策有参考价值的内容。'


def project_files(database):
    """项目目录约定：数据库所在 data/ 的上一级放 goal.txt 与 relevance_prompt.txt 时自动生效。

    返回 (goal, prompt_path)；项目没提供时 goal 为空串、prompt 回退到包内通用版。
    """
    root = Path(database).resolve().parent.parent
    goal_file, prompt_file = root / 'goal.txt', root / 'relevance_prompt.txt'
    goal = goal_file.read_text(encoding='utf-8').strip() if goal_file.exists() else ''
    return goal, (prompt_file if prompt_file.exists() else ROOT / 'relevance_prompt.txt')


def model_decisions(prompt):
    # 使用用户已有 CLI 登录与模型配置；仅纯文本推理，不启用 shell、插件或 MCP。
    executable = shutil.which('codex') or shutil.which('codex.cmd')
    if not executable:
        raise RuntimeError('Codex CLI 不可用')
    argv = [executable]
    if os.name == 'nt' and Path(executable).suffix != '.exe':
        arch, target = ('arm64', 'aarch64') if platform.machine().lower() in ('arm64', 'aarch64') else ('x64', 'x86_64')
        package = Path(executable).parent / 'node_modules/@openai/codex'
        candidates = [package / f'node_modules/@openai/codex-win32-{arch}/vendor/{target}-pc-windows-msvc/bin/codex.exe',
                      package / f'vendor/{target}-pc-windows-msvc/bin/codex.exe']
        native = next((p for p in candidates if p.exists()), None)
        if native is None:
            raise RuntimeError('Codex CLI 原生执行文件不可用')
        # 直接管理原生进程，超时可以终止推理，不遗留 Node 的子进程。
        argv = [str(native)]
    overrides = []
    config_file = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex'))) / 'config.toml'
    if config_file.exists():
        cfg = tomllib.loads(config_file.read_text(encoding='utf-8'))
        for name in cfg.get('mcp_servers', {}):
            overrides += ['-c', f'mcp_servers.{json.dumps(name)}.enabled=false']
    argv += overrides + ['--no-daemon', 'exec', '--ephemeral', '--skip-git-repo-check',
             '-s', 'read-only', '--disable', 'shell_tool', '--disable', 'plugins',
             '-c', 'project_doc_max_bytes=0', '-c', 'model_reasoning_effort="low"',
             '-c', 'web_search="disabled"', '--output-schema', str(ROOT / 'relevance_schema.json'), '--json', '-']
    with tempfile.TemporaryDirectory(prefix='xhs-relevance-') as folder:
        proc = subprocess.run(argv, input=prompt, cwd=folder, capture_output=True, text=True,
                              encoding='utf-8', errors='replace', timeout=45,
                              creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    if proc.returncode:
        # 不将配置、认证或 stderr 原文送往网页。
        raise RuntimeError(f'模型调用失败，退出码 {proc.returncode}')
    messages = []
    for line in proc.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get('item', {})
        if item.get('type') == 'agent_message':
            messages.append(item['text'])
    if not messages:
        raise RuntimeError('模型未返回结构化判断')
    return json.loads(messages[-1])


class Relevance:
    def __init__(self, store, goal=DEFAULT_GOAL, runner=None, *, prompt=None):
        self.store, self.goal = store, goal
        self.runner = runner or model_decisions
        self.prompt = Path(prompt).read_text(encoding='utf-8') if prompt else (ROOT / 'relevance_prompt.txt').read_text(encoding='utf-8')
        self.version = digest([self.prompt, goal])
        self.unavailable = False

    def evaluate(self, stage, items):
        rows, pending = {}, []
        if not items:
            return rows
        for item in items:
            payload = {'id': str(item['id']), 'title': item.get('title', '')[:300],
                       'text': item.get('text', '')[:6000] if stage == 'body' else ''}
            key = digest([self.version, stage, payload])
            self.store.relevance_input(key, self.version, stage, payload)
            cached = self.store.relevance_cached(key)
            if cached:
                rows[payload['id']] = cached
            else:
                pending.append((key, payload))
        if pending:
            started = time.monotonic()
            try:
                if self.unavailable:
                    raise RuntimeError('本进程模型暂不可用，保留待判断项')
                result = self.runner(self.prompt + '\n输入：\n' + packed({'goal': self.goal, 'stage': stage, 'items': [p for _, p in pending]}))
                decisions = result['decisions']
                mapped = {d['id']: d for d in decisions}
                if len(mapped) != len(pending) or set(mapped) != {p['id'] for _, p in pending}:
                    raise ValueError('模型判断条目不完整或 ID 不匹配')
                for d in decisions:
                    if d['decision'] not in ('keep', 'skip', 'uncertain') or type(d['score']) is not int or not 0 <= d['score'] <= 100 or not isinstance(d['reason'], str) or not d['reason'].strip():
                        raise ValueError('模型判断结构无效')
                engine = 'codex_prompt'
            except Exception as exc:
                self.unavailable = True
                engine = 'unavailable'
                mapped = {p['id']: {'id': p['id'], 'decision': 'uncertain', 'score': 0,
                          'reason': f'语义判断暂不可用（{type(exc).__name__}），暂不误删'} for _, p in pending}
            elapsed = round((time.monotonic()-started)*1000)
            for key, payload in pending:
                d = mapped[payload['id']]
                d['reason'] = d['reason'][:160]
                self.store.relevance_save(key, d, engine, elapsed)
                rows[payload['id']] = {**d, 'engine': engine}
        return rows
