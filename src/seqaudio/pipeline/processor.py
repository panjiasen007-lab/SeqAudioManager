"""批处理编排：单首流程 + 批量调度 + 失败隔离（需求 3.6.9 / 4.6）。

单首处理顺序
------------
1. 过滤器（时长/格式）→ 2. CUE 补充 → 3. 本地歌词优先 → 4. 联网匹配
→ 5. 冲突合并 → 6. 标签水印清理 → 7. 安全写入（备份+校验）
→ 8. 歌词落盘（内嵌/同名 lrc）→ 9. 重命名

任一环节抛异常只把当前曲目标记为失败，**绝不中断整批任务**。
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from ..core import clean as clean_mod
from ..core import cue as cue_mod
from ..core import lyrics as lyrics_mod
from ..core import rename as rename_mod
from ..core import watermark, writer
from ..core.config import Settings
from ..core.model import ConflictMode, LyricsMode, Tags, Track, TrackStatus
from ..core.probe import guess_album_from_folder, guess_from_filename
from ..core.report import RunSummary
from ..net import aggregator
from ..net.http import DiskCache, HttpClient
from .matcher import Matcher, MatchResult

log = logging.getLogger(__name__)

EventCallback = Callable[[str, object], None]


@dataclass
class BatchOptions:
    match_online: bool = True
    clean_watermark: bool = True
    write_tags: bool = True
    fetch_lyrics: bool = True
    do_rename: bool = False
    force_write: bool = False
    ensure_covers: bool = False
    write_only: bool = False     # 只写标签：跳过匹配/清洗，直接把 working 的变更落盘
    threshold: float = 0.62


@dataclass
class BatchStats:
    total: int = 0
    index: int = 0
    done: int = 0
    failed: int = 0
    review: int = 0
    skipped: int = 0
    started_at: float = field(default_factory=time.time)

    @property
    def elapsed(self) -> float:
        """从开始到现在的秒数（不是「总耗时」）。

        它同时被当成「已用时间」和「总耗时」用：批处理进行中界面拿它算进度条的ETA，结束时 ``run`` 在 ``RunSummary.of(elapsed=self.stats.elapsed)`` 里取最后一次值 —— 因为 ``run`` 返回前不会再跑长任务，那一刻的 elapsed 就等于总耗时。

        用 ``time.time()`` 而不是 ``time.monotonic()``：``started_at`` 直接进了``BatchStats`` 的数据类字段，可能在日志里被打印出来给人看，墙钟时间更有意义；单次批处理跨系统时钟跳变的概率可忽略。
        """
        return time.time() - self.started_at


def _effective_order(settings, order_field: str, disabled_field: str,
                     default: tuple[str, ...]) -> tuple[str, ...]:
    """把「用户顺序 + 禁用名单」合成实际用的接力顺序。

    组合成**一个**结果而不是让 aggregator 自己再看一遍禁用名单：禁用是设置层
    的概念（它同时服务于「设置页显示勾选状态」），让 net 层也认识它会把配置
    结构泄漏进传输层。这里合完，下游只看到一个纯顺序元组。

    顺序与禁用的语义区别在这里落地：顺序决定「先试谁」，禁用直接**移出**
    接力链。产品要求「禁用后手动『重新匹配』仍可选」，那是另一个入口的事，
    与本函数无关。
    """
    order = aggregator.parse_order(str(getattr(settings, order_field, "") or ""), default)
    raw_disabled = str(getattr(settings, disabled_field, "") or "")
    disabled = {piece.strip().lower() for piece in raw_disabled.split(",") if piece.strip()}
    if not disabled:
        return order
    kept = tuple(key for key in order if key not in disabled)
    if kept:
        return kept
    # 全被禁掉时退回默认顺序，并**留下一条 warning**：返回空元组会被 aggregator
    # 当成「没配置」而同样回退到默认（空元组是假值），效果一样却毫无痕迹；
    # 而「匹配永远返回空」会让用户以为软件坏了。两条路都不理想，所以选可解释的
    # 那条 —— 至少日志里能查到「你把所有源都关了」。
    log.warning("数据源全部被禁用，本次回退到默认顺序：%s", default)
    return tuple(default)


class Processor:
    """批量处理器。纯 Python，可被 GUI 线程或命令行复用。"""

    def __init__(
        self,
        settings: Settings,
        *,
        on_event: Optional[EventCallback] = None,
        client: Optional[HttpClient] = None,
    ):
        """建处理器（此时**不**创建 HTTP 客户端）。

        ``on_event`` / ``client`` 都是注入口：

        * ``on_event`` 缺省成空 lambda，调用处不必每次都判 ``None``；
        * ``client`` 传进来就复用（测试塞假客户端，整条链路不碰网络），不传则留到 ``client`` property 里按设置惰性创建 —— 见那里的说明。

        ``cancel_event`` 是 ``threading.Event``：处理跑在工作线程，取消只能靠「置标志 + 每首检查」，不能直接杀线程。
        ``stats`` 每次 ``run`` 会重新赋值，这里给个空的是为了让「构造完但还没开始跑」时读 ``stats`` 不炸。
        """
        self.settings = settings
        self.on_event = on_event or (lambda kind, payload: None)
        self.cancel_event = threading.Event()
        self._client = client
        self.stats = BatchStats()

    # ------------------------------------------------------------ 基础设施

    @property
    def client(self) -> HttpClient:
        """惰性创建并复用 HTTP 客户端。

        **为什么不在 ``__init__`` 里建**：``HttpClient`` 会读代理配置、准备连接池与 ``DiskCache``。用户在「只写标签」模式下（``write_only``）压根不需要联网，构造时建客户端就是白建一个连接池 + 打开磁盘缓存目录。
        惰性之后，整个只写流程一次网络对象都不会创建。

        只建一次并缓存到 ``_client``：同一批的几百首要共用连接池与缓存，每次新建会让 TCP 连接反复重建、磁盘缓存反复打开。
        """
        if self._client is None:
            self._client = HttpClient(
                proxy=self.settings.http_proxy,
                timeout=self.settings.request_timeout,
                concurrency=self.settings.concurrency,
                cache=DiskCache(ttl_days=self.settings.cache_ttl_days),
                offline=self.settings.offline_mode,
            )
        return self._client

    def matcher(self) -> Matcher:
        """按当前设置装配一个匹配器。

        ``threshold`` 显式钳到 ``0.3..0.95``：配置值会被手改、会被旧版本带来，而阈值直接决定「匹配/待复核」的分界 —— 0 会让全库都算匹配成功，1.0 会让全库都进待复核队列。

        六个 ``use_*`` 开关逐个传而不是把 ``settings`` 整个递进去：``Matcher`` 在 ``pipeline`` 层，不该认识 ``Settings`` 这个配置对象 —— 显式参数让它保持可独立测试（测试里直接构造一个只开 musicbrainz 的匹配器）。

        每次 ``run`` 现造一个新的而不是缓存：设置可能在批处理之间被改，匹配器要跟着变。它本身只是持有几个引用，构造成本可忽略。
        """
        s = self.settings
        return Matcher(
            self.client,
            threshold=max(0.3, min(0.95, float(s.match_threshold or 0.62))),
            use_musicbrainz=s.use_musicbrainz,
            use_coverart=s.use_coverart,
            use_lrclib=s.use_lrclib,
            use_itunes=s.use_itunes,
            use_netmusic=s.use_netmusic,
            use_qqmusic=s.use_qqmusic,
            metadata_order=_effective_order(
                s, "metadata_source_order", "metadata_sources_disabled",
                aggregator.DEFAULT_METADATA_ORDER),
            lyrics_order=_effective_order(
                s, "lyrics_source_order", "lyrics_sources_disabled",
                aggregator.DEFAULT_LYRICS_ORDER),
            cover_order=_effective_order(
                s, "cover_source_order", "cover_sources_disabled",
                aggregator.DEFAULT_COVER_ORDER),
        )

    def emit(self, kind: str, payload: object) -> None:
        """向 UI 发一个事件，**绝不因为回调抛异常而中断批处理**。

        ``on_event`` 是界面层的槽函数，它内部可能因为控件已销毁、表格模型已重置而抛异常。这类异常与「标签写没写成功」毫无关系，但如果让它冒泡，就会从 ``emit`` 一路炸穿 ``run``，整批处理在第一个 UI 错误处停死 —— 用户会看到「处理到第 3 首就不动了」。

        ``log.exception`` 保留完整栈：异常被吞了但必须留痕，否则下次排查「界面没更新」时完全无从下手。
        ``# pragma: no cover`` 标在 except 上：这条分支在测试里不该被走到，覆盖率统计把它排除。
        """
        try:
            self.on_event(kind, payload)
        except Exception:  # pragma: no cover - UI 回调异常不应影响处理
            log.exception("事件回调异常")

    def cancel(self) -> None:
        """请求取消（只置标志位，立即返回）。

        **不能在这里做任何阻塞动作**：本方法通常由 UI 线程的「取消」按钮直接调用，若它去等处理线程收尾，界面就会卡住直到当前这首处理完。

        真正生效是在 ``run`` 的循环里：每首开头查 ``cancel_event.is_set()``，置真则跳过该首。所以取消是**合作式**的 —— 正在写标签的那一首会写完，已经落盘的也不会回滚，这是刻意的（回滚中途写坏的标签比留着更危险）。
        """
        self.cancel_event.set()

    # ------------------------------------------------------------ 批量

    def run(self, tracks: list[Track], options: Optional[BatchOptions] = None) -> RunSummary:
        """跑完一整批（五个阶段，按顺序且各自检查取消）。

        ``cancel_event.clear()`` 在开头：同一个 ``Processor`` 可能被重复使用（用户取消后又点开始），不清就会一进去立刻全部取消。

        阶段划分与顺序是这份实现的核心：

        1. **只写模式**（``write_only``）直接短路：用户已手动确认/编辑过，跳掉匹配与清洗，只落盘；
        2. **匹配（纯内存）**：必须先全部匹配完再写。同一张专辑的曲目要能互相投票统一专辑名与年份，否则 MusicBrainz 会把它们匹配到演唱会版、精选集、重发版等不同发行版，一批文件写出十种专辑名；
        3. **专辑一致性收敛** + **艺术家书写体统一**：都是「组内多数投票」；
        4. **落盘**：过滤掉 ``UNSUPPORTED`` / ``SKIPPED`` / ``FAILED`` 后再写；
        5. **重命名** → **文件夹封面**：顺序不能换，重命名模板可能创建子文件夹，封面必须落在最终目录里。

        几个刻意的细节：

        * ``cue_track is not None`` 的条目跳过匹配与写入 —— 整轨展开出的分轨共用同一个物理文件，逐条写入会对同一文件重复处理 N 次；
        * 每首 ``time.sleep(0)``：主动让出 GIL，让 UI 线程能及时刷新进度条；
        * 单个曲目的异常被逐个捕获并记 ``FAILED``，不让一只坏文件打断整批。

        ``emit("finish", summary)`` 无条件发（包括被取消的情况）—— 界面靠它恢复按钮状态，少发一次按钮就永远停在「处理中」。
        """
        opts = options or BatchOptions(
            match_online=self.settings.online_enabled and not self.settings.offline_mode,
            clean_watermark=self.settings.watermark_enabled,
            do_rename=self.settings.rename_enabled,
        )
        self.cancel_event.clear()
        self.stats = BatchStats(total=len(tracks))
        self.emit("start", len(tracks))

        # ---- 只写模式：用户已手动确认/编辑好，直接落盘，不做任何清洗 ----
        if opts.write_only:
            return self._run_write_only(tracks)

        matcher = self.matcher() if opts.match_online else None

        # ---- 阶段一：匹配与整理（只改内存，不落盘）----
        # 必须先全部匹配完再写：同一张专辑的曲目要能互相"投票"统一专辑名与年份，
        # 否则 MusicBrainz 会把它们匹配到演唱会版、精选集、重发版等不同发行版，
        # 一批文件写出十种专辑名。
        for index, track in enumerate(tracks, start=1):
            if self.cancel_event.is_set():
                self._mark_cancelled(track)
                continue
            # 整轨 CUE 展开出的分轨条目：标签已来自 CUE、且无法单独写整轨文件，
            # 跳过匹配与写入，避免对同一文件重复处理 N 次。
            if track.cue_track is not None:
                track.status = TrackStatus.SKIPPED
                track.note("整轨分轨条目，已按 CUE 显示，无需批处理")
                self.emit("track", track)
                self.emit("progress", (index, len(tracks)))
                continue
            self.stats.index = index
            try:
                self.prepare_one(track, opts, matcher)
            except Exception as exc:  # noqa: BLE001
                log.exception("处理失败：%s", track.path)
                track.status = TrackStatus.FAILED
                track.note(f"未预期的错误：{exc}")
            self.emit("track", track)
            self.emit("progress", (index, len(tracks)))
            time.sleep(0)

        # ---- 阶段二：专辑一致性收敛 ----
        if not self.cancel_event.is_set():
            self._unify_album_fields(tracks)

        # ---- 阶段二 b：艺术家名字书写体统一（简繁不混搭）----
        if not self.cancel_event.is_set():
            self._unify_artist_names(tracks)

        # ---- 阶段三：落盘 ----
        if opts.write_tags and not self.cancel_event.is_set():
            self.emit("phase", "写入标签")
            writable = [t for t in tracks if t.status not in
                        (TrackStatus.UNSUPPORTED, TrackStatus.SKIPPED, TrackStatus.FAILED)]
            for index, track in enumerate(writable, start=1):
                if self.cancel_event.is_set():
                    break
                try:
                    self.finalize_one(track, opts)
                except Exception as exc:  # noqa: BLE001
                    log.exception("写入失败：%s", track.path)
                    track.status = TrackStatus.FAILED
                    track.note(f"写入阶段异常：{exc}")
                self.emit("track", track)
                self.emit("write_progress", (index, len(writable)))
                time.sleep(0)

        # ---- 阶段四：批量重命名 ----
        if opts.do_rename and not self.cancel_event.is_set():
            self._batch_rename(tracks)

        # ---- 阶段五：文件夹封面 ----
        # 强制每个文件夹至少一张 cover：专辑封面 > 歌手照片。
        # 放在重命名之后，因为重命名模板可能创建子文件夹，最终落点才准确。
        if opts.ensure_covers and not self.cancel_event.is_set():
            self.emit("phase", "生成文件夹封面")
            self._ensure_folder_covers(tracks)

        summary = RunSummary.of(tracks, elapsed=self.stats.elapsed)
        self.emit("finish", summary)
        log.info("批处理结束：%s", summary.text())
        return summary

    def _mark_cancelled(self, track: Track) -> None:
        """把一首标记成「因取消而跳过」。

        ``if track.status not in (DONE, FAILED)`` 才改状态：已经写完的曲目不能因为后面按了取消就被改成 SKIPPED —— 那会让用户以为它没写成功，重新处理一遍。
        """
        track.note("用户取消")
        if track.status not in (TrackStatus.DONE, TrackStatus.FAILED):
            track.status = TrackStatus.SKIPPED
        self.emit("track", track)

    # ------------------------------------------------------------ 只写模式

    def _run_write_only(self, tracks: list[Track]) -> RunSummary:
        """把用户已确认/编辑好的标签变更直接落盘，跳过匹配与清洗。

        「全部确认保存」专用：用户可能在列表里手动编辑过、确认过候选，
        这些改动只在内存（working），这里统一重建差异并写入磁盘。
        """
        writable = [
            t for t in tracks
            if t.status not in (TrackStatus.UNSUPPORTED, TrackStatus.SKIPPED, TrackStatus.FAILED)
            and t.exists
            and t.cue_track is None   # 分轨条目无法单独写整轨文件，跳过
        ]
        for track in writable:
            self._rebuild_changed_fields(track)

        self.emit("phase", "写入标签")
        for index, track in enumerate(writable, start=1):
            if self.cancel_event.is_set():
                break
            try:
                self._write(track, BatchOptions(write_tags=True))
            except Exception as exc:  # noqa: BLE001
                log.exception("写入失败：%s", track.path)
                track.status = TrackStatus.FAILED
                track.note(f"写入异常：{exc}")
            self.emit("track", track)
            self.emit("write_progress", (index, len(writable)))
            time.sleep(0)

        summary = RunSummary.of(tracks, elapsed=self.stats.elapsed)
        self.emit("finish", summary)
        log.info("只写完成：%s", summary.text())
        return summary

    @staticmethod
    def _rebuild_changed_fields(track: Track) -> None:
        """按 working 相对 original 的全字段差异重建 changed_fields。

        不依赖之前累积的 changed_fields —— 用户可能绕过正常流程直接改过
        working，统一在这里兜底，保证「全部确认保存」不漏写、不多写。
        """
        fields = list(Tags.TEXT_FIELDS) + ["comment", "lyrics"]
        changed = [f for f in fields if track.working.get(f) != track.original.get(f)]
        if track.working.cover != track.original.cover and "cover" not in changed:
            changed.append("cover")
        track.changed_fields = changed

    # ------------------------------------------------------------ 单首：准备

    def prepare_one(
        self,
        track: Track,
        opts: BatchOptions,
        matcher: Optional[Matcher] = None,
    ) -> None:
        """匹配 + 清洗 + 歌词决策，全部只改内存。"""
        started = time.perf_counter()
        s = self.settings

        if not track.exists:
            track.status = TrackStatus.FAILED
            track.note("文件不存在")
            return
        if track.status is TrackStatus.UNSUPPORTED:
            return

        # ---- 1. 过滤器 ----
        if s.min_duration_sec > 0 and track.info.duration:
            if track.info.duration < s.min_duration_sec:
                track.status = TrackStatus.SKIPPED
                track.note(f"时长 {track.info.duration:.0f}s 低于阈值 {s.min_duration_sec:.0f}s")
                return

        track.status = TrackStatus.READING
        track.reset_working()
        track.changed_fields.clear()
        track.notes.clear()

        # ---- 2. 文件名兜底 ----
        # 必须在联网检索之前：DSD/整轨资源常常一个标签都没有，
        # 若不先把「周杰伦 - 02.七里香」拆成歌手+歌名，检索词就变成整个文件名，
        # 相似度会被无谓拉低，甚至什么都搜不到。
        guessed = guess_from_filename(track.path)
        guessed_changed = track.working.merge(guessed, ConflictMode.FILL_EMPTY_ONLY)
        if guessed_changed:
            track.note(f"文件名补全：{', '.join(guessed_changed)}")

        # ---- 3. CUE 整轨信息补充 ----
        if track.cue and s.fill_album_from_cue:
            cue_tags = cue_mod.to_tags_for_album(track.cue)
            changed = track.working.merge(cue_tags, ConflictMode.FILL_EMPTY_ONLY)
            if changed:
                track.note(f"CUE 补充字段：{', '.join(changed)}")

        # ---- 4. 本地歌词优先 ----
        local_lyrics = ""
        if s.use_local_lyrics:
            local_lyrics = (
                track.original.lyrics.strip()
                or (lyrics_mod.read_sidecar(track.path) or "").strip()
            )
            if local_lyrics:
                track.lyrics_src = "本地"

        # ---- 5. 联网匹配 ----
        result: Optional[MatchResult] = None
        album_hint = self._album_hint(track)
        if matcher is not None:
            track.status = TrackStatus.READING
            # 本地已有歌词（内嵌或同名 .lrc）时跳过联网抓取，节省 LRCLIB 限流配额
            need_lyrics = opts.fetch_lyrics and not bool(local_lyrics)
            result = matcher.match(track, need_lyrics=need_lyrics, album_hint=album_hint)
            track.confidence = result.confidence
            if result.accepted and result.candidate:
                cand = result.candidate
                track.source = cand.source
                incoming = cand.to_tags()
                changed = track.working.merge(incoming, s.conflict())
                track.changed_fields.extend(c for c in changed if c not in track.changed_fields)
                track.status = TrackStatus.MATCHED
                track.note(f"匹配：{cand.label}（{cand.confidence:.0%}，{cand.source}）")
                if cand.cover:
                    track.note("已获取封面")
            else:
                track.status = TrackStatus.NEEDS_REVIEW
                if result.candidate:
                    track.note(
                        f"待确认：最高分 {result.confidence:.0%} - {result.candidate.label}"
                    )
                elif result.reason:
                    track.note(result.reason)
                # 待确认时仍用文件名 + 目录名兜底补全空字段
                fallback = self._fallback_tags(track)
                if album_hint and not fallback.album:
                    fallback.album = album_hint
                changed = track.working.merge(fallback, ConflictMode.FILL_EMPTY_ONLY)
                track.changed_fields.extend(c for c in changed if c not in track.changed_fields)
        else:
            fallback = self._fallback_tags(track)
            if album_hint and not fallback.album:
                fallback.album = album_hint
            changed = track.working.merge(fallback, ConflictMode.FILL_EMPTY_ONLY)
            track.changed_fields.extend(c for c in changed if c not in track.changed_fields)

        # ---- 6. 歌词决策 ----
        if opts.fetch_lyrics:
            self._decide_lyrics(track, result, local_lyrics)

        # ---- 7a. 去序号：标题开头的「01. / [01] / 01-」是抓轨软件留下的，
        # 不属于歌名，清掉才能让检索词干净、重命名不带着「02.」这种尾巴
        if s.strip_track_numbers and track.working.title:
            new_title, changed = clean_mod.clean_title(
                track.working.title, strip_number=True
            )
            if changed and new_title != track.working.title:
                track.working.title = new_title
                track.note(f"去序号：{'、'.join(changed)}")
                if "title" not in track.changed_fields:
                    track.changed_fields.append("title")

        # ---- 7b. 标签水印清理 ----
        if opts.clean_watermark:
            report = watermark.clean_tags(
                track.working,
                strong_patterns=s.strong_patterns,
                segment_patterns=s.segment_patterns,
                custom_words=s.custom_words,
                clean_title=s.clean_title_watermark,
                clean_albumartist=s.clean_albumartist_watermark,
            )
            for detail in report.details:
                track.note(f"水印清理 {detail}")
            track.changed_fields.extend(
                f for f in report.changed_fields if f not in track.changed_fields
            )

        # ---- 7c. 清空注释 ----
        # 注释字段通常是抓轨/下载工具塞进去的广告、推广或个人备注，
        # 默认整段清空，让标签干净。放在水印清理之后：水印只删命中的片段，
        # 这里是「无条件整段清空」，两个语义独立、可分别开关。
        if s.clear_comment and track.working.comment:
            track.working.comment = ""
            track.note("已清空注释")
            if "comment" not in track.changed_fields:
                track.changed_fields.append("comment")

        track.elapsed_ms = int((time.perf_counter() - started) * 1000)

    # ------------------------------------------------------------ 单首：落盘

    def finalize_one(self, track: Track, opts: BatchOptions) -> None:
        """写标签 + 歌词 sidecar（在专辑一致性收敛之后执行）。"""
        if not track.exists or track.status is TrackStatus.UNSUPPORTED:
            return
        self._write_lyrics_sidecar(track)
        if opts.write_tags:
            self._write(track, opts)

    @staticmethod
    def _album_hint(track: Track) -> str:
        """从所在文件夹名猜专辑名，**任何异常都返回空串**。

        这是给匹配器的提示词，属于「有更好、没有也能跑」的附加信息。
        ``guess_album_from_folder`` 会做目录名规范化（去「[FLAC]」「(2003)」等后缀），但目录名千奇百怪，规范化逻辑遇到预料之外的格式可能抛异常。
        为了一个提示词让整首曲目处理失败是不划算的，所以这里整体兜住。

        ``staticmethod``：不读 ``self`` 的任何状态，纯函数。
        """
        try:
            return guess_album_from_folder(track.path.parent)
        except Exception:  # noqa: BLE001
            return ""

    def _unify_album_fields(self, tracks: list[Track]) -> None:
        """同一目录下的曲目统一专辑名与年份。

        MusicBrainz 对同一张专辑的不同曲目，可能分别匹配到录音室原版、
        演唱会版、精选集、后续重发版。逐首写入的结果就是「一张专辑十个年份」。
        这里按目录分组做多数投票，把整批收敛到票数最高的组合。
        """
        from collections import Counter, defaultdict

        groups: dict[str, list[Track]] = defaultdict(list)
        for track in tracks:
            if track.status in (TrackStatus.UNSUPPORTED, TrackStatus.SKIPPED, TrackStatus.FAILED):
                continue
            groups[str(track.path.parent).lower()].append(track)

        for group in groups.values():
            if len(group) < 2:
                continue
            votes: Counter = Counter()
            for track in group:
                album = (track.working.album or "").strip()
                if album:
                    votes[(album, (track.working.date or "").strip()[:4])] += 1
            if not votes:
                continue
            (best_album, best_year), hits = votes.most_common(1)[0]
            # 只有形成多数共识才收敛，避免把双 EP 合集硬拧成一个名字
            if hits * 2 < len(group):
                continue

            touched = 0
            for track in group:
                changed = False
                if (track.working.album or "").strip() != best_album:
                    track.working.album = best_album
                    changed = True
                current_year = (track.working.date or "").strip()[:4]
                if best_year and current_year != best_year:
                    track.working.date = best_year
                    changed = True
                if changed:
                    touched += 1
                    if "album" not in track.changed_fields:
                        track.changed_fields.append("album")
                    track.note(f"专辑一致性：统一为《{best_album}》{best_year}")
            if touched:
                log.info("专辑收敛 %s：%d 首统一为《%s》%s", group[0].path.parent.name,
                         touched, best_album, best_year)

    def _unify_artist_names(self, tracks: list[Track]) -> None:
        """同一目录下艺术家名字书写体统一（简繁不混搭）。

        MusicBrainz 返回繁体（陳奕迅 / 周杰倫），iTunes 与本地标签多为简体，
        逐首写回就是「一张专辑两种写法」。这里按目录分组、按「繁转简后的
        语义簇」聚合，把繁体写法统一到组内出现最多的简体写法。

        只做**繁→简**（确定映射、零歧义）；纯繁体曲库（组内没有简体写法）保持原样。
        英文名与中文名语义不同簇，互不转换。
        """
        if not self.settings.unify_artist_script:
            return

        from collections import Counter, defaultdict

        from ..core.script import has_traditional, to_simplified

        groups: dict[str, list[Track]] = defaultdict(list)
        for track in tracks:
            if track.status in (TrackStatus.UNSUPPORTED, TrackStatus.SKIPPED, TrackStatus.FAILED):
                continue
            groups[str(track.path.parent).lower()].append(track)

        for group in groups.values():
            # 收集 (字段, track, 值)
            entries: list[tuple[str, Track, str]] = []
            for track in group:
                for field_name in ("artist", "albumartist"):
                    value = track.working.get(field_name).strip()
                    if value:
                        entries.append((field_name, track, value))

            # 按「繁转简」语义簇聚合
            clusters: dict[str, list[tuple[str, Track, str]]] = defaultdict(list)
            for entry in entries:
                clusters[to_simplified(entry[2])].append(entry)

            for cluster in clusters.values():
                # 目标 = 簇内出现次数最多的简体写法
                counter = Counter(e[2] for e in cluster if not has_traditional(e[2]))
                if not counter:
                    # 簇内全是繁体（纯繁体曲库），保持原样，避免反向转换出错
                    continue
                target, _hits = counter.most_common(1)[0]
                for field_name, track, value in cluster:
                    if value != target:
                        track.working.set(field_name, target)
                        if field_name not in track.changed_fields:
                            track.changed_fields.append(field_name)
                        track.note(f"书写体统一：{value} → {target}")

    # ------------------------------------------------------------ 子步骤

    def _fallback_tags(self, track: Track):
        """拿不到网络匹配结果时的兜底标签：先按文件名猜，再用 CUE 覆盖。

        ``guess_from_filename`` 处理 ``01 - 艺术家 - 标题.flac`` 这类命名约定 —— 用户的曲库往往有相当一部分文件名里就带着完整信息。

        **单轨 CUE 优先于文件名猜测**：``len(track.cue.tracks) == 1`` 时用 CUE 里的标题与演奏者覆盖。CUE 是随碟发布的正规元数据，而文件名是用户随手重命名的产物，可信度明显更高。
        多轨 CUE 不走这条分支：那是整轨文件，标签由 CUE 逐轨提供，不需要在单曲兜底里处理。

        逐字段覆盖而不是整体替换：CUE 可能只写了标题没写演奏者，此时应保留文件名猜出的艺术家。
        """
        guessed = guess_from_filename(track.path)
        if track.cue and len(track.cue.tracks) == 1:
            only = track.cue.tracks[0]
            if only.title:
                guessed.title = only.title
            if only.performer:
                guessed.artist = only.performer
        return guessed

    def _decide_lyrics(
        self,
        track: Track,
        result: Optional[MatchResult],
        local_lyrics: str,
    ) -> None:
        """决定歌词取哪一份、按哪种模式落地（**不写盘**）。

        四种来源的优先级：**本地歌词文件**（``use_local_lyrics`` 开启且存在）→ 网络匹配结果 → 原标签内嵌歌词。
        本地文件排第一是因为它通常是最新、用户自己校对过的；而网络结果里若有 ``prefer_synced`` 且拿到逐行时间轴，用 ``synced`` 而不是纯文本 —— 逐行版对播放器的价值高得多。

        ``clean_lyrics`` 只在返回非空时才采纳：清理函数可能把整段「只有制作人员名单」的歌词全部过滤掉，那时保留原文比留下空串好。

        两种落地模式**分开处理**且可以同时开：

        * ``EMBED``：写进 ``working.lyrics``，走正常的标签写入链路；
        * ``SIDECAR``：**只记在 ``track.lyrics_sidecar``，不落盘**。
          真正写文件放到 ``finish_one`` —— 因为重命名阶段会改路径，现在写出的 ``.lrc`` 会「掉队」在原目录里。

        ``changed_fields`` 只对 EMBED 追加 ``lyrics``：旁挂文件不影响音频标签，不该让 ``_write`` 误判「有变更」。
        """
        s = self.settings
        mode = s.lyrics_mode_enum()
        text = ""
        source = ""

        if local_lyrics and s.use_local_lyrics:
            text, source = local_lyrics, "本地"
        elif result and result.lyrics and result.lyrics.text:
            text, source = result.lyrics.text, result.lyrics.source
            if s.prefer_synced and result.lyrics.synced:
                text = result.lyrics.synced
        elif track.original.lyrics:
            text, source = track.original.lyrics, "原标签"

        if not text:
            return

        if s.clean_lyrics:
            cleaned = lyrics_mod.clean_lyrics(text)
            if cleaned:
                text = cleaned

        track.lyrics_src = source
        if mode in (LyricsMode.EMBED, LyricsMode.BOTH):
            track.working.lyrics = text
            if "lyrics" not in track.changed_fields:
                track.changed_fields.append("lyrics")
        if mode in (LyricsMode.SIDECAR, LyricsMode.BOTH):
            # 只记录待写内容，真正落盘放到 finalize —— 重命名之后路径才算最终确定
            track.lyrics_sidecar = text

    def _write_lyrics_sidecar(self, track: Track) -> None:
        """把待写的旁挂歌词落盘（在路径最终确定之后调）。

        两道前置检查对应两件事：``lyrics_sidecar`` 为空说明这首没拿到歌词；模式不含 ``SIDECAR`` 说明用户只想要内嵌 —— 后者是必要的重复判断，因为模式可能在匹配阶段之后、写入阶段之前被改（``BOTH`` 改成 ``EMBED``）。

        ``OSError`` 被转成 note 而不是抛：歌词写不进去（目录只读、同名文件被占用）不该让整首标签写入失败 —— 音频标签才是主体，歌词是附加物。

        note 里带 ``track.lyrics_src``：用户需要知道这份歌词是本地找的还是网上抓的，「来源不明」的歌词在质量上要打折扣。
        """
        if not track.lyrics_sidecar:
            return
        mode = self.settings.lyrics_mode_enum()
        if mode not in (LyricsMode.SIDECAR, LyricsMode.BOTH):
            return
        try:
            path = lyrics_mod.write_sidecar(track.path, track.lyrics_sidecar)
            track.note(f"歌词已生成：{path.name}（{track.lyrics_src or '网络'}）")
        except OSError as exc:
            track.note(f"歌词文件写入失败：{exc}")

    def _write(self, track: Track, opts: BatchOptions) -> None:
        """把一首的标签变更真正落盘。

        **先重算差异**（``working`` 比 ``original``）而不是直接信任 ``changed_fields``：那个列表是各阶段「追加进去」的，只增不减；用户可能先改了专辑名又改回去，或者在待复核界面撤销了改动。以属性值比值为准，才不会有「没变却报写入成功」。

        封面单独判（``cover_changed``）：封面上是 ``bytes``，不在 ``changed_fields`` 的字段名体系里。

        无变更时按状态分流，这个分流很关键：

        * ``MATCHED`` → ``DONE`` + 「标签无变化」—— 匹配成功且内容本就对，是正常完成；
        * ``NEEDS_REVIEW`` → **保持原状**，不改成 SKIPPED。待复核是用户待办，改成跳过就把它从待办队列里抹掉了；
        * 其余 → ``SKIPPED``。

        成功时 ``track.original = track.working.copy()``：不更新基线的话，用户在同一个会话里再点一次保存会认为「什么都没变」而跳过写入。
        ``copy()`` 不能省 —— 直接赋值会让 ``original`` 与 ``working`` 变成同一对象，后续任何编辑都同时改了两边，差异永远算不出来。
        """
        s = self.settings
        changed = [
            f for f in track.changed_fields
            if track.working.get(f) != track.original.get(f)
        ]
        cover_changed = track.working.cover is not None and track.working.cover != track.original.cover

        if not changed and not cover_changed and not opts.force_write:
            if track.status is TrackStatus.MATCHED:
                track.status = TrackStatus.DONE
                track.note("标签无变化，跳过写入")
            elif track.status is not TrackStatus.NEEDS_REVIEW:
                track.status = TrackStatus.SKIPPED
                track.note("无可用变更")
            return

        track.status = TrackStatus.WRITING
        outcome = writer.safe_write(
            track,
            backup=s.backup_enabled,
            backup_root=s.backup_dir() if s.backup_enabled else None,
            mirror_backup=s.backup_mirror,
            id3_version=s.id3_version,
            compat_mode=s.compat_mode,
            clear_cover=s.clear_cover_when_no_match,
        )
        track.backup_path = outcome.backup_path
        if outcome.ok:
            track.original = track.working.copy()
            track.status = TrackStatus.DONE
            track.note(f"写入成功（{len(outcome.written)} 个字段，{outcome.elapsed_ms}ms）")
        else:
            track.status = TrackStatus.FAILED
            track.note(outcome.message)

    def _ensure_folder_covers(self, tracks: list[Track]) -> None:
        """阶段五：每个文件夹确保一张 cover（专辑封面 → 歌手照片）。"""
        from .covers import ensure_folder_covers

        s = self.settings

        def on_progress(index: int, total: int, folder: Path) -> None:
            """封面生成进度回调（嵌套函数，只在 ``_ensure_folder_covers`` 内可见）。

            只转成 ``cover_progress`` 事件，不做节流 —— ``ensure_folder_covers`` 本身按「文件夹」而非「曲目」回调，一次批处理里文件夹数量远小于曲目数，频率天然够低。

            ``folder`` 参数收下但不用：界面上只需要「第几个 / 共几个」，具体目录名对用户没有意义（他们看的是整批进度）。
            """
            self.emit("cover_progress", (index, total))

        summary = ensure_folder_covers(
            tracks,
            self.client,
            use_itunes=s.use_itunes,
            use_netmusic=s.use_netmusic,
            use_qqmusic=s.use_qqmusic,
            use_deezer=True,
            on_progress=on_progress,
            cancel=self.cancel_event,
        )
        self.emit("log", ("INFO", summary.text()))
        self.emit("cover_summary", summary)

    def _batch_rename(self, tracks: list[Track]) -> None:
        """按模板批量重命名（成功的那批里才做）。

        候选只取 ``DONE`` / ``MATCHED`` / ``NEEDS_REVIEW``：``FAILED`` 的文件连标签都没写成，改名只会让用户更难找回它；``UNSUPPORTED`` / ``SKIPPED`` 同理。

        ``build_plan`` 与 ``execute_plan`` 分开：先算出完整计划（含冲突检测），再统一执行 —— 边算边改会让后面文件的「目标名是否已被占用」判断基于已经变化过的目录状态，出现连环覆盖。

        **同名 ``.lrc`` 必须跟着改名**，否则歌词就「掉队」了：音频改名成功但歌词还叫旧名字，播放器再也找不到它。改名失败只记 note 不中断 —— 音频已经改好了，为一首歌放弃整批不合适。

        两轮遍历：第一轮只处理歌词跟随与 note，第二轮才统一 ``emit("track")``。这样界面上的「已重命名」提示集中在最后一起刷，不在中途一条条跳。
        """
        s = self.settings
        candidates = [
            t for t in tracks
            if t.status in (TrackStatus.DONE, TrackStatus.MATCHED, TrackStatus.NEEDS_REVIEW)
        ]
        if not candidates:
            return
        plan = rename_mod.build_plan(candidates, s.rename_template)
        success, failed = rename_mod.execute_plan(plan)
        for item in plan.items:
            if item.changed and item.ok:
                # 同名 .lrc 必须跟着音频一起改名，否则歌词就“掉队”了
                old_lrc = lyrics_mod.sidecar_path(item.old_path)
                if old_lrc.exists():
                    try:
                        old_lrc.rename(lyrics_mod.sidecar_path(item.new_path))
                    except OSError as exc:
                        item.track.note(f"歌词文件改名失败：{exc}")
                item.track.note(f"已重命名 -> {item.new_path.name}")
            elif not item.ok:
                item.track.note(f"未重命名：{item.reason}")
        self.emit("log", ("INFO", f"重命名完成：成功 {success}，失败 {failed}"))
        for item in plan.items:
            self.emit("track", item.track)
