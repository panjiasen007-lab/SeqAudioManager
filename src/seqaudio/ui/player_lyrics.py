"""歌词页签：LRC 解析、逐行高亮、偏移微调、联网兜底。

已知限制（范围文档明确不做）
----------------------------
逐字增强型 LRC（``[00:12.00]<00:12.00>字<00:12.35>幕``）**降级为逐行**：把
``<>`` 里的逐字时间戳剥掉，只保留行首时间。这样整首歌词还能跟着唱，不会
因为「不支持逐字」而整篇不显示（TC-GUI-14 的验收点）。

为什么自己解析 LRC 而不复用 ``core.lyrics``
-------------------------------------------
``core.lyrics`` 面向「清洗与写回」（去广告、统一换行、生成 LRC 头），它的
``TIMESTAMP`` 只做匹配不做求值；播放器需要的是「毫秒时间轴 + 逐行文本」，
还要处理一行多个时间戳（副歌复用）。两者目标不同，硬改 core 会波及写盘
链路，所以这里只复用它的 ``META``/清洗能力，解析独立实现。
"""

from __future__ import annotations

import bisect
import logging
import re
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QAbstractItemView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QVBoxLayout,
    QWidget,
)

from ..core import lyrics as lyrics_mod
from . import i18n, theme
from .widgets import SectionHeader

log = logging.getLogger(__name__)

#: 行首时间戳：``[mm:ss]``、``[mm:ss.xx]``、``[mm:ss:xx]``，允许一行多个
LINE_TIME = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
#: 逐字时间戳（``<00:12.35>``），解析时剥掉
WORD_TIME = re.compile(r"<\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?>")
#: 元信息行 ``[ti:..] [ar:..] [offset:..]``
META_LINE = re.compile(r"^\[(ti|ar|al|by|offset|re|ve|length|kana):(.*)\]$", re.IGNORECASE)

#: 读取 .lrc 时依次尝试的编码（GBK 用户最多，BIG5 兜底港台老歌）
ENCODINGS: tuple[str, ...] = ("utf-8-sig", "utf-8", "gb18030", "big5", "utf-16")

#: 偏移微调的步长（毫秒）
OFFSET_STEPS: tuple[int, ...] = (100, 500)


def parse_lrc(text: str) -> tuple[list[tuple[int, str]], dict[str, str]]:
    """解析 LRC 文本。

    Args:
        text: 歌词原文（可含元信息行、逐字时间戳、一行多时间戳）。

    Returns:
        ``(lines, meta)``：``lines`` 是 ``(毫秒, 文本)`` 且按时间升序；
        ``meta`` 是元信息字典（键小写）。空输入返回 ``([], {})``。
    """
    if not text:
        return [], {}
    meta: dict[str, str] = {}
    collected: list[tuple[int, str]] = []
    for raw in str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw.strip()
        if not line:
            continue
        meta_match = META_LINE.match(line)
        if meta_match and not LINE_TIME.search(line):
            meta[meta_match.group(1).lower()] = meta_match.group(2).strip()
            continue
        stamps = list(LINE_TIME.finditer(line))
        if not stamps:
            # 无时间轴的纯文本行：不参与高亮，直接跳过（由调用方决定是否按纯文本显示）
            continue
        payload = WORD_TIME.sub("", line[stamps[-1].end():]).strip()
        for stamp in stamps:
            collected.append((_stamp_to_ms(stamp), payload))
    collected.sort(key=lambda pair: pair[0])
    return collected, meta


def _stamp_to_ms(match: "re.Match[str]") -> int:
    """把 ``[mm:ss.xx]`` 的匹配结果折成毫秒。"""
    minutes = int(match.group(1) or 0)
    seconds = int(match.group(2) or 0)
    fraction = match.group(3) or ""
    if fraction:
        # 「.xx」两位是百分秒，「.xxx」三位是毫秒
        if len(fraction) == 1:
            millis = int(fraction) * 100
        elif len(fraction) == 2:
            millis = int(fraction) * 10
        else:
            millis = int(fraction)
    else:
        millis = 0
    return max(0, minutes * 60_000 + seconds * 1000 + millis)


def read_lyrics_file(path: Path) -> str:
    """按 UTF-8 → GB18030 → BIG5 顺序读歌词文件，全失败时 ``errors='replace'`` 兜底。"""
    target = Path(path)
    for encoding in ENCODINGS:
        try:
            return target.read_text(encoding=encoding)
        except (UnicodeDecodeError, LookupError):
            continue
        except OSError as exc:
            log.debug("读取歌词失败：%s（%s）", target, exc)
            return ""
    try:
        return target.read_text(encoding="utf-8", errors="replace")
    except OSError:  # pragma: no cover - 文件在读取瞬间被删
        return ""


