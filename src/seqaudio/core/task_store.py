"""任务存档：把一次批处理「快照」到磁盘，中断后可只续跑未完成项。

为什么单独一个模块而不是塞进 ``pipeline.processor``
--------------------------------------------------
``Processor.run()`` 是热路径上的纯执行器，它的每条改动都会波及全部四类批处理。
断点续跑需要的只是「记录哪些项做完了」这件事，属于持久化职责，与执行逻辑
正交。切开之后 ``processor.py`` 一行都不用改：调用方先用
``resumable_tracks()`` 过滤出该跑的曲目，再照常 ``run(tracks)``。

分层契约：core 层不认识 i18n，也不认识 player/ui。本模块只依赖 ``paths``、
标准库与 ``core.model``，因此可以在无 Qt、无音频设备的环境里单测。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import paths
from .model import Track, TrackStatus

#: 任务类型（与四类批处理一一对应）。存成字符串而不是枚举：
#: 存档要在版本之间可读，未知类型应当在载入时被当作「不认识」而不是抛异常。
TASK_KINDS = ("scan", "verify", "dedup", "batch")

#: 逐项持久化状态。
#:
#: 为什么不直接复用 ``TrackStatus``：那是**运行时**视角，含「读取中/写入中」
#: 这类瞬时态，还随界面文案变化（枚举值就是中文）。存档要的是「还要不要重跑」
#: 这个稳定判据，并且必须能在版本升级后继续读懂旧文件，所以独立成一组常量。
ITEM_PENDING = "pending"
ITEM_DONE = "done"
ITEM_FAILED = "failed"
ITEM_SKIPPED = "skipped"
ITEM_STALE = "stale"

#: 「还要再跑一次」的状态集合 —— 续跑过滤与 ``has_pending`` 共用这一份定义，
#: 避免两处各写一遍、将来漏改一处。
_RESUMABLE = frozenset({ITEM_PENDING, ITEM_FAILED})

#: 参与「已完成、无需重做」的状态集合。
_FINISHED = frozenset({ITEM_DONE, ITEM_SKIPPED, ITEM_STALE})

#: mtime 比较容差（秒）。
#:
#: 为什么不能精确比较：不同文件系统的时间戳精度不同（FAT32 是 2 秒粒度），
#: 移动硬盘上原样比较会把「根本没改过」判成「改过」，于是用户每次续跑都被
#: 要求重做一遍。1 秒足以吸收精度差异，又远小于人工编辑的时间尺度。
MTIME_TOLERANCE_SEC = 1.0

#: 存档 JSON 的格式版本。将来字段有破坏性变动时用它分支，而不是靠猜。
FORMAT_VERSION = 1


@dataclass
class TaskItem:
    """任务里的一项（一个音频文件）在磁盘上的样子。

    ``path`` 存字符串而不是 ``Path``：JSON 里没有 Path 类型，硬转会在往返
    之后变成 str，测试与调用方就得各自记住「有时候是 Path、有时候是 str」。
    统一成 str，匹配时也统一按字符串比。
    """

    path: str
    mtime: float
    size: int
    status: str = ITEM_PENDING
    error: str = ""
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        """序列化成可写 JSON 的普通字典。"""
        return {
            "path": self.path,
            "mtime": self.mtime,
            "size": self.size,
            "status": self.status,
            "error": self.error,
            "note": self.note,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> Optional["TaskItem"]:
        """从字典还原；字段缺失或类型不对返回 ``None``。

        为什么宽进严出：存档文件可能被用户手改、被旧版本写过、或写到一半断电。
        一项坏掉不该让整个任务作废，调用方丢掉这一项继续载入即可。
        """
        if not isinstance(raw, dict):
            return None
        path = raw.get("path")
        if not isinstance(path, str) or not path:
            return None
        try:
            mtime = float(raw.get("mtime", 0.0))
            size = int(raw.get("size", 0))
        except (TypeError, ValueError):
            return None
        status = raw.get("status")
        return cls(
            path=path,
            mtime=mtime,
            size=size,
            status=status if isinstance(status, str) else ITEM_PENDING,
            error=str(raw.get("error", "") or ""),
            note=str(raw.get("note", "") or ""),
        )


@dataclass
class TaskRecord:
    """一次可中断、可续跑的任务存档。

    ``id`` 单独存在（而不是从文件名推）：调用方拿到的可能是从内存构造、
    还没落盘的记录，此时没有文件名可用；同时 URL/命令行里传 id 比传路径安全。
    """

    id: str
    kind: str
    created_at: float
    updated_at: float
    params: dict[str, Any] = field(default_factory=dict)
    items: list[TaskItem] = field(default_factory=list)

    @property
    def has_pending(self) -> bool:
        """是否还有「该再跑一次」的项（pending 或 failed）。

        失败项也算待办：产品要求是「已完成项不重做，只续跑 pending/failed」，
        用户重开任务时想看到的就是那些没成功的。
        """
        return any(item.status in _RESUMABLE for item in self.items)

    @property
    def done_count(self) -> int:
        """已处理完的项数（done + skipped + stale），进度显示用。"""
        return sum(1 for item in self.items if item.status in _FINISHED)

    def to_dict(self) -> dict[str, Any]:
        """序列化成可写 JSON 的普通字典（含格式版本）。"""
        return {
            "format_version": FORMAT_VERSION,
            "id": self.id,
            "kind": self.kind,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "params": dict(self.params),
            "items": [item.to_dict() for item in self.items],
        }

    @classmethod
    def from_dict(cls, raw: Any) -> Optional["TaskRecord"]:
        """从字典还原；必需字段缺失或类型不对返回 ``None``。

        ``items`` 里坏掉的单项会被跳过而不是让整份存档作废：用户宁可续跑
        少一项，也不想看到「任务无法载入」。
        """
        if not isinstance(raw, dict):
            return None
        task_id = raw.get("id")
        kind = raw.get("kind")
        if not isinstance(task_id, str) or not task_id:
            return None
        if not isinstance(kind, str) or not kind:
            return None
        try:
            created_at = float(raw.get("created_at", 0.0))
            updated_at = float(raw.get("updated_at", created_at))
        except (TypeError, ValueError):
            return None
        params = raw.get("params")
        raw_items = raw.get("items")
        items: list[TaskItem] = []
        if isinstance(raw_items, list):
            for entry in raw_items:
                item = TaskItem.from_dict(entry)
                if item is not None:
                    items.append(item)
        return cls(
            id=task_id,
            kind=kind,
            created_at=created_at,
            updated_at=updated_at,
            params=params if isinstance(params, dict) else {},
            items=items,
        )


class TaskStore:
    """``data/tasks/<id>.json`` 的读写门面。

    ``root`` 可注入是为了测试：用例必须能拿到一个临时目录，绝不能写到用户
    真实的 ``data/tasks/`` 里去（那会让开发机状态被测试数据污染）。
    """

    def __init__(self, root: Optional[Path] = None) -> None:
        """``root`` 缺省为 ``paths.tasks_dir()``；测试传临时目录。"""
        self.root = Path(root) if root is not None else paths.tasks_dir()

    def path_for(self, task_id: str) -> Path:
        """某个任务的存档文件路径（不保证存在）。"""
        return self.root / f"{task_id}.json"

    def save(self, record: TaskRecord) -> Path:
        """原子写入，返回落盘路径。

        为什么必须原子：断电或被强杀可能正好落在写一半的时刻，留下半截 JSON，
        下次载入解析失败，用户看到的是「任务全丢了」。先写 ``.json.tmp`` 再
        ``os.replace`` —— 同目录内的替换在 Windows 上也是原子的，目标文件
        要么是旧的完整版、要么是新的完整版，不存在中间态。

        ``updated_at`` 在写入前刷新为当前时间：调用方不必每次自己记得改，
        而 ``list_tasks`` 的排序正是靠它。
        """
        self.root.mkdir(parents=True, exist_ok=True)
        record.updated_at = time.time()
        target = self.path_for(record.id)
        tmp = target.with_suffix(".json.tmp")
        payload = json.dumps(record.to_dict(), ensure_ascii=False, indent=2)
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, target)
        return target

    def load(self, task_id: str) -> Optional[TaskRecord]:
        """读一个任务；文件不存在、JSON 损坏、字段缺失都返回 ``None``，不抛。

        启动路径与「最近任务」列表都会调它，抛异常等于软件打不开 ——
        丢一个存档是可接受的降级，崩掉不是。
        """
        target = self.path_for(task_id)
        try:
            raw = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return TaskRecord.from_dict(raw)

    def list_tasks(self) -> list[TaskRecord]:
        """列出全部可读任务，按 ``updated_at`` 降序（最近动过的在前）。

        单个坏文件跳过而不是整轮失败：用户手改坏一个存档不该让「任务列表」
        整个变成错误页。
        """
        records: list[TaskRecord] = []
        try:
            entries = list(self.root.iterdir())
        except OSError:
            return records
        for entry in entries:
            # 只看 .json：.json.tmp 是原子写的中间产物，可能因为断电残留
            if entry.suffix != ".json" or not entry.is_file():
                continue
            record = self.load(entry.stem)
            if record is not None:
                records.append(record)
        records.sort(key=lambda item: item.updated_at, reverse=True)
        return records

    def unfinished(self) -> list[TaskRecord]:
        """只返回「还有可续跑项」的任务（``has_pending`` 为真）。"""
        return [record for record in self.list_tasks() if record.has_pending]

    def delete(self, task_id: str) -> bool:
        """删掉一个任务的存档文件；成功返回 True，不存在返回 False。

        先判存在再删：``unlink(missing_ok=True)`` 在部分网络盘上仍会抛，
        而且「本来就没有」和「删成功」对调用方是两种结果，必须能区分。
        """
        target = self.path_for(task_id)
        if not target.is_file():
            return False
        try:
            target.unlink()
        except OSError:
            return False
        return True


def _stat_of(path: Path) -> tuple[float, int]:
    """取 ``(mtime, size)``；文件不存在或不可访问时返回 ``(-1.0, -1)``。

    用 ``-1`` 而不是 ``0`` 表示缺失：真实的空文件 size 就是 0，混用会让
    「文件已被删除」与「文件变成空」这两件不同的事看起来一样。
    """
    try:
        stat = path.stat()
    except OSError:
        return -1.0, -1
    return stat.st_mtime, stat.st_size


def record_from_tracks(
    tracks: list[Track], *, kind: str, params: dict[str, Any], task_id: str = ""
) -> TaskRecord:
    """从当前曲目列表建一份存档快照。

    ``task_id`` 为空时按时间戳 + 随机后缀生成：时间戳让文件名天然按时间排序，
    后缀防同一秒内建两个任务时互相覆盖。

    每项的 ``mtime``/``size`` 在**这一刻**取：它们就是「处理前」的基线，
    续跑时的 stale 判定全部以它为准。
    """
    now = time.time()
    if not task_id:
        task_id = f"{int(now)}-{uuid.uuid4().hex[:6]}"
    items: list[TaskItem] = []
    for track in tracks:
        mtime, size = _stat_of(Path(track.path))
        items.append(TaskItem(path=str(track.path), mtime=mtime, size=size))
    return TaskRecord(
        id=task_id,
        kind=kind,
        created_at=now,
        updated_at=now,
        params=dict(params),
        items=items,
    )


def _status_to_track_status(status: str) -> Optional[TrackStatus]:
    """把持久化状态映射回 ``TrackStatus``（仅用于界面展示）。

    只有「已处理完」的三种有明确对应；pending/failed 保持原样由调用方决定
    —— 把 failed 直接映射成 ``TrackStatus.FAILED`` 会让重试前的列表先红一遍。
    """
    if status == ITEM_DONE:
        return TrackStatus.DONE
    if status == ITEM_SKIPPED:
        return TrackStatus.SKIPPED
    if status == ITEM_STALE:
        return TrackStatus.NEEDS_REVIEW
    return None


def apply_statuses(record: TaskRecord, tracks: list[Track]) -> None:
    """把存档里的状态回写到 tracks（只动 ``status`` 与 ``notes``，不碰标签）。

    为什么按 **path 字符串** 匹配而不是下标：两次运行之间用户完全可能增删
    曲目，下标一旦错位，状态就会贴到别的歌上 —— 那种错误用户看不出来，
    却会让「已完成」的判定彻底失效。

    两边对不上的项一律静默忽略：record 里有而 tracks 里没有（文件被移除），
    或 tracks 里有而 record 里没有（新加的文件，保持原状态待处理），
    都是正常场景，不是错误。
    """
    by_path = {str(track.path): track for track in tracks}
    for item in record.items:
        track = by_path.get(item.path)
        if track is None:
            continue
        mapped = _status_to_track_status(item.status)
        if mapped is not None:
            track.status = mapped
        # notes 是 list[str]，把存档里的备注补在最前：它是「上次为什么这样」的
        # 解释，比本次新产生的说明更需要被看到。
        if item.note:
            if item.note not in track.notes:
                track.notes.insert(0, item.note)
        if item.error:
            if item.error not in track.notes:
                track.notes.insert(0, item.error)


def resumable_tracks(
    tracks: list[Track], record: TaskRecord
) -> tuple[list[Track], list[Track]]:
    """挑出「该续跑」和「该跳过」的两组曲目，返回 ``(to_run, to_skip)``。

    - ``to_run``：pending 与 failed —— 失败项要重试，这是「已完成项不重做，
      只续跑 pending/failed」的直译。
    - ``to_skip``：done / skipped / stale。**stale 必须跳过**：源文件已被改动，
      上一轮的结论不再可信；跳过而不是自动重算，是因为重算会在用户不知情的
      情况下覆盖他刚改过的文件。

    存档里没有的曲目（用户新加的）算 ``to_run``：新文件当然要处理。
    """
    by_path = {item.path: item for item in record.items}
    to_run: list[Track] = []
    to_skip: list[Track] = []
    for track in tracks:
        item = by_path.get(str(track.path))
        if item is None:
            to_run.append(track)
            continue
        if item.status in _FINISHED:
            to_skip.append(track)
        else:
            to_run.append(track)
    return to_run, to_skip


def refresh_staleness(record: TaskRecord) -> int:
    """用磁盘现状校验每一项，把变了的项标成 ``stale``，返回变动数量。

    判定规则：``mtime`` 相差超过 ``MTIME_TOLERANCE_SEC``，或 ``size`` 不等。
    文件已不存在也算 stale —— 它同样不能重跑，重跑一个已删除的文件只会
    换来一条 FAILED，不如在载入时就明确告诉用户「这些已不可用」。

    已经是 stale 的项不重复计数：``refresh_staleness`` 可能被调多次，
    每次都把同一批项算成「新变动」会让界面提示数量虚高。
    """
    changed = 0
    for item in record.items:
        mtime, size = _stat_of(Path(item.path))
        if size < 0:
            # 文件不存在（或不可访问）
            if item.status != ITEM_STALE:
                item.status = ITEM_STALE
                changed += 1
            continue
        if abs(mtime - item.mtime) > MTIME_TOLERANCE_SEC or size != item.size:
            if item.status != ITEM_STALE:
                item.status = ITEM_STALE
                changed += 1
    return changed
