# 启动电烙铁课题的采集控制台（Ctrl+C 只关网页，不影响采集子进程）。
$root = Split-Path $PSScriptRoot
& (Join-Path $root '.venv\Scripts\python.exe') -m xiaohongshu --db (Join-Path $PSScriptRoot 'data\xiaohongshu.sqlite3') serve @args
