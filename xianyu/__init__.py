# -*- coding: utf-8 -*-
"""闲鱼采集包（第 2 档）。入口：python -m xianyu。"""
from .client import XianyuCDP, item_url, short_title

__all__ = ["XianyuCDP", "item_url", "short_title"]
