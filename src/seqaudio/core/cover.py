"""封面批量导出（需求 3.6.4 封面管理的一部分）。

把列表里已读到的封面（联网匹配到的，或原文件内嵌的）批量导出为图片文件，
命名 ``歌手 - 歌名``，按 mime 选择正确扩展名。只导出内存里已有的封面，
不去逐个重新解析磁盘 —— 一千首逐首读标签太慢，导出封面属于低频整理动作。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

from .model import Track

_SAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

#: Windows 保留设备名：即便带扩展名，``CON.jpg`` 仍会被解释成控制台设备。
#: 标签里的艺术家/歌名完全可能叫 ``CON``（比如某支乐队），不处理就会
#: 「导出显示成功、磁盘上找不到文件」。
_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul"}
    | {f"com{i}" for i in range(1, 10)}
    | {f"lpt{i}" for i in range(1, 10)}
)

_MIME_EXT = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/bmp": ".bmp",
}

#: 文件夹封面可被识别的既有命名（含大小写），避免重复生成
COVER_NAMES = ("cover", "folder", "front", "albumart", "album")
COVER_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")


def _ext_for_mime(mime: str) -> str:
    """MIME → 文件后缀；未知 MIME 回退 ``.jpg``。

    先按 ``;`` 切掉参数：封面接口常返回 ``image/jpeg; charset=binary``，
    不去掉后缀部分就永远匹配不到映射表。

    回退 ``.jpg`` 而不是抛错：绝大多数封面是 JPEG，猜错的代价只是文件名
    后缀与实际字节不符，而播放器看图靠魔数、不靠后缀。
    """
    return _MIME_EXT.get((mime or "").split(";")[0].strip(), ".jpg")


def safe_filename_stem(text: str, fallback: str = "cover") -> str:
    """把任意文本变成可安全落盘的文件名主干（不含扩展名）。

    只做文件名净化，**不做路径转换**，因此不需要防 ``..`` 穿越之外的额外措施
    （调用方一律把结果与 ``out_dir`` 拼接，见 :func:`export_covers`）。

    处理顺序有讲究：

    1. 非法字符（``\\ / : * ? " < > |`` 与控制字符）→ ``_``；
    2. 去掉首尾空白与点：Windows 不允许文件名以点结尾，``".."`` 里那两个点
       也必须先除掉，否则拼出来的是父目录；
    3. 折叠连续下划线，避免出现 ``A___B`` 这种难看名字；
    4. 命中保留设备名时加 ``_`` 前缀：``CON`` → ``_CON``（``CON.jpg`` 会打到控制台）；
    5. 超长截断到 120 字符，给 `` (10)`` 去重后缀和扩展名留出余量；
    6. 全部落空时用 ``fallback``。
    """
    cleaned = _SAFE.sub("_", text or "")
    cleaned = cleaned.strip().strip(".")
    cleaned = re.sub(r"_{2,}", "_", cleaned).strip("_")
    # 全是连接符（「.. - ..」这种艺术家/歌名都为空时的拼法）→ 视为无内容
    if not cleaned.strip(" -_"):
        return fallback
    cleaned = cleaned[:120].strip().strip("- ")
    # 任何位置再出现「.」都不该进入文件名主干，否则 ``-- .. --`` 会在上一步
    # 剥完后重新露出 ``..``（= 父目录）。
    cleaned = cleaned.replace(".", "_").strip("-_ ")
    if not cleaned:
        return fallback
    # 保留设备名必须放在所有 strip 之后判定：先加前缀再 strip 会被剥掉
    # （``_CON`` → ``CON``），等于没做。
    if cleaned.lower() in _RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def folder_has_cover(folder: Path) -> bool:
    """判断文件夹里是否已有封面图（cover.* / folder.* 等常见命名）。"""
    try:
        entries = {p.name.lower() for p in folder.iterdir() if p.is_file()}
    except OSError:
        return False
    for name in COVER_NAMES:
        for ext in COVER_EXTS:
            if f"{name}{ext}" in entries:
                return True
    return False


def first_cover(tracks: list[Track]) -> tuple[Optional[bytes], str]:
    """从一组曲目里取第一张内存封面（已匹配或内嵌的）。"""
    for track in tracks:
        data = track.working.cover or track.original.cover
        if data and len(data) > 64:
            mime = track.working.cover_mime or track.original.cover_mime or "image/jpeg"
            return data, mime
    return None, ""


def write_folder_cover(folder: Path, data: bytes, mime: str) -> Path:
    """把封面写为文件夹下的 cover.<ext>，返回写入路径。"""
    folder.mkdir(parents=True, exist_ok=True)
    ext = _ext_for_mime(mime)
    # 若已有 cover 且扩展名不同，只保留新的（旧的 cover 由调用方在写入前判断过）
    target = folder / f"cover{ext}"
    target.write_bytes(data)
    return target


def export_covers(tracks: list[Track], out_dir: Path) -> tuple[int, int]:
    """导出封面，返回 (成功数, 无封面数)。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    exported = 0
    skipped = 0
    seen: set[str] = set()

    for track in tracks:
        data = track.working.cover or track.original.cover
        if not data or len(data) <= 64:
            skipped += 1
            continue

        mime = track.working.cover_mime or track.original.cover_mime or "image/jpeg"
        ext = _MIME_EXT.get(mime.split(";")[0].strip(), ".jpg")

        artist = track.working.artist or track.original.artist or ""
        title = track.working.title or track.original.title or track.path.stem
        base = safe_filename_stem(f"{artist} - {title}".strip(" -_"), fallback=track.path.stem)
        if not base:
            base = safe_filename_stem(track.path.stem, fallback="cover")

        target = out_dir / f"{base}{ext}"
        index = 1
        while target.name.lower() in seen or target.exists():
            target = out_dir / f"{base} ({index}){ext}"
            index += 1
        target.write_bytes(data)
        seen.add(target.name.lower())
        exported += 1

    return exported, skipped
