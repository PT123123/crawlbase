"""输出格式基类。新格式（JSON、CSV、邮件摘要…）在 formats/ 下加文件即可。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path

from ..models import FeedItem


class BaseFormat(ABC):
    """把一个 feed 的条目渲染成一种可分发的产物（文件）。"""

    id: str = "base"
    file_ext: str = ".txt"

    @abstractmethod
    def render(self, *, feed_cfg: dict, items: list[FeedItem], feed_url: str = "") -> str:
        """feed_cfg：feeds.json 里该 feed 的配置（title/link/description 等）。
        feed_url：产物的自引用 URL（如 http://127.0.0.1:8099/xx.xml），用于 atom:link。
        返回完整文本内容。"""

    def write(self, out_dir: Path, *, feed_id: str, feed_cfg: dict,
              items: list[FeedItem], feed_url: str = "") -> Path:
        out_dir = Path(out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{feed_id}{self.file_ext}"
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(self.render(feed_cfg=feed_cfg, items=items, feed_url=feed_url),
                       encoding="utf-8")
        tmp.replace(path)
        return path


class FormatError(RuntimeError):
    pass
