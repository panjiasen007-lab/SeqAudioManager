"""后台线程：把纯 Python 的 Processor / 扫描器接到 Qt 信号上，保证 UI 不阻塞。"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QThread, Signal

from ..core.model import Track
from ..core.probe import probe, scan_folder, expand_cue_tracks
from ..core.report import RunSummary
from ..core.config import Settings
from ..pipeline.processor import BatchOptions, Processor

log = logging.getLogger(__name__)


class ScanWorker(QThread):
    """目录扫描 + 单文件探测。上千条文件也不会卡死界面。"""

    discovered = Signal(int)          # 已扫描数量（流式反馈）
    finishedScan = Signal(object)     # list[Track]
    failed = Signal(str)

    def __init__(
        self,
        paths: list[Path],
        recursive: bool = True,
        auto_align: bool = True,
        parent=None,
    ):
        """保存扫描参数，真正的活留给 ``run()``。

        ``paths`` 里目录与文件混传是故意的：用户拖一批进来时既可能拖文件夹也可能
        拖单曲。``auto_align`` 交给探测层处理「文件名里有曲序但没有标签」的情况，
        这里不做判断。
        """
        super().__init__(parent)
        self.paths = paths
        self.recursive = recursive
        self.auto_align = auto_align

    def run(self) -> None:
        """在子线程里扫完全部路径，最后一次性发 ``finishedScan``。

        两处约定：

        * **中断靠轮询**：``isInterruptionRequested()`` 只在每个顶层路径之间检查一次。
          目录内部的中断由 ``scan_folder`` 的 ``cancel`` 回调负责 —— 那里每扫一个
          文件回调一次，粒度更细。
        * **CUE 展开放在最后**：整轨文件先按「一首」入库，等全部扫完再展开成分轨。
          提前展开会让进度数字跳变（1 个文件变成 12 首），用户会以为扫重了。
        """
        tracks: list[Track] = []
        try:
            for path in self.paths:
                if self.isInterruptionRequested():
                    break
                if path.is_dir():
                    found = scan_folder(
                        path,
                        recursive=self.recursive,
                        auto_align=self.auto_align,
                        cancel=self.isInterruptionRequested,
                    )
                    tracks.extend(found)
                    self.discovered.emit(len(tracks))
                elif path.is_file():
                    tracks.append(probe(path, auto_align=self.auto_align))
                    self.discovered.emit(len(tracks))
            # 多轨 CUE 整轨展开成分轨，让列表显示所有歌曲
            tracks = expand_cue_tracks(tracks)
            self.finishedScan.emit(tracks)
        except Exception as exc:  # noqa: BLE001
            log.exception("扫描失败")
            self.failed.emit(str(exc))

    def cancel(self) -> None:
        """请求中断。只置标志位立刻返回，不 join —— 调用方是 UI 线程，
        阻塞等待会让界面假死。真正的退出由 ``run()`` 里的轮询决定。
        """
        self.requestInterruption()


class ProcessorWorker(QThread):
    """批处理线程。所有跨线程交互都通过 Signal，避免直接碰 UI 对象。"""

    trackUpdated = Signal(object)
    progressChanged = Signal(int, int)
    writeProgress = Signal(int, int)      # 第二阶段（落盘）进度
    coverProgress = Signal(int, int)      # 第五阶段（文件夹封面）进度
    coverSummary = Signal(object)         # CoverSummary
    phaseChanged = Signal(str)            # 当前阶段名
    logMessage = Signal(str, str)
    finishedRun = Signal(object)
    startedRun = Signal(int)

    def __init__(
        self,
        settings: Settings,
        tracks: list[Track],
        options: Optional[BatchOptions] = None,
        parent=None,
    ):
        """保存批处理上下文。

        ``options`` 缺省时建一个默认 ``BatchOptions``：调用方只关心「按当前设置跑」
        时不必自己构造，避免每个调用点各写一遍 ``BatchOptions()`` 而漏掉新加字段。
        """
        super().__init__(parent)
        self.settings = settings
        self.tracks = tracks
        self.options = options or BatchOptions()
        self._processor: Optional[Processor] = None

    def run(self) -> None:
        """跑完整批处理，无论成败都发 ``finishedRun``。

        异常路径也要发信号：主窗口收到它才会恢复「开始」按钮、收起进度条。
        不发就是界面永久卡在「处理中」，用户只能杀进程 —— 比处理失败严重得多。
        失败时用 ``RunSummary.of(tracks)`` 现场统计，让报告里至少能看到各状态计数。
        """
        self._processor = Processor(self.settings, on_event=self._on_event)
        try:
            summary = self._processor.run(self.tracks, self.options)
            self.finishedRun.emit(summary)
        except Exception as exc:  # noqa: BLE001
            log.exception("批处理异常")
            self.logMessage.emit("ERROR", f"批处理中断：{exc}")
            self.finishedRun.emit(RunSummary.of(self.tracks))

    def _on_event(self, kind: str, payload: object) -> None:
        """把 ``Processor`` 的通用事件回调翻译成具体 Qt 信号。

        ``Processor`` 在 ``pipeline`` 层，不认识 Qt；这里做唯一一次适配，用字符串
        ``kind`` 分派。新增事件类型只需在这里加一个分支，不用改 pipeline。
        """
        if kind == "track":
            self.trackUpdated.emit(payload)
        elif kind == "progress":
            index, total = payload  # type: ignore[misc]
            self.progressChanged.emit(int(index), int(total))
        elif kind == "write_progress":
            index, total = payload  # type: ignore[misc]
            self.writeProgress.emit(int(index), int(total))
        elif kind == "cover_progress":
            index, total = payload  # type: ignore[misc]
            self.coverProgress.emit(int(index), int(total))
        elif kind == "cover_summary":
            self.coverSummary.emit(payload)
        elif kind == "phase":
            self.phaseChanged.emit(str(payload))
        elif kind == "start":
            self.startedRun.emit(int(payload))  # type: ignore[arg-type]
        elif kind == "log":
            level, message = payload  # type: ignore[misc]
            self.logMessage.emit(str(level), str(message))
        elif kind == "finish":
            summary = payload
            if isinstance(summary, RunSummary):
                self.logMessage.emit("INFO", summary.text())

    def cancel(self) -> None:
        """转发取消请求给 ``Processor``。

        不用 ``requestInterruption()``：批处理的取消点散在读写文件之间，由 ``Processor``
        自己持有的标志位判断更可靠（它能在写文件的间隙立刻退出）。``_processor`` 可能
        还没创建（``run()`` 尚未进入），所以先判空。
        """
        if self._processor is not None:
            self._processor.cancel()


class MatchPreviewWorker(QThread):
    """单曲候选检索（手动搜索按钮 / 右键「重新匹配」）。"""

    finishedMatch = Signal(object, object)   # (track, MatchResult)
    failedMatch = Signal(object, str)

    def __init__(self, settings: Settings, track: Track, parent=None):
        """记录设置与要匹配的单曲。

        每次只处理一首：手动搜索、右键重新匹配都是单曲场景，批量匹配走
        ``ProcessorWorker``，两者不共用线程。
        """
        super().__init__(parent)
        self.settings = settings
        self.track = track

    def run(self) -> None:
        """现建一个 ``Processor`` 只为了拿它的 ``matcher()``。

        快照式构造（不在 ``__init__`` 里建）：``QThread`` 对象必需在 ``run()`` 里创建
        重量级资源，否则构造线程和运行线程不一致，容易踩到 Qt 的对象亲和性问题。
        ``need_lyrics=False`` —— 手动搜索只看候选是否正确，不顺手抓歌词。
        """
        try:
            processor = Processor(self.settings)
            matcher = processor.matcher()
            result = matcher.match(self.track, need_lyrics=False)
            self.finishedMatch.emit(self.track, result)
        except Exception as exc:  # noqa: BLE001
            log.exception("匹配失败")
            self.failedMatch.emit(self.track, str(exc))


class AuthenticityWorker(QThread):
    """批量真假无损鉴定。

    每个文件要跑 4 次 ffmpeg 解码 + FFT，单线程跑一千首太慢。
    ffmpeg 是子进程，用线程池并发即可（numpy 的 FFT 也会释放 GIL）。
    """

    trackDone = Signal(object, object)     # (track, AuthenticityResult)
    progressChanged = Signal(int, int)
    finishedAll = Signal(int, int, int)    # (真无损, 可疑, 无法判定)
    failed = Signal(str)

    def __init__(self, tracks: list[Track], workers: int = 4, parent=None):
        """记录待鉴定曲目与并发度。

        ``workers`` 下限钳到 1：并发度 0 会让 ``ThreadPoolExecutor`` 直接抛异常，
        而配置里读到 0 是很常见的（用户把滑块拖到底）。
        """
        super().__init__(parent)
        self.tracks = list(tracks)
        self.workers = max(1, workers)

    def run(self) -> None:
        """线程池并发鉴定，逐首发结果，最后发三类计数。

        几个容易踩的点：

        * **必须用线程池而非进程池**：``analyze`` 的重活是 ``subprocess`` 调 ffmpeg
          与 numpy FFT，两者都释放 GIL，线程足够；换进程池反而要为每个任务序列化
          ``Track``/``AudioInfo``，开销更大。
        * **取消只取消未开始的**：已提交的任务 ``cancel()`` 对运行中的无效，所以中断
          后照样把已完成的 ``pairs`` 交给一致性判定，不能让用户白等。
        * **同批一致性放在最后**：同一文件夹出处一致，个别漏网的按调制器指纹补判。
          这一步要在全部单曲结果出来后才能做，所以只能收尾阶段跑。
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        from ..core.authenticity import (
            AuthenticityResult,
            analyze,
            apply_batch_consensus,
        )

        total = len(self.tracks)
        if total == 0:
            self.finishedAll.emit(0, 0, 0)
            return

        pairs: list[tuple] = []
        try:
            with ThreadPoolExecutor(max_workers=self.workers) as pool:
                futures = {
                    pool.submit(analyze, t.path, t.info): t for t in self.tracks
                }
                for index, future in enumerate(as_completed(futures), start=1):
                    track = futures[future]
                    try:
                        result = future.result()
                    except Exception as exc:  # noqa: BLE001
                        log.exception("鉴定异常：%s", track.path)
                        result = AuthenticityResult(error=f"分析异常：{exc}")
                    pairs.append((track, result))
                    self.trackDone.emit(track, result)
                    self.progressChanged.emit(index, total)
                    if self.isInterruptionRequested():
                        for pending in futures:
                            pending.cancel()
                        break

            # ---- 同批一致性：同一文件夹出处一致，个别漏网的按调制器指纹补判 ----
            revised = apply_batch_consensus([(t.path, r) for t, r in pairs])
            if revised:
                by_path = {str(t.path): t for t, _ in pairs}
                for path, result in revised:
                    track = by_path.get(str(path))
                    if track is not None:
                        self.trackDone.emit(track, result)
                log.info(
                    "同批推定改判 %d 首：%s",
                    len(revised),
                    "、".join(p.name for p, _ in revised[:6]),
                )
        except Exception as exc:  # noqa: BLE001
            log.exception("批量鉴定失败")
            self.failed.emit(str(exc))

        true_count = suspect = unknown = 0
        for _track, result in pairs:
            if result.verdict == "无法判定":
                unknown += 1
            elif result.is_suspicious:
                suspect += 1
            else:
                true_count += 1
        self.finishedAll.emit(true_count, suspect, unknown)

    def cancel(self) -> None:
        """请求中断。已提交但未开始的任务会在 ``run()`` 里被逐个 ``cancel()``。"""
        self.requestInterruption()


