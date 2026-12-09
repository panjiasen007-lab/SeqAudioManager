"""路径与目录约定：一键绿色运行（优先读写 EXE 同级目录），不可写时回落到 AppData。"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path

log = logging.getLogger(__name__)


def app_dir() -> Path:
    """程序所在目录（打包后为 EXE 所在目录，开发期为仓库根目录）。"""
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def _writable(directory: Path) -> bool:
    """探测目录是否真的可写（建目录 + 写一个探针文件 + 删除）。

    只看权限位不够：Windows 上「Program Files」下的目录即便 ACL 允许，
    也会被 UAC 虚拟化重定向到 VirtualStore，写进去的文件在程序看来"存在"
    但用户在原路径找不到。实际写一次是最可靠的判断。

    探针文件名带 PID：多实例同时启动时不会互相踩掉对方的探针。
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / f".write_test_{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def asset_path(name: str) -> Path | None:
    """定位随包资源（图标等）。

    三种运行形态的路径完全不同，之前 app.py 与 widgets.py 各自拼路径，
    都少了一层目录导致图标一直加载失败：
      * 源码运行：<仓库根>/assets/
      * PyInstaller 打包：<_MEIPASS>/assets/
      * Nuitka/绿色版：<EXE 目录>/assets/
    """
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "assets" / name)
    # core/paths.py -> core -> seqaudio -> src -> 仓库根
    candidates.append(Path(__file__).resolve().parents[3] / "assets" / name)
    candidates.append(app_dir() / "assets" / name)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _kept_data_dir() -> Path:
    """安装版/不可写环境下的数据目录（APPDATA 下的 SeqAudioManager 子目录）。

    ``APPDATA`` 取不到时退回 ``LOCALAPPDATA``，两者都没有才用临时目录：
    临时目录会被系统清理，配置丢在这里等于每次重启都重置，
    所以它是最后手段而不是首选。
    """
    base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path(tempfile.gettempdir())) / "SeqAudioManager"


