"""隔离区：把「判定为假无损」的文件安全移出曲库，并保留可还原记录。

为什么不是直接删除
------------------
频谱判定的本质是概率：320kbps 转码与真无损的截止频率只差 2kHz，母带处理的
老录音也可能被削掉高频。一旦真的删了 1.7GB 母带，用户没有任何挽回手段。

所以这里分三级，风险从低到高：

1. **移入回收站**（默认）—— 走 Windows Shell 的 SHFileOperationW 带 FOF_ALLOWUNDO，
   进入系统回收站，用户随时能右键还原；
2. **移入隔离区** —— 移到 ``data/quarantine/<批次>/``，写 manifest 记录原路径，
   软件内可一键还原，还能看到每个文件的判定理由；
3. **彻底删除** —— 仅在前两级都不满足需求时提供，UI 上必须额外勾选确认。

移动时会把同名 ``.lrc`` 一起带走，否则删了音频留下孤儿歌词文件，下次扫描
又是一堆无从归属的侧车文件。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from . import paths

log = logging.getLogger(__name__)

#: 与音频同名的附属文件后缀（删除/隔离时一起处理）
COMPANION_SUFFIXES = (".lrc", ".cue", ".log", ".txt")


@dataclass
class QuarantineEntry:
    """隔离区的一条记录。"""

    entry_id: str
    original: str                 # 原始绝对路径
    stored: str                   # 隔离区内的路径
    size: int                     # 音频本身字节数
    verdict: str = ""             # 判定结论（假无损 / 疑似升频 …）
    detail: str = ""              # 判定依据摘要
    batch: str = ""               # 批次号，便于整批还原
    moved_at: str = ""
    companions: list[str] = field(default_factory=list)   # 一并带走的附属文件
    restored_at: str = ""
    purged: bool = False

    @property
    def exists(self) -> bool:
        """隔离区里的那份文件**现在**还在不在磁盘上。

        不查数据库、不做缓存，每次都 ``Path.exists()``：文件可能被用户在资源管理器里手动删掉、被别的清理工具带走、或还原后由 ``purge`` 标记 —— 缓存这个结果就会出现「列表说还在，还原时报文件丢失」。
        ``total_size`` 也靠它过滤，否则会把已经不在的文件的体积重复计入。
        """
        return Path(self.stored).exists()

    @property
    def size_text(self) -> str:
        """把字节数格式化成人读的大小。

        只是 ``human_size(self.size)`` 的别名：界面表格按属性名取值，没有这个 property 就得在渲染层到处写 ``human_size(entry.size)``，而格式化规则（1 位小数、B 不带小数）应该只有一份。
        """
        return human_size(self.size)


def human_size(value: float) -> str:
    """字节数 → ``1.5 MB`` 这类人读文本。

    两个细节：

    * ``max(0, value)`` —— 未知体积会以 ``-1`` 的形式传进来（``stat`` 失败），不钳制就会显示 ``-1.0 B``；
    * **只有 B 不带小数**，其余保留 1 位 —— ``512.0 B`` 看起来很别扭，而 ``1 MB`` 又丢掉了 MB 与 GB 之间的精度。

    循环到 ``units[-1]``（TB）就停：再大也不进 PB，磁盘容量还没到这个量级，多一级只会让格式化分支更难读。
    """
    units = ("B", "KB", "MB", "GB", "TB")
    size = float(max(0, value))
    for unit in units:
        if size < 1024 or unit == units[-1]:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def quarantine_root() -> Path:
    """隔离区根目录（不存在就建）。

    每次调用都 ``mkdir(exist_ok=True)``：用户可能为了省空间手动删掉了整个 quarantine 文件夹，而下次隔离操作不该因此失败。
    ``exist_ok=True`` 也顺带挡住多线程同时创建时的 ``FileExistsError``。
    """
    root = paths.data_dir() / "quarantine"
    root.mkdir(parents=True, exist_ok=True)
    return root


# ---------------------------------------------------------------- 回收站


def send_to_recycle_bin(targets: Iterable[Path]) -> tuple[int, str]:
    """把文件送入 Windows 回收站（可还原）。

    非 Windows 或调用失败时返回 (0, 原因)，调用方应回退到隔离区方案 ——
    宁可多占点磁盘，也不能让用户的文件凭空消失。
    """
    files = [str(Path(t)) for t in targets if Path(t).exists()]
    if not files:
        return 0, "没有可删除的文件"
    if os.name != "nt":
        return 0, "当前系统无回收站，请改用隔离区"

    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_SILENT = 0x0004
    FOF_NOCONFIRMATION = 0x0010
    FOF_ALLOWUNDO = 0x0040          # 关键：有它才进回收站
    FOF_NOERRORUI = 0x0400
    FOF_NOCONFIRMMKDIR = 0x0200

    # 多字符串必须以双 \0 结尾
    buffer = "\0".join(files) + "\0\0"
    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = FO_DELETE
    op.pFrom = buffer
    op.pTo = None
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI | FOF_NOCONFIRMMKDIR

    try:
        result = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    except Exception as exc:  # noqa: BLE001
        log.warning("调用回收站失败：%s", exc)
        return 0, f"回收站调用失败：{exc}"
    if result != 0:
        return 0, f"回收站返回错误码 {result}"
    if op.fAnyOperationsAborted:
        return 0, "操作被系统中断"
    return len(files), ""


# ---------------------------------------------------------------- 隔离区存储


class QuarantineStore:
    """隔离区的读写与 manifest 维护。

    manifest 用「整表原子替换」而不是追加：一次清理 200 个文件时，
    边写边崩会留下半条记录，还原时反而找不到文件。
    """

    def __init__(self, root: Optional[Path] = None):
        """定位隔离区并保证目录存在。

        ``root`` 参数是给测试用的注入口 —— 传临时目录后整套隔离/还原逻辑可以完全不碰用户真实数据。
        manifest 路径固定为 ``root/manifest.json``，不与数据文件混在同一层，方便整目录打包带走。
        """
        self.root = Path(root) if root else quarantine_root()
        self.root.mkdir(parents=True, exist_ok=True)
        self.manifest_path = self.root / "manifest.json"

    # ---- 读写
    def entries(self, *, include_purged: bool = False) -> list[QuarantineEntry]:
        """读出全部记录（默认不含已清除的）。

        ``QuarantineEntry(**item)`` 包在 ``try/except TypeError`` 里：manifest 是纯 JSON，用户手动编辑过、或旧版本写入了本版本没有的字段时，构造会抛 ``TypeError``（多余的关键字参数）。这里**跳过坏记录而不是整体失败** —— 一条记录坏了不该让整个隔离区列表打不开。

        ``include_purged`` 默认 ``False``：还原与彻底删除都把 ``purged`` 置真，这些记录留在 manifest 里只作为审计痕迹，不该出现在「隔离区」列表里 —— 否则用户会看到一堆「明明已经删了」的条目。
        """
        raw = self._load()
        result = []
        for item in raw:
            try:
                entry = QuarantineEntry(**item)
            except TypeError:
                continue
            if entry.purged and not include_purged:
                continue
            result.append(entry)
        return result

    def _load(self) -> list[dict]:
        """读 manifest 原始 JSON 列表；任何异常当作空列表。

        ``isinstance(data, list)`` 判断不能省：文件可能是合法 JSON 但是个 dict 或字符串（手改、或被别的程序覆盖），后面 ``raw.extend`` / 下标赋值会炸。
        读失败返回 ``[]`` 而不是抛 —— 隔离区是兜底功能，manifest 坏了大不了当作没有历史记录，不能让它把清理流程整个卡死。
        """
        try:
            data = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, json.JSONDecodeError):
            return []

    def _flush(self, entries: list[dict]) -> None:
        """整表原子写回 manifest。

        先写 ``.json.tmp`` 再 ``os.replace``：一次清理 200 个文件时，边写边崩会留下半条记录，还原时反而找不到文件。原子替换保证「要么是旧的完整表，要么是新的完整表」。

        这也是本类注释里说的「整表替换而不是追加」的落地点 —— ``_append`` / ``_update`` 都是先在内存里改完整表再调这里。
        """
        tmp = self.manifest_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(entries, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.manifest_path)

    def _append(self, new_entries: list[QuarantineEntry]) -> None:
        """把新记录追加到 manifest 末尾（读全表 → 扩表 → 整表写回）。

        不做「只写新增部分」的优化：manifest 可能已有几千条，但一次清理新增的是几百条，全量重写（几十 KB）远比处理追加的边界情况便宜。

        ``asdict`` 把 dataclass 转成 dict —— manifest 必须保持纯 JSON 可序列化，直接塞 dataclass 会 ``TypeError``。
        """
        raw = self._load()
        raw.extend(asdict(e) for e in new_entries)
        self._flush(raw)

    def _update(self, entry: QuarantineEntry) -> None:
        """按 ``entry_id`` 就地替换一条记录；找不到就追加。

        ``for...else`` 的 ``else`` 是这行的关键：没有 break 说明整表里没有这个 id（比如 manifest 被重建过），此时追加而不是静默丢弃 —— ``restore`` / ``purge`` 改完状态后必须能落进文件，否则下次读出来还是「未还原」，用户会以为操作没生效。
        只替换第一条匹配：``entry_id`` 由 ``批次号-序号`` 构成，设计上唯一。
        """
        raw = self._load()
        for index, item in enumerate(raw):
            if item.get("entry_id") == entry.entry_id:
                raw[index] = asdict(entry)
                break
        else:
            raw.append(asdict(entry))
        self._flush(raw)

    # ---- 写入
    def move_in(
        self,
        items: Iterable[tuple[Path, str, str]],
        *,
        batch: str = "",
    ) -> tuple[list[QuarantineEntry], list[tuple[Path, str]]]:
        """把文件移入隔离区。

        ``items`` 是 ``(路径, 判定, 依据)`` 三元组。返回 (成功记录, 失败列表)。
        """
        batch = batch or time.strftime("%Y%m%d-%H%M%S")
        batch_dir = self.root / batch
        batch_dir.mkdir(parents=True, exist_ok=True)

        created: list[QuarantineEntry] = []
        failed: list[tuple[Path, str]] = []

        for path, verdict, detail in items:
            path = Path(path)
            if not path.exists():
                failed.append((path, "文件不存在"))
                continue
            target = self._unique_target(batch_dir, path.name)
            try:
                size = path.stat().st_size
                shutil.move(str(path), str(target))
            except OSError as exc:
                failed.append((path, f"移动失败：{exc}"))
                continue

            companions: list[str] = []
            for suffix in COMPANION_SUFFIXES:
                side = path.with_suffix(suffix)
                if not side.exists():
                    continue
                try:
                    shutil.move(str(side), str(self._unique_target(batch_dir, side.name)))
                    companions.append(side.name)
                except OSError:
                    pass

            created.append(
                QuarantineEntry(
                    entry_id=f"{batch}-{len(created) + 1:03d}",
                    original=str(path),
                    stored=str(target),
                    size=size,
                    verdict=verdict,
                    detail=detail,
                    batch=batch,
                    moved_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                    companions=companions,
                )
            )

        if created:
            self._append(created)
            log.info("隔离 %d 个文件 -> %s", len(created), batch_dir)
        return created, failed

    @staticmethod
    def _unique_target(directory: Path, name: str) -> Path:
        """同名文件加序号，避免两次清理互相覆盖。"""
        target = directory / name
        if not target.exists():
            return target
        stem, suffix = Path(name).stem, Path(name).suffix
        for index in range(1, 1000):
            candidate = directory / f"{stem} ({index}){suffix}"
            if not candidate.exists():
                return candidate
        return directory / f"{stem}-{int(time.time())}{suffix}"

    # ---- 还原 / 清除
    def restore(self, entry: QuarantineEntry) -> tuple[bool, str]:
        """把一条记录还原回原位置。

        三种失败/降级：

        * 隔离区里那份不见了 → 直接报错，不改状态；
        * **原位置已被新文件占用** → 退到同目录的 ``名字 (已恢复).扩展名``，绝不覆盖。用户隔离后可能又下载了同名文件，覆盖等于无条件销毁数据；
        * 移动抛 ``OSError``（跨盘、只读、文件被占用）→ 返回原因，状态不动。

        附属文件（``.lrc`` / ``.cue`` 等）跟着回去，且按**目标**文件的 stem 重命名 —— 还原到 ``(已恢复)`` 名字时，歌词必须跟着改成新名字，否则播放器找不到它。
        单条附属文件失败只吞掉，不影响主文件的还原结果。

        成功后置 ``restored_at`` 与 ``purged=True``：``purged`` 的语义是「这条记录已经不在隔离区里了」，还原与彻底删除都算离开。
        """
        stored = Path(entry.stored)
        if not stored.exists():
            return False, "隔离区内的文件已丢失"
        original = Path(entry.original)
        target = original
        if target.exists():
            # 原位置已被新文件占用：退到同目录的「已恢复」文件名，绝不覆盖
            target = original.with_name(f"{original.stem} (已恢复){original.suffix}")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(stored), str(target))
        except OSError as exc:
            return False, f"还原失败：{exc}"

        # 附属文件跟着回去
        for name in entry.companions:
            side = self.root / entry.batch / name
            if side.exists():
                try:
                    shutil.move(str(side), str(target.with_suffix(Path(name).suffix)))
                except OSError:
                    pass

        entry.restored_at = time.strftime("%Y-%m-%d %H:%M:%S")
        entry.purged = True
        self._update(entry)
        return True, f"已还原到 {target}"

    def purge(self, entry: QuarantineEntry) -> tuple[bool, str]:
        """从隔离区彻底删除单个文件。"""
        stored = Path(entry.stored)
        if stored.exists():
            try:
                stored.unlink()
            except OSError as exc:
                return False, f"删除失败：{exc}"
        for name in entry.companions:
            side = self.root / entry.batch / name
            if side.exists():
                try:
                    side.unlink()
                except OSError:
                    pass
        entry.purged = True
        self._update(entry)
        return True, "已彻底删除"

    def purge_batch(self, batch: str) -> int:
        """整批彻底删除，返回删掉的条数。

        逐条走 ``purge`` 而不是直接 ``rmtree``：manifest 要同步更新，而且单条删除失败（文件被占用）不该让整批停下 —— ``purge`` 内部各自处理。

        删完检查批次目录是否空了，空则 ``rmdir``。用 ``rmdir`` 而非 ``shutil.rmtree``：目录里若还有未被 manifest 记录的文件（异常残留），``rmdir`` 会失败并被吞掉，数据不会被无声销毁。
        """
        count = 0
        for entry in self.entries():
            if entry.batch == batch and self.purge(entry)[0]:
                count += 1
        # 批次目录空了就一并删掉
        batch_dir = self.root / batch
        if batch_dir.is_dir() and not any(batch_dir.iterdir()):
            try:
                batch_dir.rmdir()
            except OSError:
                pass
        return count

    def total_size(self) -> int:
        """隔离区里仍然存在的文件总体积。

        ``if e.exists`` 过滤是关键：``sum`` 无脑累加会把「记录还在但文件已被手动删掉」的体积也算进去，界面上显示的占用与资源管理器对不上。
        用列表里记的 ``size`` 而不是现查 ``stat()``：隔离后文件不再变动，省掉几百次系统调用。
        """
        return sum(e.size for e in self.entries() if e.exists)

    def batches(self) -> dict[str, list[QuarantineEntry]]:
        """按批次分组，**新的排前面**。

        批次号是 ``%Y%m%d-%H%M%S`` 格式，字典序等价于时间序，所以 ``sorted(reverse=True)`` 就能让最近一次清理排在最前 —— 不需要解析时间戳。

        空批次归到 ``"unknown"``：旧 manifest 或手工构造的记录可能没有 batch，用空串当键在界面上会显示成一行空白分组。
        """
        grouped: dict[str, list[QuarantineEntry]] = {}
        for entry in self.entries():
            grouped.setdefault(entry.batch or "unknown", []).append(entry)
        return dict(sorted(grouped.items(), reverse=True))


def delete_permanently(targets: Iterable[Path]) -> tuple[int, list[tuple[Path, str]]]:
    """彻底删除（不进回收站）。调用方必须已做过二次确认。"""
    done = 0
    failed: list[tuple[Path, str]] = []
    for path in targets:
        path = Path(path)
        if not path.exists():
            continue
        try:
            path.unlink()
            done += 1
        except OSError as exc:
            failed.append((path, str(exc)))
            continue
        for suffix in COMPANION_SUFFIXES:
            side = path.with_suffix(suffix)
            if side.exists():
                try:
                    side.unlink()
                except OSError:
                    pass
    return done, failed