class CoverWorker(QThread):
    """独立的「生成文件夹封面」操作：为每个文件夹确保一张 cover。"""

    progressChanged = Signal(int, int)
    summaryReady = Signal(object)         # CoverSummary
    logMessage = Signal(str, str)
    finished = Signal()
    failed = Signal(str)

    def __init__(self, settings: Settings, tracks: list[Track], parent=None):
        """记录设置与目标曲目。

        ``_cancel_event`` 先置 ``None``：``run()`` 才会创建真正的 ``threading.Event``。
        在 ``run()`` 之前调用 ``cancel()`` 会走判空分支静默返回，不会 AttributeError。
        """
        super().__init__(parent)
        self.settings = settings
        self.tracks = list(tracks)
        self._cancel_event = None

    def run(self) -> None:
        """为每个文件夹确保一张封面。

        * **先过滤再跑**：``UNSUPPORTED``（如 .m4a 无权限）与已不存在的文件直接剔除，
          否则逐个跑完才发现没目录可写，白花网络请求。
        * **``use_deezer=True`` 写死**：Deezer 不需要认证且封面质量稳定，作为兜底源；
          iTunes/网易云由设置控制（前者可能返回低分辨率，后者需要用户已配置）。
        * **``finished`` 放在 ``finally`` 之外最后发**：无论成功失败都要发，UI 靠它复位；
          但成功/失败的语义由 ``summaryReady``/``failed`` 先行表达。
        """
        import threading

        from ..core.model import TrackStatus
        from ..net.http import DiskCache, HttpClient
        from ..pipeline.covers import ensure_folder_covers

        cancel = threading.Event()
        self._cancel_event = cancel

        client = HttpClient(
            proxy=self.settings.http_proxy,
            timeout=self.settings.request_timeout,
            concurrency=self.settings.concurrency,
            cache=DiskCache(ttl_days=self.settings.cache_ttl_days),
            offline=self.settings.offline_mode,
        )
        targets = [
            t for t in self.tracks
            if t.status is not TrackStatus.UNSUPPORTED and t.path.exists()
        ]
        try:
            summary = ensure_folder_covers(
                targets,
                client,
                use_itunes=self.settings.use_itunes,
                use_netmusic=self.settings.use_netmusic,
                use_deezer=True,
                on_progress=lambda i, n, folder: self.progressChanged.emit(i, n),
                cancel=cancel,
            )
            self.summaryReady.emit(summary)
            self.logMessage.emit("INFO", summary.text())
        except Exception as exc:  # noqa: BLE001
            log.exception("文件夹封面生成失败")
            self.failed.emit(str(exc))
        self.finished.emit()

    def cancel(self) -> None:
        """置取消事件。

        不用 ``requestInterruption()``：``ensure_folder_covers`` 收的是 ``threading.Event``，
        传 Qt 的中断标志进去它也不认。
        """
        if self._cancel_event is not None:
            self._cancel_event.set()