class _LyricsFetchWorker(QThread):
    """联网匹配歌词的后台线程（不阻塞界面）。"""

    fetched = Signal(str, str)   # (歌词文本, 来源)
    failed = Signal(str)

    def __init__(self, settings, title: str, artist: str, album: str, duration: float,
                 channels: tuple[str, ...] = ("netmusic", "qqmusic", "lrclib"), parent=None):
        """记住联网匹配所需的元数据快照。

        参数在构造时**全部拍平**成值传进来，不持有 track 对象引用：工作线程运行
        期间用户可能换歌、甚至从列表移除这首歌，直接持有对象会在读属性时拿到
        已经被改过的内容，抓到的是「上一首的歌名 + 这一首的时长」这种混合结果。

        ``channels`` 元组决定走哪几家曲库，默认三家的顺序是有优先级的：
        网易云中文曲库最全，QQ 音乐补充，LRCLIB 是纯时间轴库作兜底。
        """
        super().__init__(parent)
        self.settings = settings
        self.title = title
        self.artist = artist
        self.album = album
        self.duration = duration
        self.channels = channels

    def run(self) -> None:
        """线程主体：按渠道抓歌词，结果通过信号回主线程。

        ``HttpClient`` 每次现建而不复用模块级实例：它的 ``concurrency``、
        ``offline`` 都取自当前 settings，用户可能在播放期间改了代理或切了离线，
        复用会一直沿用旧配置。

        三家源的开关是「settings 开关 AND 渠道选中」双重条件：右键点了「仅网易云」
        但设置里把网易云关掉了，应当什么都不抓（尊重设置），而不是把它偷偷打开。

        最外层 ``except Exception`` 统一转成 ``failed`` 信号：网络层的异常类型
        五花八门（超时、JSON 解析、编码），漏一个就会让 worker 静默死掉，
        界面上永远停在「正在联网匹配歌词…」。
        """
        try:
            from ..net.aggregator import fetch_lyrics
            from ..net.http import DiskCache, HttpClient

            settings = self.settings
            client = HttpClient(
                proxy=settings.http_proxy,
                timeout=settings.request_timeout,
                concurrency=settings.concurrency,
                cache=DiskCache(ttl_days=settings.cache_ttl_days),
                offline=settings.offline_mode,
            )
            result = fetch_lyrics(
                client,
                self.title,
                self.artist,
                self.album,
                self.duration,
                use_lrclib=bool(settings.use_lrclib) and "lrclib" in self.channels,
                use_netmusic=bool(settings.use_netmusic) and "netmusic" in self.channels,
                use_qqmusic=bool(settings.use_qqmusic) and "qqmusic" in self.channels,
            )
            if result is None or not result.text:
                self.failed.emit("未找到歌词")
                return
            self.fetched.emit(result.text, str(result.source or ""))
        except Exception as exc:  # noqa: BLE001 - 网络层异常统一转成提示
            log.exception("联网匹配歌词失败")
            self.failed.emit(str(exc))


