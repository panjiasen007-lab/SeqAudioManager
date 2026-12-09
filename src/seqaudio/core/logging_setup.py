"""日志：文件日志（便于排查识别失败）+ 内存缓冲区（供 UI 实时显示）。"""

from __future__ import annotations

import logging
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler
from typing import Callable

from .paths import log_dir

LOG_FORMAT = "%(asctime)s %(levelname)-7s %(name)s | %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"

_listeners: list[Callable[[str, str], None]] = []


class QtSignalHandler(logging.Handler):
    """把日志同时推送到 UI（通过回调，避免 core 层依赖 Qt）。"""

    def emit(self, record: logging.LogRecord) -> None:
        """把一条日志转发给所有已注册监听器（界面日志视图）。

        ``record.getMessage()`` 单独包 try：格式化串与参数不匹配时它会抛异常，
        而日志处理器自身抛异常会被 logging 打到 stderr、把真正的业务错误淹没。

        遍历 ``list(_listeners)`` 的副本：监听器在回调里注销自己是常见写法，
        直接遍历原列表会抛「列表在迭代中被修改」。

        每个回调各自包 try：某个监听器（例如已被销毁的窗口）出问题，
        不该让其余监听器漏掉这条日志。
        """
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - 格式化异常不应影响主流程
            message = str(record.msg)
        level = record.levelname
        for callback in list(_listeners):
            try:
                callback(level, message)
            except Exception:  # pragma: no cover
                pass


def add_listener(callback: Callable[[str, str], None]) -> None:
    """注册一个日志监听器（重复注册会被忽略）。

    按「不在列表里才加」去重：界面重建时会重新注册，不去重会让同一条
    日志在日志面板里出现两次。
    """
    if callback not in _listeners:
        _listeners.append(callback)


def remove_listener(callback: Callable[[str, str], None]) -> None:
    """注销日志监听器（不存在时静默返回）。

    窗口关闭时必须调用：监听器持有窗口引用，不摘掉会让已关闭的窗口
    一直被 Python 侧引用住，且下次有日志进来时往死控件写。
    """
    if callback in _listeners:
        _listeners.remove(callback)


def log_file_path() -> str:
    """当天日志文件路径（按日期分文件）。

    按天分文件而不是单一递增文件：排查「昨天那次崩溃」时，按日期找文件
    比在几个 4MB 的分卷里翻要快得多。
    """
    return str(log_dir() / f"seqaudio_{datetime.now():%Y%m%d}.log")


def setup_logging(level: int = logging.INFO, to_console: bool = True) -> None:
    """初始化根日志器：文件（滚动）+ 控制台 + 界面监听器。

    ``_seqaudio_configured`` 幂等标记：这个函数会被 ``app.py`` 与测试
    各调一次，重复加 handler 会让每条日志写两遍、文件体积翻倍。

    文件 handler 包 ``try/except OSError``：只读目录、磁盘满、路径过长都会
    在这里失败，而日志不可写不该让程序起不来 —— 退化到只有控制台输出。
    """
    root = logging.getLogger()
    if getattr(root, "_seqaudio_configured", False):
        return
    root.setLevel(level)
    formatter = logging.Formatter(LOG_FORMAT, DATE_FORMAT)

    try:
        file_handler = RotatingFileHandler(
            log_file_path(), maxBytes=4 * 1024 * 1024, backupCount=3, encoding="utf-8"
        )
        file_handler.setFormatter(formatter)
        root.addHandler(file_handler)
    except OSError:
        pass

    if to_console and sys.stderr is not None:
        stream = logging.StreamHandler(sys.stderr)
        stream.setFormatter(formatter)
        root.addHandler(stream)

    ui_handler = QtSignalHandler()
    root.addHandler(ui_handler)

    # 第三方库降噪
    for noisy in ("httpx", "httpcore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    root._seqaudio_configured = True  # type: ignore[attr-defined]