class SplitCueWorker(QThread):
    """独立的「CUE 分轨导出」操作：把整轨 WAV/APE/FLAC + CUE 切成独立文件。"""

    progressChanged = Signal(int, int)
    summaryReady = Signal(object)         # SplitSummary
    logMessage = Signal(str, str)
    finished = Signal()
    failed = Signal(str)

    def __init__(self, settings: Settings, tracks: list[Track], output_dir: Path, parent=None):
        """记录设置、待切曲目与输出根目录。"""
        super().__init__(parent)
        self.settings = settings
        self.tracks = list(tracks)
        self.output_dir = output_dir
        self._cancel_event = None

    def run(self) -> None:
        """逐个整轨切分成分轨文件。

        * **按 path 去重**：分轨条目共享同一个整轨文件（12 首分轨指向同一个 .ape），
          不去重会把这个文件切 12 次。
        * **只挑多轨 CUE**：``len(t.cue.tracks) <= 1`` 说明这不是合集，切了也没意义。
        * **输出到 ``<stem>_分轨`` 子目录**：不写到输出根目录，避免十几个合集的
          同名分轨文件（``01.flac``）互相覆盖。
        * **累加而非赋值**：``summary`` 跨多个整轨累加，最后一次性交给对话框。
        """
        import threading

        from ..core.model import TrackStatus
        from ..net.http import DiskCache, HttpClient
        from ..pipeline.cue_split import SplitSummary, split_cue_sheet

        cancel = threading.Event()
        self._cancel_event = cancel

        client = HttpClient(
            proxy=self.settings.http_proxy,
            timeout=self.settings.request_timeout,
            concurrency=self.settings.concurrency,
            cache=DiskCache(ttl_days=self.settings.cache_ttl_days),
            offline=self.settings.offline_mode,
        )

        # 分轨条目共享同一整轨文件，按 path 去重，每个整轨文件只切分一次
        seen: set[str] = set()
        whole_tracks = []
        for t in self.tracks:
            if t.status is TrackStatus.UNSUPPORTED or not t.path.exists():
                continue
            key = str(t.path).lower()
            if key in seen or t.cue is None or len(t.cue.tracks) <= 1:
                continue
            seen.add(key)
            whole_tracks.append(t)

        summary = SplitSummary()
        try:
            for track in whole_tracks:
                if cancel.is_set():
                    break
                # 输出到整轨文件同目录的「<stem>_分轨」子目录
                out_dir = self.output_dir / f"{track.path.stem}_分轨"
                one = split_cue_sheet(
                    track, out_dir, client,
                    use_lrclib=self.settings.use_lrclib,
                    use_netmusic=self.settings.use_netmusic,
                    use_qqmusic=self.settings.use_qqmusic,
                    trim_pregap=self.settings.cue_split_trim_pregap,
                    output_format=self.settings.cue_split_format,
                    on_progress=lambda i, n: self.progressChanged.emit(i, n),
                    cancel=cancel,
                )
                summary.total += one.total
                summary.created += one.created
                summary.with_lyrics += one.with_lyrics
                summary.failed += one.failed
                summary.elapsed_sec += one.elapsed_sec
            self.summaryReady.emit(summary)
            self.logMessage.emit("INFO", summary.text())
        except Exception as exc:  # noqa: BLE001
            log.exception("分轨导出失败")
            self.failed.emit(str(exc))
        self.finished.emit()

    def cancel(self) -> None:
        """置取消事件；切分循环在每首之间检查一次。"""
        if self._cancel_event is not None:
            self._cancel_event.set()