class PlayerLyricsPanel(QWidget):
    """「歌词」页签。

    Signals:
        offsetChanged(int): 偏移调整后的毫秒值（主窗口可据此刷新提示）。
    """

    offsetChanged = Signal(int)

    def __init__(self, settings=None, parent: Optional[QWidget] = None):
        """歌词面板：列表控件 + 空态提示 + 偏移标签，右键菜单挂两处。

        ``view`` 设成 ``NoSelection`` + ``NoFocus``：歌词是「跟随播放的展示」，
        不该抢焦点也不该出现选中高亮 —— 用户按空格想暂停时，如果焦点在这个列表上，
        空格会被它吃掉。

        右键菜单同时挂在 ``view`` 和面板本体上：歌词区被列表铺满，但空态时列表
        是空的、点上去命中的是面板背景，只挂一处会有一半区域点不出菜单。

        ``_offset_ms`` 从 settings 读、`set_track` 时不清：偏移是**全局偏好**
        （用户的耳机/文件普遍有固定延迟），换歌不该重置。
        """
        super().__init__(parent)
        self.settings = settings
        self._lines: list[tuple[int, str]] = []
        self._times: list[int] = []
        self._meta: dict[str, str] = {}
        self._offset_ms = int(getattr(settings, "playback_lyrics_offset_ms", 0) or 0)
        self._current = -1
        self._track: Optional[dict[str, Any]] = None
        self._worker: Optional[_LyricsFetchWorker] = None
        self._raw_plain = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        root.addWidget(
            SectionHeader(i18n.tr_text("歌词"), i18n.tr_text("右键可微调偏移或联网匹配"))
        )

        self.view = QListWidget()
        self.view.setObjectName("playerLyrics")
        self.view.setSelectionMode(QAbstractItemView.NoSelection)
        self.view.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.view.setFocusPolicy(Qt.NoFocus)
        self.view.setWordWrap(True)
        self.view.setContextMenuPolicy(Qt.CustomContextMenu)
        self.view.customContextMenuRequested.connect(self._show_context_menu)
        root.addWidget(self.view, 1)

        self.hint_label = QLabel(i18n.tr_text("未找到歌词"))
        self.hint_label.setObjectName("hint")
        self.hint_label.setAlignment(Qt.AlignCenter)
        self.hint_label.setWordWrap(True)
        root.addWidget(self.hint_label)

        self.offset_label = QLabel("")
        self.offset_label.setObjectName("hint")
        root.addWidget(self.offset_label)

        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(self._show_context_menu)
        self._refresh_offset_label()
        self.clear()

    # ------------------------------------------------------------ 接口

    def set_track(self, track: Any) -> None:
        """换曲目：找同名 ``.lrc`` → 内嵌标签歌词 → 空态。"""
        data = self._as_dict(track)
        self._track = data
        self.clear()
        if not data:
            return
        path_text = str(data.get("path") or "")
        text = ""
        if path_text:
            sidecar = Path(path_text).with_suffix(".lrc")
            if sidecar.exists():
                text = read_lyrics_file(sidecar)
                if text.strip():
                    log.debug("歌词来自同名 .lrc：%s", sidecar)
        if not text.strip():
            text = str(data.get("lyrics") or "")
        self.set_lyrics(text)
        # v1.6.1 用户反馈：换歌后**自动**联网匹配（网易云 → QQ → LRCLIB 顺序），
        # 不再要求手动右键。开关 playback_auto_lyrics 默认开，设置里可关
        # （PRD 表 5-13 的"在线刮削默认关"针对的是批量元数据刮削，歌词跟播
        # 是展示性的单次请求，不写盘、不上传音频，风险面不同）。
        if not self._lines and not self._raw_plain:
            auto = bool(getattr(self.settings, "playback_auto_lyrics", True))
            if auto:
                self.fetch_online()

    def set_lyrics(self, text: str) -> None:
        """直接喂一段歌词文本（本地/联网结果都走这里）。"""
        self._raw_plain = ""
        self._lines, self._meta = parse_lrc(text or "")
        if self._lines:
            own_offset = 0
            try:
                own_offset = int(self._meta.get("offset", "0") or 0)
            except ValueError:
                own_offset = 0
            if own_offset:
                # LRC 的 offset 是「歌词提前/延后」的毫秒，与界面偏移叠加
                self._lines = [(max(0, ms - own_offset), payload) for ms, payload in self._lines]
                self._lines.sort(key=lambda pair: pair[0])
        self._times = [ms for ms, _ in self._lines]
        self._render()
        self._current = -1

    def set_position(self, ms: int) -> None:
        """按播放位置切高亮行（未变化时不做任何事，避免无谓重绘）。"""
        if not self._lines:
            return
        position = max(0, int(ms or 0)) - self._offset_ms
        index = bisect.bisect_right(self._times, position) - 1
        if index < 0:
            index = -1 if position < self._times[0] else 0
        if index == self._current:
            return
        self._current = index
        self._apply_highlight()

    def clear(self) -> None:
        """清空显示（换曲目或停止时调用）。"""
        self._lines = []
        self._times = []
        self._meta = {}
        self._raw_plain = ""
        self._current = -1
        self.view.clear()
        self.hint_label.setText(i18n.tr_text("未找到歌词"))
        self.hint_label.setVisible(True)

    def current_line_index(self) -> int:
        """当前高亮行的下标；未开始或已停止时为 -1。

        供外部（迷你条、状态栏）判断「有没有在跟唱」，不要用它去索引 ``_lines``。
        """
        return self._current

    def line_count(self) -> int:
        """歌词行数（0 表示没有可显示的时间轴歌词）。"""
        return len(self._lines)

    def offset_ms(self) -> int:
        """当前歌词偏移的毫秒值（正数 = 歌词提前出现）。"""
        return self._offset_ms

    def set_offset_ms(self, value: int, *, persist: bool = True) -> None:
        """设置偏移（毫秒）：高亮位置随之平移，重启后保留。"""
        self._offset_ms = int(value)
        if persist and self.settings is not None:
            try:
                self.settings.playback_lyrics_offset_ms = self._offset_ms
                self.settings.save()
            except OSError:
                log.debug("歌词偏移未能落盘")
        self._refresh_offset_label()
        self._current = -1
        self.offsetChanged.emit(self._offset_ms)

    # ------------------------------------------------------------ 内部

    @staticmethod
    def _as_dict(track: Any) -> Optional[dict[str, Any]]:
        """把 ``Track`` / ``QueueItem`` / 字典统一成字典视图。"""
        if track is None:
            return None
        if isinstance(track, dict):
            return dict(track)
        path = getattr(track, "path", None)
        if path is None:
            return None
        working = getattr(track, "working", None)
        original = getattr(track, "original", None)
        lyrics = ""
        for tags in (working, original):
            if tags is not None and getattr(tags, "lyrics", ""):
                lyrics = str(getattr(tags, "lyrics") or "")
                break
        info = getattr(track, "info", None)
        return {
            "path": str(path),
            "title": getattr(track, "title", "") or Path(str(path)).stem,
            "artist": getattr(track, "artist", "") or "",
            "album": getattr(track, "album", "") or "",
            "duration": float(getattr(info, "duration", 0.0) or 0.0),
            "lyrics": lyrics,
        }

    def _render(self) -> None:
        """按 ``_lines`` 重建列表控件的内容。

        ``payload or "♪"``：LRC 里存在只有时间戳没有文字的行（间奏），
        空字符串在 QListWidget 里会渲染成一条几乎不可见的高度，用户看起来像
        「歌词漏了一段」；用一个音符占位能让段落留白看得见。
        """
        self.view.clear()
        if not self._lines:
            self.hint_label.setText(i18n.tr_text("未找到歌词"))
            self.hint_label.setVisible(True)
            return
        self.hint_label.setVisible(False)
        for _, payload in self._lines:
            item = QListWidgetItem(payload or "♪")
            item.setTextAlignment(Qt.AlignHCenter)
            self.view.addItem(item)
        self._apply_highlight()

    def _apply_highlight(self) -> None:
        """当前行加粗 + 主色，前后两行半透明，其余更淡。"""
        colors = {
            -2: QColor(theme.FG_MUTE),
            -1: QColor(theme.FG_DIM),
            0: QColor(theme.ACCENT),
            1: QColor(theme.FG_DIM),
            2: QColor(theme.FG_MUTE),
        }
        fallback = QColor(theme.FG_MUTE)
        fallback.setAlpha(150)
        for row in range(self.view.count()):
            item = self.view.item(row)
            if item is None:
                continue
            distance = row - self._current
            font = QFont(self.font())
            if distance == 0:
                font.setBold(True)
                font.setPixelSize(max(13, font.pixelSize() + 1) if font.pixelSize() > 0 else 14)
            item.setFont(font)
            item.setForeground(colors.get(distance, fallback))
        if 0 <= self._current < self.view.count():
            self.view.scrollToItem(
                self.view.item(self._current), QAbstractItemView.PositionAtCenter
            )

    def _refresh_offset_label(self) -> None:
        """刷新偏移标签：0 显示「0.0 s」而不是「+0.0 s」。

        零值带正号会让人以为「有一个加号在生效」，而不带符号的 0 更直观地表示
        「没有偏移」。非零保留一位小数并带正负号，方向一眼可辨。
        """
        if self._offset_ms == 0:
            self.offset_label.setText(i18n.tr_format("歌词偏移：{value}", value="0.0 s"))
        else:
            self.offset_label.setText(
                i18n.tr_format("歌词偏移：{value}", value=f"{self._offset_ms / 1000.0:+.1f} s")
            )

    def _show_context_menu(self, pos) -> None:
        """右键菜单：联网匹配（分渠道）+ 偏移微调 + 重置。

        偏移项都返回新值而不是原地累加：``lambda s=step: ... self._offset_ms + s``
        在 lambda 里读当前值，菜单展开后如果偏移被别处改了也能算对。

        正负偏移各列一遍而不是用一个「+/-」切换：调歌词偏移是高频微调动作，
        多一次点击就多一次中断。
        """
        menu = QMenu(self)
        online_menu = menu.addMenu(i18n.tr_text("联网匹配歌词"))
        online_menu.addAction(
            i18n.tr_text("全部渠道（网易云 → QQ → LRCLIB）"),
            lambda: self.fetch_online(),
        )
        online_menu.addAction(
            i18n.tr_text("仅网易云"), lambda: self.fetch_online(("netmusic",))
        )
        online_menu.addAction(
            i18n.tr_text("仅 QQ 音乐"), lambda: self.fetch_online(("qqmusic",))
        )
        online_menu.addAction(
            i18n.tr_text("仅 LRCLIB"), lambda: self.fetch_online(("lrclib",))
        )
        menu.addSeparator()
        for step in OFFSET_STEPS:
            menu.addAction(
                i18n.tr_format("偏移 +{value} s", value=f"{step / 1000.0:.1f}"),
                lambda s=step: self.set_offset_ms(self._offset_ms + s),
            )
        for step in OFFSET_STEPS:
            menu.addAction(
                i18n.tr_format("偏移 -{value} s", value=f"{step / 1000.0:.1f}"),
                lambda s=step: self.set_offset_ms(self._offset_ms - s),
            )
        menu.addAction(
            i18n.tr_text("重置偏移"), lambda: self.set_offset_ms(0)
        )
        menu.exec(self.view.mapToGlobal(pos))

    # ------------------------------------------------------------ 联网

    def fetch_online(self, channels: tuple[str, ...] = ("netmusic", "qqmusic", "lrclib")) -> None:
        """联网匹配歌词：异步抓取，失败只提示不弹窗。

        ``channels`` 由调用方挑（v1.6.1 用户反馈）：自动匹配与右键「全部渠道」
        走默认三元组；右键里单独选「网易云」「QQ 音乐」就只走那一家的曲库。
        """
        if not self._track:
            self.hint_label.setText(i18n.tr_text("未找到歌词"))
            return
        if self.settings is None:
            return
        if bool(getattr(self.settings, "offline_mode", False)):
            self.hint_label.setVisible(True)
            self.hint_label.setText(i18n.tr_text("当前离线模式，无法联网匹配歌词"))
            return
        if self._worker is not None and self._worker.isRunning():
            return
        title = str(self._track.get("title") or "").strip()
        if not title:
            return
        self.hint_label.setVisible(True)
        self.hint_label.setText(i18n.tr_text("正在联网匹配歌词…"))
        worker = _LyricsFetchWorker(
            self.settings,
            title,
            str(self._track.get("artist") or ""),
            str(self._track.get("album") or ""),
            float(self._track.get("duration") or 0.0),
            channels=channels,
            parent=self,
        )
        worker.fetched.connect(self._on_fetched)
        worker.failed.connect(self._on_fetch_failed)
        worker.finished.connect(lambda: setattr(self, "_worker", None))
        self._worker = worker
        worker.start()

    def _on_fetched(self, text: str, source: str) -> None:
        """联网拿到歌词：先按 LRC 解析，解析不出时间轴就按纯文本铺开。

        两条路径都要走：``set_lyrics`` 只处理带时间戳的 LRC，纯文本歌词
        （很多平台返回的就是没有时间轴的文本）会被解析成空列表，
        此时必须补 ``_render_plain``，否则界面显示「未找到歌词」却又收到了内容。

        ``hint_label`` 的可见性按 ``view.count()`` 判断而不是按 ``_lines``：
        纯文本路径不写 ``_lines``，用它判断会把已有内容的界面重新盖上空态提示。
        """
        self.set_lyrics(text)
        if not self._lines:
            # 拿到的是纯文本（无时间轴）：按行铺开，保证「可读」而不是空白
            self._render_plain(text)
        # 有行（带时间轴或纯文本）就藏掉提示，避免「未找到歌词」盖在歌词上
        self.hint_label.setVisible(self.view.count() == 0)
        if source:
            log.info("歌词已联网匹配：%s", source)

    def _on_fetch_failed(self, message: str) -> None:
        """联网失败：只在标签里写原因，不弹窗。

        自动匹配是「换歌就触发」的后台行为，弹窗会在连续切歌时糊满屏幕；
        失败原因写进标签既有反馈又不打断。
        """
        self.hint_label.setVisible(True)
        self.hint_label.setText(i18n.tr_format("未找到歌词（{message}）", message=message))

    def _render_plain(self, text: str) -> None:
        """无时间轴的纯文本歌词：逐行显示，不做高亮。"""
        self._raw_plain = lyrics_mod.clean_lyrics(text or "") or str(text or "")
        lines = [line for line in self._raw_plain.split("\n") if line.strip()]
        if not lines:
            return
        self.view.clear()
        for line in lines:
            item = QListWidgetItem(line)
            item.setTextAlignment(Qt.AlignHCenter)
            self.view.addItem(item)
        self.hint_label.setVisible(False)


__all__ = ["PlayerLyricsPanel", "parse_lrc", "read_lyrics_file", "OFFSET_STEPS"]
