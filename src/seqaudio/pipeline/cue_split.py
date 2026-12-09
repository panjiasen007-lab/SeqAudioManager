"""CUE 整轨分轨导出：把 WAV/APE/FLAC + CUE 按索引切成独立文件（需求 3.1.2 模式 2）。

歌词/标签匹配策略
------------------
整轨文件本身没有分轨标签，CUE 才是每首歌元数据的唯一来源。切分时：

1. **标签** 直接取自 CUE —— 歌名/歌手/专辑/轨号/年份/流派都是抓轨者手写，
   比任何联网匹配都准；
2. **歌词** 用「歌名 + 歌手 + 专辑 + 分轨时长」联网匹配 —— 其中**分轨时长
   是 CUE 提供的精确值**，LRCLIB 会用它做时长校验，能把同名歌的错配歌词
   挡在门外，这是比「只用歌名」准得多的关键；
3. **封面** 复用整轨内嵌封面，没有则按专辑联网补一张。

切分用 ffmpeg 的 ``-c copy``（无损、秒级），标签用 ``write_tags`` 写进新文件，
歌词内嵌到标签的 lyrics 字段（可另行导出 .lrc）。
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from ..core.model import Tags, Track
from ..core.tags import write_tags
from ..net import aggregator
from ..net.http import HttpClient

log = logging.getLogger(__name__)

#: 分轨输出格式
FORMAT_FLAC = "flac"   # 无损压缩，体积约为原盘 60%
FORMAT_WAV = "wav"     # 无压缩 PCM，体积与原盘基本一致
_SUFFIX = {FORMAT_FLAC: ".flac", FORMAT_WAV: ".wav"}
_FORMAT_LABEL = {FORMAT_FLAC: "FLAC", FORMAT_WAV: "WAV"}


def normalise_format(value: str | None) -> str:
    """把配置里的格式字符串收敛成 ``flac`` / ``wav``。

    配置文件是用户能直接编辑的，也可能来自旧版本（没有这个键）。任何
    不认识的值一律回落到 FLAC —— 它是体积和安全性的平衡点，也不会因为
    拼错一次就悄悄产出几百 MB 的 WAV。
    """
    text = (value or "").strip().lower()
    if text in ("wav", "wave", "pcm", "uncompressed", "无压缩"):
        return FORMAT_WAV
    return FORMAT_FLAC


def format_suffix(value: str | None) -> str:
    """格式码 → 输出文件后缀（``.flac`` / ``.wav``）。"""
    return _SUFFIX[normalise_format(value)]


def format_label(value: str | None) -> str:
    """格式码 → 界面上显示的格式名（含体积说明）。"""
    return _FORMAT_LABEL[normalise_format(value)]


@dataclass
class SplitSummary:
    total: int = 0        # 待切分的轨数
    created: int = 0      # 成功写出的文件数
    with_lyrics: int = 0  # 匹配到歌词的轨数
    failed: int = 0       # 切分/写入失败数
    elapsed_sec: float = 0.0

    def text(self) -> str:
        """分轨导出的汇总文案（成功/总数、带歌词、失败）。

        ``created/total`` 用分数形式而不是两个独立数字：用户一眼就能看出
        「12 轨里出了 3 个」这种部分失败，比读两个数字再自己减更快。
        """
        return (
            f"分轨导出：成功 {self.created}/{self.total}，"
            f"带歌词 {self.with_lyrics}，失败 {self.failed}"
        )


def _find_ffmpeg() -> Optional[str]:
    """取 ffmpeg 路径；导入失败或找不到时返回 ``None``。

    包 ``except Exception`` 是因为 ``core.authenticity`` 在导入时会连带
    尝试加载 imageio_ffmpeg，缺包时抛的是 ``ImportError`` 而非业务异常 ——
    分轨模块不该因此整块不可用，找不到就由上层给出「缺解码组件」的提示。
    """
    try:
        from ..core.authenticity import find_ffmpeg

        return find_ffmpeg()
    except Exception:  # noqa: BLE001
        return None


def split_one(
    ffmpeg: str,
    src: Path,
    dst: Path,
    start_sec: float,
    duration_sec: float,
    *,
    output_format: str = FORMAT_FLAC,
    bit_depth: int = 16,
) -> bool:
    """用 ffmpeg 切出 [start, start+duration) 一段，按 ``output_format`` 输出。

    先写临时文件，校验时长无误后再原子替换到目标路径：
    * 中断/失败不会留下半截 FLAC；
    * 目标已存在时也能安全覆盖（修复历史坏分轨）。

    ``output_format``：
    * ``flac`` —— 无损压缩，体积约为原盘的 60%；
    * ``wav``  —— 无压缩 PCM，体积与原盘基本一致。位深**跟随源文件**
      （24bit 源出 pcm_s24le，不会偷偷降到 16bit）。
    """
    from ..core.probe import probe

    duration_sec = max(0.1, duration_sec)
    fmt = normalise_format(output_format)
    tmp = dst.with_name(dst.stem + ".seqaudio.tmp" + dst.suffix)
    if fmt == FORMAT_WAV:
        codec = "pcm_s24le" if (bit_depth or 16) > 16 else "pcm_s16le"
        codec_args = ["-c:a", codec, "-f", "wav"]
    else:
        codec_args = ["-c:a", "flac"]
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        "-ss", f"{start_sec:.3f}",
        "-t", f"{duration_sec:.3f}",
        "-i", str(src),
        "-map", "0:a:0",
        "-map_metadata", "-1",
        "-vn", "-sn", "-dn",
        *codec_args,
        "-y", str(tmp),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, timeout=600,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        log.warning("切分失败 %s：%s", src.name, exc)
        tmp.unlink(missing_ok=True)
        return False
    if proc.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return False
    # 校验时长：CUE 的毫秒索引与编码器输出的时间基可能有细微差，
    # 允许 0.35 秒误差；差得多说明切分位置/时长算错了，不能落盘。
    try:
        actual = probe(tmp, with_cue=False).info.duration or 0.0
    except Exception:  # noqa: BLE001
        actual = 0.0
    if actual <= 0 or abs(actual - duration_sec) > 0.35:
        log.warning(
            "分轨时长异常 %s：期望 %.2fs，实际 %.2fs", dst.name, duration_sec, actual
        )
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(dst)
    return True


def _safe_filename(number: int, title: str, suffix: str = ".flac") -> str:
    """按「序号 - 歌名.后缀」生成安全的输出文件名。

    ``\\/:*?"<>|`` 这九个字符在 Windows 上是非法字符，不替换会直接
    ``OSError``；用下划线替换而不是删除，能保住字符位置、避免两个不同
    歌名撞成同一个文件名。

    歌名为空时回退 ``Track NN``：CUE 里没有 TITLE 行很常见，
    空名字会让所有轨都变成 ``01 - .flac`` 这样互相覆盖。
    """
    title = (title or "").strip() or f"Track {number:02d}"
    for ch in '\\/:*?"<>|':
        title = title.replace(ch, "_")
    return f"{number:02d} - {title}{suffix}"


def _entry_bounds(
    sheet, index: int, total_ms: int, trim_pregap: bool
) -> tuple[int, int]:
    """返回第 ``index`` 轨的 ``(start_ms, duration_ms)``。

    默认沿用 EAC/CUE 习惯：轨尾到下一轨 INDEX 01（预间隙归入前一轨）。
    ``trim_pregap=True`` 时改到下一轨 INDEX 00，即去掉轨尾预间隙。
    """
    entry = sheet.tracks[index]
    end_ms = entry.end_ms
    if index + 1 < len(sheet.tracks):
        nxt = sheet.tracks[index + 1]
        if trim_pregap:
            boundary = nxt.pregap_ms if nxt.pregap_ms > entry.start_ms else nxt.start_ms
            if boundary > entry.start_ms:
                end_ms = boundary
    elif total_ms > 0:
        end_ms = total_ms
    return entry.start_ms, max(0, end_ms - entry.start_ms)


def _pregap_has_audio(
    ffmpeg: str, src: Path, start_sec: float, end_sec: float
) -> bool:
    """预间隙 [INDEX 00, INDEX 01) 里是否藏有真实音频。

    有些 CD 会把隐藏曲/加长尾奏放在预间隙里（实测本样本第 13→14 轨之间
    就有约 2 分钟 -10dB 的内容）。这种间隙绝不能按静音裁掉，否则丢音频。
    在间隙的 10% / 50% / 90% 各取 ≤1 秒做 RMS 检测，超过 -75dBFS 即视为有内容。
    """
    duration = end_sec - start_sec
    if duration <= 0.3 or end_sec <= start_sec:
        return False
    import numpy as np

    for frac in (0.1, 0.5, 0.9):
        ss = start_sec + duration * frac
        take = min(1.0, max(0.2, end_sec - ss))
        cmd = [
            ffmpeg, "-hide_banner", "-loglevel", "error",
            "-ss", f"{ss:.3f}", "-t", f"{take:.3f}",
            "-i", str(src), "-map", "0:a:0", "-ac", "1",
            "-f", "s16le", "-acodec", "pcm_s16le", "-",
        ]
        try:
            proc = subprocess.run(
                cmd, capture_output=True, timeout=60,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (subprocess.TimeoutExpired, OSError):
            return True  # 检测失败时保守处理：不裁剪
        if proc.returncode != 0 or not proc.stdout:
            continue
        data = np.frombuffer(proc.stdout, dtype="<i2")
        if data.size == 0:
            continue
        rms = float(np.sqrt(np.mean(data.astype(np.float64) ** 2)))
        dbfs = 20.0 * np.log10(max(rms, 1.0) / 32768.0)
        if dbfs > -75.0:
            return True
    return False


def split_cue_sheet(
    track: Track,
    output_dir: Path,
    client: HttpClient,
    *,
    use_lrclib: bool = True,
    use_netmusic: bool = True,
    use_qqmusic: bool = True,
    fetch_lyrics: bool = True,
    trim_pregap: bool = False,
    output_format: str = FORMAT_FLAC,
    on_progress=None,
    cancel=None,
) -> SplitSummary:
    """把整轨 ``track`` 按 ``track.cue`` 切分成独立文件，写标签 + 匹配歌词。

    ``output_dir`` 是输出目录；每个分轨文件名 ``NN - 标题.flac``（或 ``.wav``）。
    ``trim_pregap=True`` 时每轨在下一轨 INDEX 00 截止（去掉轨尾静音预间隙）；
    若预间隙里检测到真实音频（隐藏曲/尾奏），自动保留，不裁内容。
    ``output_format`` 见 :func:`normalise_format`：``flac`` 无损压缩、``wav`` 无压缩。
    """
    sheet = track.cue
    if sheet is None or len(sheet.tracks) <= 1:
        return SplitSummary(total=0, elapsed_sec=0.0)

    # SACD ISO 不是 ffmpeg 能解码的容器：一次调用 sacd_extract 导出全部 DSF
    if getattr(sheet, "sacd", False):
        return split_sacd_sheet(
            track, output_dir, client,
            use_lrclib=use_lrclib,
            use_netmusic=use_netmusic,
            use_qqmusic=use_qqmusic,
            fetch_lyrics=fetch_lyrics,
            on_progress=on_progress,
            cancel=cancel,
        )

    ffmpeg = _find_ffmpeg()
    if ffmpeg is None:
        return SplitSummary(total=len(sheet.tracks), failed=len(sheet.tracks))

    # 末轨的 end_ms 依赖整轨总时长；CUE 自身只给出下一轨的起点。
    total_sec = track.info.duration or 0.0
    if total_sec <= 0:
        from ..core.probe import probe as _probe

        try:
            total_sec = _probe(track.path, with_cue=False).info.duration or 0.0
        except Exception:  # noqa: BLE001
            total_sec = 0.0
    if total_sec <= 0:
        # 某些容器（APE/DFF 等）mutagen 读不到时长，退回 ffmpeg
        from ..core.authenticity import _probe_duration

        try:
            total_sec = _probe_duration(ffmpeg, track.path)
        except Exception:  # noqa: BLE001
            total_sec = 0.0
    from ..core.cue import fill_durations

    fill_durations(sheet, total_sec)

    output_dir.mkdir(parents=True, exist_ok=True)
    total = len(sheet.tracks)
    total_ms = int(total_sec * 1000)
    summary = SplitSummary(total=total)
    started = time.perf_counter()

    # 整轨内嵌封面（切分后复用到每个分轨）
    embedded_cover = track.working.cover or track.original.cover
    embedded_mime = track.working.cover_mime or track.original.cover_mime

    for index, entry in enumerate(sheet.tracks, start=1):
        if cancel is not None and cancel.is_set():
            break

        title = entry.title or f"Track {entry.number:02d}"
        artist = entry.performer or sheet.performer or ""
        album = sheet.album or sheet.title or ""
        start_ms, duration_ms = _entry_bounds(sheet, index - 1, total_ms, trim_pregap)
        # 安全保护：预间隙里有音频（隐藏曲/尾奏）时不裁，避免丢内容
        if trim_pregap and index < total:
            nxt = sheet.tracks[index]
            candidate_end = nxt.pregap_ms
            default_end = nxt.start_ms
            if (
                entry.start_ms < candidate_end < default_end
                and _pregap_has_audio(
                    ffmpeg, track.path,
                    candidate_end / 1000.0, default_end / 1000.0,
                )
            ):
                log.warning(
                    "轨 %s 的预间隙含音频（%.1fs），已保留而不裁剪",
                    entry.number, (default_end - candidate_end) / 1000.0,
                )
                duration_ms = default_end - entry.start_ms
        expected = duration_ms / 1000.0

        dst = output_dir / _safe_filename(
            entry.number, title, suffix=format_suffix(output_format)
        )
        if expected <= 0.05:
            log.warning("轨 %s 时长为 %.2fs，跳过：CUE 索引可能不完整", entry.number, expected)
            summary.failed += 1
            if on_progress is not None:
                on_progress(index, total)
            continue

        reuse = False
        if dst.exists():
            # 已有输出先验时长：历史坏分轨（例如末轨 0.1s）要重切，不能盲目复用
            from ..core.probe import probe as _probe

            try:
                actual = _probe(dst, with_cue=False).info.duration or 0.0
            except Exception:  # noqa: BLE001
                actual = 0.0
            reuse = abs(actual - expected) <= 0.35
            if not reuse:
                log.info("重切异常分轨 %s：已有 %.2fs，应为 %.2fs", dst.name, actual, expected)

        if not reuse:
            ok = split_one(
                ffmpeg, track.path, dst,
                start_ms / 1000.0, expected,
                output_format=output_format,
                bit_depth=track.info.bit_depth or 16,
            )
            if not ok:
                summary.failed += 1
                if on_progress is not None:
                    on_progress(index, total)
                continue

        tags = Tags(
            title=title,
            artist=artist,
            album=album,
            albumartist=sheet.performer or "",
            date=sheet.date or "",
            genre=sheet.genre or "",
            track=f"{entry.number}/{total}",
        )
        if embedded_cover:
            tags.cover = embedded_cover
            tags.cover_mime = embedded_mime

        # 歌词：歌名 + 歌手 + 专辑 + 分轨时长（CUE 给的精确时长）
        if fetch_lyrics:
            lyrics = aggregator.fetch_lyrics(
                client, title, artist, album, expected,
                use_lrclib=use_lrclib, use_netmusic=use_netmusic, use_qqmusic=use_qqmusic,
            )
            if lyrics is not None and lyrics.text:
                tags.lyrics = lyrics.text
                summary.with_lyrics += 1

        result = write_tags(dst, tags)
        if result.ok:
            summary.created += 1
        elif dst.exists():
            # 标签写不进去不该让整轨算失败：音频已经切好了，标不标签是次要问题。
            # WAV 的 ID3 支持面比 FLAC 的 Vorbis comment 窄，这条路径会更常走到。
            log.warning(
                "分轨标签写入失败 %s：%s（音频已导出）", dst.name, result.message
            )
            summary.created += 1
        else:
            summary.failed += 1

        if on_progress is not None:
            on_progress(index, total)

    summary.elapsed_sec = time.perf_counter() - started
    return summary


# ---------------------------------------------------------------- SACD ISO


def _local_cover(folder: Path) -> tuple[Optional[bytes], str]:
    """读取 ISO 同目录的 cover/folder/front 等封面图。"""
    from ..core.cover import COVER_EXTS, COVER_NAMES

    try:
        entries = {p.name.lower(): p for p in folder.iterdir() if p.is_file()}
    except OSError:
        return None, ""
    for name in COVER_NAMES:
        for ext in COVER_EXTS:
            path = entries.get(f"{name}{ext}")
            if path is None:
                continue
            try:
                data = path.read_bytes()
            except OSError:
                continue
            if len(data) <= 64:
                continue
            mime = {
                ".png": "image/png",
                ".webp": "image/webp",
                ".gif": "image/gif",
                ".bmp": "image/bmp",
            }.get(ext, "image/jpeg")
            return data, mime
    return None, ""


def _dsf_duration(path: Path) -> float:
    """读 DSF/DFF 文件的时长（失败返回 0）。

    ``with_cue=False``：这里只需要这个文件本身的时长，带 CUE 探测会去
    找同目录的 CUE 并展开，白白多做一轮 IO 还可能拿到分轨时长。
    包 ``except`` 是因为刚写出的 DSF 可能还没被刷到磁盘，探测会失败。
    """
    from ..core.probe import probe as _probe

    try:
        return _probe(path, with_cue=False).info.duration or 0.0
    except Exception:  # noqa: BLE001
        return 0.0


def _run_sacd_extract(
    tool: str,
    iso: Path,
    temp_dir: Path,
    numbers: list[int],
    cancel=None,
) -> tuple[int, bool]:
    """一次导出全部选中轨；返回 ``(退出码, 是否被取消)``。"""
    from ..core.sacd import tool_cwd

    log_path = temp_dir / "sacd_extract.log"
    command = [
        tool, "-2", "-s", "-c",
        "-t", ",".join(str(n) for n in numbers),
        "-y", str(temp_dir),
        "-i", str(iso),
    ]
    cancelled = False
    with log_path.open("wb") as handle:
        proc = subprocess.Popen(
            command,
            stdout=handle,
            stderr=subprocess.STDOUT,
            cwd=tool_cwd(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        while proc.poll() is None:
            if cancel is not None and cancel.is_set():
                cancelled = True
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
                break
            time.sleep(0.2)
    return proc.returncode or 0, cancelled


def split_sacd_sheet(
    track: Track,
    output_dir: Path,
    client: HttpClient,
    *,
    use_lrclib: bool = True,
    use_netmusic: bool = True,
    use_qqmusic: bool = True,
    fetch_lyrics: bool = True,
    on_progress=None,
    cancel=None,
) -> SplitSummary:
    """把 SACD ISO 导出为 ``NN - 标题.dsf``，写标签并嵌入同目录封面。

    一次命令导出全部轨（比逐轨调用省很多读盘时间），输出先在临时目录，
    校验时长后再按我们的命名规则移入目标目录 —— ``sacd_extract`` 会自建
    以专辑名命名的子目录，且标题栏是 ``unknown track title``。
    """
    from ..core.probe import is_placeholder_title
    from ..core.sacd import find_sacd_extract

    sheet = track.cue
    if sheet is None or len(sheet.tracks) <= 1:
        return SplitSummary(total=0, elapsed_sec=0.0)

    total = len(sheet.tracks)
    tool = find_sacd_extract()
    if tool is None:
        log.error("未找到 sacd_extract，无法导出 SACD ISO")
        return SplitSummary(total=total, failed=total)

    output_dir.mkdir(parents=True, exist_ok=True)
    summary = SplitSummary(total=total)
    started = time.perf_counter()
    try:
        size_gb = track.path.stat().st_size / (1024 ** 3)
    except OSError:
        size_gb = 0.0
    log.info(
        "SACD 分轨：%s，%d 轨，镜像 %.1f GB（请确认目标磁盘空间充足）",
        track.path.name, total, size_gb,
    )

    temp_dir = Path(tempfile.mkdtemp(prefix=".seqaudio-sacd-", dir=str(output_dir)))
    try:
        if cancel is not None and cancel.is_set():
            return summary
        code, cancelled = _run_sacd_extract(
            tool, track.path, temp_dir,
            [entry.number for entry in sheet.tracks],
            cancel=cancel,
        )
        if cancelled:
            log.info("SACD 分轨已取消")
            return summary
        if code != 0:
            log_path = temp_dir / "sacd_extract.log"
            tail = ""
            try:
                tail = log_path.read_text("utf-8", errors="replace")[-300:]
            except OSError:
                pass
            log.error("sacd_extract 退出码 %s：%s", code, tail.strip())
            summary.failed = total
            return summary

        files = sorted(
            (path for path in temp_dir.rglob("*.dsf") if path.is_file()),
            key=lambda path: path.name.lower(),
        )
        by_number: dict[int, Path] = {}
        for path in files:
            match = re.match(r"(\d{1,3})\s*[-._ ]", path.name)
            if match:
                by_number.setdefault(int(match.group(1)), path)
        if not by_number:
            log.error("sacd_extract 未生成任何 DSF 文件")
            summary.failed = total
            return summary
        if len(by_number) < total:
            log.warning(
                "SACD 只导出 %d/%d 轨，缺失轨将计入失败", len(by_number), total
            )

        cover, cover_mime = _local_cover(track.path.parent)
        for index, entry in enumerate(sheet.tracks, start=1):
            if cancel is not None and cancel.is_set():
                break

            title = entry.title or f"Track {entry.number:02d}"
            artist = entry.performer or sheet.performer or ""
            album = sheet.album or sheet.title or ""
            expected = entry.duration
            dst = output_dir / _safe_filename(entry.number, title, suffix=".dsf")

            reuse = False
            if dst.exists():
                actual = _dsf_duration(dst)
                reuse = expected > 0.05 and actual > 0 and abs(actual - expected) <= 0.6
                if not reuse:
                    log.info("重导异常分轨 %s：已有 %.2fs，应为 %.2fs", dst.name, actual, expected)

            if not reuse:
                src = by_number.get(entry.number)
                if src is None or not src.exists():
                    log.warning("SACD 第 %s 轨未导出", entry.number)
                    summary.failed += 1
                    if on_progress is not None:
                        on_progress(index, total)
                    continue
                try:
                    if dst.exists():
                        dst.unlink()
                    shutil.move(str(src), str(dst))
                except OSError as exc:
                    log.warning("保存 SACD 分轨失败 %s：%s", dst.name, exc)
                    summary.failed += 1
                    if on_progress is not None:
                        on_progress(index, total)
                    continue

                actual = _dsf_duration(dst)
                if expected > 0.05 and (actual <= 0 or abs(actual - expected) > 0.6):
                    log.warning(
                        "SACD 分轨时长异常 %s：期望 %.2fs，实际 %.2fs",
                        dst.name, expected, actual,
                    )
                    dst.unlink(missing_ok=True)
                    summary.failed += 1
                    if on_progress is not None:
                        on_progress(index, total)
                    continue

            tags = Tags(
                title=title,
                artist=artist,
                album=album,
                albumartist=sheet.performer or "",
                date=sheet.date or "",
                genre=sheet.genre or "",
                track=f"{entry.number}/{total}",
            )
            if cover:
                tags.cover = cover
                tags.cover_mime = cover_mime

            if fetch_lyrics and not is_placeholder_title(title):
                lyrics = aggregator.fetch_lyrics(
                    client, title, artist, album, expected,
                    use_lrclib=use_lrclib,
                    use_netmusic=use_netmusic,
                    use_qqmusic=use_qqmusic,
                )
                if lyrics is not None and lyrics.text:
                    tags.lyrics = lyrics.text
                    summary.with_lyrics += 1

            result = write_tags(dst, tags)
            if result.ok:
                summary.created += 1
            else:
                log.warning("写入 SACD 分轨标签失败 %s：%s", dst.name, result.message)
                summary.failed += 1

            if on_progress is not None:
                on_progress(index, total)
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

    summary.elapsed_sec = time.perf_counter() - started
    return summary