class DedupScanWorker(QThread):
    """一键去重扫描：四阶段进度、可取消、单文件异常不影响整批。

    设计要点（与 ``AuthenticityWorker`` 同一套范式，不是另造一套）
    ------------------------------------------------------------
    * **指纹解码放在线程池里**（在 ``core.dedup`` 内）：ffmpeg 是子进程，
      ``subprocess.run`` 会释放 GIL，线程池即可并发，不需要进程池的序列化开销。
    * **``finishedAll`` 一定会发**：无论正常结束、取消还是异常，UI 的进度条与按钮
      都靠这一个信号复位。少发一次就是"进度条永远停在 87%"，比扫描失败更糟。
    * **取消不丢结果**：用户扫了 3 分钟点停止，已完成的分组必须照常交给对话框，
      只在标题上标「扫描未完成」。清空已完成结果等于惩罚等待。
    * **phase 走机器键**：``core.dedup.PHASE_*`` → 这里翻成 i18n 文案。core 层不能
      认识 i18n，UI 层不能硬编码中文，翻译点必须落在这一层。
    """

    phaseChanged = Signal(str)
    progressChanged = Signal(int, int)
    groupFound = Signal(object)
    finishedAll = Signal(object)
    failed = Signal(str)

    #: 机器键 → i18n key（顺序即阶段顺序）。
    #:
    #: 序号**不写进译文**，由 ``dedup_phase_prefix`` 模板在这里拼（见
    #: ``_phase_text``）。旧版把「N/4」写死在每条译文里，加一个阶段就要改
    #: 8 种语言、漏改一处就是永久错号 —— D0 让阶段从 4 变 5 时正是这种情况。
    #:
    #: ``acoustid`` 排第一是因为它就是「最强判据先跑」，且它只在用户显式开启
    #: D0 时才出现在 ``_phases`` 里（见 ``__init__``）。
    PHASE_KEYS: tuple[tuple[str, str], ...] = (
        ("acoustid", "dedup_phase_acoustid"),
        ("build", "dedup_phase_build"),
        ("hash", "dedup_phase_hash"),
        ("fingerprint", "dedup_phase_fingerprint"),
        ("meta", "dedup_phase_meta"),
    )

    def __init__(self, tracks: list[Track], options, parent=None, settings=None):
        """记录待扫描曲目、去重选项与设置。

        ``settings`` 是 D0 档才需要的（读 ``acoustid_key`` 与 HTTP 相关配置）。
        默认 ``None`` 时退化为一份默认 ``Settings``，这样既有的
        ``DedupScanWorker(tracks, options)`` 调用点（含测试）不用改。

        ``_last_phase`` 记上一次广播的阶段键，用于抑制重复的 ``phaseChanged``
        （进度回调每秒几十次，只在真正换阶段时发信号）。
        """
        super().__init__(parent)
        self.tracks = list(tracks)
        self.options = options
        self.settings = settings if settings is not None else Settings()
        self._http_client = None
        self._cancel_event = None
        self._last_phase = ""
        #: 本次实际要走的阶段序列。D0 未开启时「指纹库匹配」不出现，
        #: 否则会出现「阶段 1/5」之后直接跳到「阶段 3/5」的断号 ——
        #: 序号的分母和分子都必须来自这份过滤后的序列，不能来自静态常量。
        self._phases = [
            (key, i18n_key) for key, i18n_key in self.PHASE_KEYS
            if key != "acoustid" or bool(getattr(options, "include_acoustid", False))
        ]

    # ---- 阶段文案
    def _phase_text(self, phase: str) -> str:
        """把 ``core.dedup.PHASE_*`` 的机器键翻成当前语言的阶段文案。

        翻译点必须落在 UI 层：``core`` 不认识 i18n，而 UI 又不能硬编码中文。
        未知键（core 新增了阶段但这里没跟上）原样返回，界面显示英文键名
        比崩掉或显示空白好排查。
        """
        from . import i18n

        total = len(self._phases)
        for index, (key, i18n_key) in enumerate(self._phases, start=1):
            if key == phase:
                return i18n.tr_format(
                    "dedup_phase_prefix",
                    n=str(index),
                    total=str(total),
                    name=i18n.tr(i18n_key),
                )
        return phase

    def run(self) -> None:
        """跑四阶段去重扫描，``finishedAll`` 保证一定发。

        ``finally`` 里发信号是这段代码的核心约定：UI 的进度条复位、按钮解锁全压在
        这一个信号上。少发一次界面就永久停在进行中，比扫描失败严重得多。
        取消时已完成的分组照常发出（``result.cancelled=True`` 只用于标题标注），
        清空结果等于惩罚用户的等待。
        """
        import threading

        from ..core.dedup import DedupResult, find_dedup_groups

        cancel = threading.Event()
        self._cancel_event = cancel
        self._last_phase = "build"
        self.phaseChanged.emit(self._phase_text("build"))

        def is_cancelled() -> bool:
            """给 ``core.dedup`` 用的取消判定。

            合并两个来源：库层自己的 ``Event`` 与 Qt 的线程中断标志。任一为真即停 ——
            用户点窗口关闭（触发 ``requestInterruption``）和点「停止」都要能停下。
            """
            return cancel.is_set() or self.isInterruptionRequested()

        def on_progress(phase: str, done: int, total: int) -> None:
            # 阶段切换时才发 phaseChanged：进度回调每秒几十次，无谓的信号会拖慢 UI
            """进度回调：始终发 ``progressChanged``，只在换阶段时发 ``phaseChanged``。

            抑制阶段信号是必要的：进度回调每秒几十次，每次都发 ``phaseChanged`` 会让 UI
            线程忙于重排标签，反而拖慢扫描本身。
            """
            if self._last_phase != phase:
                self._last_phase = phase
                self.phaseChanged.emit(self._phase_text(phase))
            self.progressChanged.emit(int(done), int(total))

        result = DedupResult()
        try:
            d0_recording_ids = None
            if getattr(self.options, "include_acoustid", False):
                self.phaseChanged.emit(self._phase_text("acoustid"))
                d0_recording_ids = self._collect_recording_ids(is_cancelled, on_progress)
            result = find_dedup_groups(
                self.tracks,
                None,
                is_cancelled,
                on_progress,
                options=self.options,
                d0_recording_ids=d0_recording_ids,
            )
            for group in result.groups:
                self.groupFound.emit(group)
        except Exception as exc:  # noqa: BLE001 - 兜底：异常也要发 finishedAll
            log.exception("去重扫描失败")
            self.failed.emit(str(exc))
            result.cancelled = True
        finally:
            # 无论走哪条路径都发：UI 只靠它复位进度条与按钮
            self.finishedAll.emit(result)

    def _client(self):
        """按设置建（并缓存）一个 HttpClient。

        照 ``Processor`` 的建法：代理/超时/并发/磁盘缓存/离线开关全部取自
        ``Settings``。自己拿 urllib 发请求会绕开磁盘缓存与 429 退避，万级曲库
        下等于自杀。
        """
        if self._http_client is None:
            from ..net.http import DiskCache, HttpClient

            settings = self.settings
            self._http_client = HttpClient(
                proxy=getattr(settings, "http_proxy", ""),
                timeout=getattr(settings, "request_timeout", 8.0),
                concurrency=getattr(settings, "concurrency", 4),
                cache=DiskCache(ttl_days=getattr(settings, "cache_ttl_days", 30)),
                offline=bool(getattr(settings, "offline_mode", False)),
            )
        return self._http_client

    def _collect_recording_ids(self, is_cancelled, on_progress) -> dict[str, str]:
        """算指纹并查 AcoustID，返回 ``{key: recording_id}``（key 是小写路径）。

        为什么放在 UI worker 而不是 ``core.dedup``：core 的模块原则是「外部依赖
        只有 ffmpeg + numpy」。把 net 塞进去会破坏它可离线单测的能力，也会让
        AcoustID 服务抖动影响 D1/D2 的判定。core 只接收这里注入的结果。

        为什么单首算不出就跳过、不抛：算不出指纹是常态（文件损坏、fpcalc 不
        支持该容器、时长过短），让整批查重因此失败是过度反应 —— 用户要的是
        「找出重复」，少一条证据远好过一条结果都没有。

        ``AcoustIdError`` 的四种文案对应四种完全不同的处置：

        * **配置类**（没 key / key 无效）：立即整批中止，且只报一次。
          继续跑只会每首报同一个错，几十条同样的弹窗等于噪声。
        * **限流**：停止后续查询、保留已拿到的。继续轰 429 只会被更长时间封。
        * **网络 / 服务异常**：跳过这一首继续。多半是抖动，下一首可能就好了。
        """
        from ..net import acoustid

        result: dict[str, str] = {}
        total = len(self.tracks)
        if not total:
            return result
        api_key = str(getattr(self.settings, "acoustid_key", "") or "")
        client = self._client()
        for index, track in enumerate(self.tracks, start=1):
            if is_cancelled():
                log.info("D0 指纹阶段被取消，已拿到 %d 条", len(result))
                break
            fingerprint = acoustid.fingerprint_file(track.path)
            if fingerprint is not None:
                try:
                    matches = acoustid.lookup(client, fingerprint, api_key)
                except acoustid.AcoustIdError as exc:
                    message = str(exc)
                    if message in (acoustid.ACOUSTID_NO_KEY,
                                   acoustid.ACOUSTID_KEY_INVALID):
                        log.warning("AcoustID 配置有误，D0 中止：%s", message)
                        self.failed.emit(message)
                        return {}
                    if message == acoustid.ACOUSTID_RATE_LIMITED:
                        log.warning("AcoustID 限流，停止后续 D0 查询（已拿到 %d 条）",
                                    len(result))
                        break
                    log.info("AcoustID 查询跳过 %s：%s", track.path, message)
                    matches = []
                if matches:
                    # lookup 已按 score 降序返回，第一条就是最可信的那个
                    result[str(track.path).lower()] = matches[0].recording_id
            on_progress("acoustid", index, total)
        return result

    def cancel(self) -> None:
        """同时置两套标志：

        * ``_cancel_event`` —— 给 ``core.dedup`` 的 ``is_cancelled`` 回调看；
        * ``requestInterruption()`` —— Qt 线程自身的退出请求。

        两个都置是为了让「扫描中」与「扫描还没真正开始」两种情况都能被取消。
        """
        if self._cancel_event is not None:
            self._cancel_event.set()
        self.requestInterruption()