def _restore_kept_data(portable: Path) -> None:
    """把卸载时移走的数据搬回安装目录。

    卸载对话框承诺「保留数据，以后重装还能接着用」，但 data 是被挪到
    ``%APPDATA%/SeqAudioManager`` 的，而运行时只认安装目录下的 ``data/`` ——
    不搬回来，用户重装后看到的就是一份全新配置，备份也「不见」了。

    只在安装目录的 ``data/`` **原本不存在**时执行（即刚重装完、程序第一次
    启动），且必须存在 ``config.json`` 才认作可迁移的数据，避免把别处的
    残渣（例如绿色版与安装版并存）拖进来。复制而不是移动：万一迁移失败，
    ``%APPDATA%`` 那份还在。
    """
    source = _kept_data_dir()
    config = source / "config.json"
    if not config.exists():
        return
    try:
        for item in source.iterdir():
            destination = portable / item.name
            if item.is_dir():
                shutil.copytree(item, destination, dirs_exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(item, destination)
        log.info("已把卸载时保留的数据恢复到 %s", portable)
    except OSError as exc:
        log.warning("恢复保留数据失败（继续用新配置）：%s", exc)


def data_dir() -> Path:
    """配置与缓存根目录。绿色优先：程序目录可写就用它，否则用 AppData。"""
    portable = app_dir() / "data"
    existed = portable.exists()
    if _writable(portable):
        if not existed:
            _restore_kept_data(portable)
        return portable
    fallback = _kept_data_dir()
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def config_path() -> Path:
    """主配置文件路径（``data_dir()/config.json``）。"""
    return data_dir() / "config.json"


def presets_path() -> Path:
    """参数预设文件路径（与 config.json 同目录，便于整体搬迁）。"""
    return data_dir() / "presets.json"


def session_path() -> Path:
    """播放会话文件（v1.6）：上次的队列/位置/模式/设备/音量。

    位置跟着 ``data_dir()`` 走，因此便携版落在 ``<程序目录>/data/``、安装版
    与不可写环境落在 ``%APPDATA%/SeqAudioManager`` —— 与 config.json 同目录，
    用户备份或迁移时只需搬一个目录。

    这里**不**创建父目录：读会话时目录可能还不存在（首次启动），调用方按
    「没有会话」处理即可；写入方（``PlaybackSession.save``）自己 ``mkdir``。
    """
    return data_dir() / "playback_session.json"


def tasks_dir() -> Path:
    """任务存档目录（``data_dir()/tasks/``，每个任务一个 JSON 文件）。

    为什么放在 ``data_dir()`` 下而不是 ``%LOCALAPPDATA%`` 或临时目录：任务存档
    的用户价值就在「迁移/备份时能一起带走」—— 与 config.json 同目录，用户搬
    一个目录就够。跟着 ``data_dir()`` 走，便携版自动落在 ``<程序目录>/data/tasks/``，
    安装版与不可写环境自动落到 ``%APPDATA%/SeqAudioManager/tasks/``，两种形态
    都不需要调用方判断。

    这里**不**创建目录：读任务时目录可能还不存在（从没存过任务），调用方按
    「没有存档」处理即可；写入方（``TaskStore.save``）自己 ``mkdir``。
    """
    return data_dir() / "tasks"


def cache_dir() -> Path:
    """HTTP 磁盘缓存目录（存在则复用，不存在则创建）。

    每次调用都 ``mkdir(exist_ok=True)``：缓存目录可能被用户的清理工具删掉，
    缓存写入方不该每次都自己判断一遍。
    """
    d = data_dir() / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_dir() -> Path:
    """日志目录（同上，随取随建）。

    放在 ``data_dir()`` 下而不是系统临时目录：日志是排障的唯一凭据，
    必须跨重启保留。
    """
    d = data_dir() / "logs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def default_backup_dir() -> Path:
    """默认的写盘备份目录；用户可在设置里改成别的盘。

    不主动创建：备份目录可能指向一个当前不存在的移动硬盘，
    在这里 mkdir 会直接失败并让设置面板报错，真正的创建交给写入前那一刻。
    """
    return data_dir() / "backup"


def reveal_in_explorer(target: Path | str) -> bool:
    """在资源管理器里选中一个文件（或打开目录），成功返回 True。

    为什么不用 ``os.system('explorer /select,"...")``
    -----------------------------------------------
    那种写法把路径直接拼进命令行字符串，``os.system`` 又交给 cmd.exe 解析。
    只要路径里出现一个双引号，引号就被提前闭合，后面的 ``&`` / ``|`` 会被
    cmd 当成新命令执行 —— 形如 ``D:/music/a"&calc&".flac`` 的文件名就能
    触发任意命令。文件名来自用户扫描的目录，第三方投放一个这样命名的文件
    即可利用（配合「定位到文件」菜单项，一次点击就执行）。

    当前实现用 ``subprocess.run`` 的**参数列表**形式：``shell=False``，
    argv 逐个传给 CreateProcess，路径里有什么字符都不会被解释成命令分隔符。
    """
    import subprocess

    path = Path(target)
    try:
        if os.name != "nt":
            # 非 Windows：没有"选中"语义，退化为打开其所在目录
            folder = path if path.is_dir() else path.parent
            opener = "open" if sys.platform == "darwin" else "xdg-open"
            subprocess.run([opener, str(folder)], check=False)
            return True

        if path.exists():
            # /select, 与路径之间不能有空格：explorer 的参数解析怪癖
            argv = ["explorer", f"/select,{path}"]
        else:
            folder = path if path.is_dir() else path.parent
            if not folder.is_dir():
                return False
            argv = ["explorer", str(folder)]
        subprocess.run(
            argv,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return True
    except (OSError, ValueError) as exc:
        log.warning("在资源管理器中定位失败 %s：%s", target, exc)
        return False
