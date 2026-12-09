"""处理报表导出：CSV / Excel（需求 3.6.8）。

Excel 中文乱码的根因是缺少 BOM，这里统一写 ``utf-8-sig``，双击即可正常打开。
"""

from __future__ import annotations

import csv
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from .model import Track, TrackStatus

COLUMNS = [
    ("文件名", "name"),
    ("状态", "status"),
    ("歌手", "artist"),
    ("歌名", "title"),
    ("专辑", "album"),
    ("年份", "date"),
    ("流派", "genre"),
    ("格式", "format"),
    ("规格", "spec"),
    ("无损", "lossless"),
    ("采样率", "sample_rate"),
    ("位深", "bit_depth"),
    ("码率", "bitrate"),
    ("时长", "duration"),
    ("无损鉴定", "authenticity"),
    ("匹配置信度", "confidence"),
    ("匹配来源", "source"),
    ("变更字段", "changed"),
    ("备份文件", "backup"),
    ("耗时(ms)", "elapsed"),
    ("说明", "notes"),
    ("完整路径", "path"),
]


def _row(track: Track) -> dict[str, str]:
    """把一首曲目摊平成「列键 → 文本」的字典（CSV 一行的原始数据）。

    ``notes`` 用 ``" | "`` 拼接：多行备注直接拼进去会让 CSV 里出现裸换行，
    Excel 打开时行数错乱。
    """
    info = track.info
    return {
        "name": track.path.name,
        "status": track.status.value,
        "artist": track.working.artist,
        "title": track.working.title,
        "album": track.working.album,
        "date": track.working.date,
        "genre": track.working.genre,
        "format": info.fmt,
        "spec": info.spec_text,
        "lossless": "是" if info.lossless else "否",
        "sample_rate": str(info.sample_rate or ""),
        "bit_depth": str(info.bit_depth or ""),
        "bitrate": str(info.bitrate or ""),
        "duration": info.duration_text,
        "authenticity": (
            f"{track.authenticity.verdict}（{track.authenticity.detail_text}）"
            if track.authenticity is not None else ""
        ),
        "confidence": f"{track.confidence:.0%}" if track.confidence else "",
        "source": track.source,
        "changed": ",".join(track.changed_fields),
        "backup": str(track.backup_path or ""),
        "elapsed": str(track.elapsed_ms),
        "notes": " | ".join(track.notes),
        "path": str(track.path),
    }


def export_csv(
    tracks: Iterable[Track],
    target: Path | str,
    *,
    only: Optional[set[TrackStatus]] = None,
) -> Path:
    """导出 CSV 报表，返回实际写入的路径。

    ``encoding="utf-8-sig"``：带 BOM 的 UTF-8 是 Excel 双击打开中文不乱码的
    唯一可靠方式（``utf-8`` 在简体中文 Windows 上会被按 GBK 解码）。

    ``newline=""`` 交给 csv 模块自己管换行：不加会在 Windows 上产出空行。
    """
    target = Path(target)
    target.parent.mkdir(parents=True, exist_ok=True)
    rows = [t for t in tracks if only is None or t.status in only]
    with target.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow([c[0] for c in COLUMNS])
        for track in rows:
            data = _row(track)
            writer.writerow([data[key] for _, key in COLUMNS])
    return target


def default_report_name(prefix: str = "处理报表") -> str:
    """默认报表文件名（前缀 + 到秒的时间戳）。

    精确到秒：同一批处理里可能连续导出两次，同名会静默覆盖上一份。
    """
    return f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}.csv"


def summarize(tracks: Iterable[Track]) -> dict[str, int]:
    """按状态统计曲目数量（``{状态文本: 数量}``）。

    键用状态的显示文本而不是枚举名：这些数字直接喂给状态栏与统计卡，
    省掉一层映射；代价是改了状态文案就要同步改读取方，因此状态文本视为稳定契约。
    """
    stats: dict[str, int] = {}
    for track in tracks:
        key = track.status.value
        stats[key] = stats.get(key, 0) + 1
    return stats


@dataclass
class RunSummary:
    total: int = 0
    done: int = 0
    failed: int = 0
    skipped: int = 0
    unsupported: int = 0
    review: int = 0
    elapsed_sec: float = 0.0

    @classmethod
    def of(cls, tracks: list[Track], elapsed: float = 0.0) -> "RunSummary":
        """从曲目列表汇总一次运行的统计（按状态计数）。

        ``elapsed`` 由调用方传入而不是在这里掐表：耗时要覆盖整个批处理
        （含准备与收尾），在这里取时间只能量到汇总这一瞬间。
        """
        s = cls(total=len(tracks), elapsed_sec=elapsed)
        for t in tracks:
            if t.status is TrackStatus.DONE:
                s.done += 1
            elif t.status is TrackStatus.FAILED:
                s.failed += 1
            elif t.status is TrackStatus.SKIPPED:
                s.skipped += 1
            elif t.status is TrackStatus.UNSUPPORTED:
                s.unsupported += 1
            elif t.status is TrackStatus.NEEDS_REVIEW:
                s.review += 1
        return s

    def text(self) -> str:
        """一行可读的汇总文案（共 N 首：完成/失败/待确认/跳过/不支持）。

        顺序按「用户关心的优先级」排列，完成在最前；「不支持」放最后，
        它是预期情况而不是错误。
        """
        return (
            f"共 {self.total} 首：完成 {self.done}，失败 {self.failed}，"
            f"待确认 {self.review}，跳过 {self.skipped}，不支持 {self.unsupported}"
        )
