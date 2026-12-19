# 电烙铁选购调研（小红书课题）

研究「100–200 元入门电烙铁怎么选」的小红书调研项目。`xiaohongshu/` 是**通用**采集控制台，
本目录只放这个课题自己的逻辑与数据：

| 文件 | 作用 |
| --- | --- |
| `goal.txt` | 研究目标，相关性判断的输入（标题判断是否打开、正文判断是否采评论） |
| `relevance_prompt.txt` | 判断提示词，含本课题的示例；改动会使已缓存的判断重新计算 |
| `data/xiaohongshu.sqlite3` | 采集证据库（笔记、评论、观察、任务与判断记录） |
| `data/job-*.log` | 历次采集任务的进程日志 |
| `out/` | 旧版 evidence.json 产物 |

**目录约定**：数据库放在 `<项目>/data/` 下时，控制台会自动读取同项目根目录的
`goal.txt` 与 `relevance_prompt.txt`；两个文件都缺省时回退到通用默认值。
换一个研究课题就照这个结构再开一个文件夹，不要把目标写回通用包。

启动本项目控制台（浏览证据 + 采集控制 + 耗时图表）：

```powershell
.\serve.ps1              # 相当于下面这条命令（注意 --db 在子命令前面）
```

```powershell
..\.venv\Scripts\python.exe -m xiaohongshu --db ..\电烙铁\data\xiaohongshu.sqlite3 serve
```

命令行采集（同样自动读取本目录的研究目标）：

```powershell
..\.venv\Scripts\python.exe -m xiaohongshu --db ..\电烙铁\data\xiaohongshu.sqlite3 research "电烙铁 推荐"
```
