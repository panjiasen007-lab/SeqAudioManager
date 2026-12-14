"""曲目表格模型：把 Track 列表映射成 Qt 表格，支持排序与状态着色。"""

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QSortFilterProxyModel
from PySide6.QtGui import QColor, QBrush, QFont

from ..core.model import Track, TrackStatus
from . import i18n

#: (表头, 取值函数, 列宽)
COLUMNS: list[tuple[str, Callable[[Track], Any], int]] = [
    ("状态", lambda t: t.status.value, 96),
    ("歌名", lambda t: t.working.title or t.original.title, 130),
    ("歌手", lambda t: t.working.artist or t.original.artist, 84),
    ("专辑", lambda t: t.working.album or t.original.album, 82),
    ("年份", lambda t: (t.working.date or t.original.date)[:4], 46),
    ("格式", lambda t: t.info.fmt, 50),
    ("规格", lambda t: t.info.spec_text, 114),
    ("时长", lambda t: t.duration_text, 46),
    ("无损", lambda t: t.info.kind_text, 42),
    ("置信度", lambda t: f"{t.confidence:.0%}" if t.confidence else "", 54),
    ("鉴定结果", lambda t: (t.authenticity.verdict if t.authenticity else ""), 80),
    ("来源", lambda t: t.source, 80),
    ("文件名", lambda t: (
        f"{t.path.name} · #{t.cue_track_entry.number}" if t.cue_track_entry else t.path.name
    ), 150),
    ("说明", lambda t: " | ".join(t.notes), 180),
    # 音质档位必须**追加在末尾**（index 14），不能插在中间：``column_widths``
    # 与 ``hidden_columns`` 都按列序号持久化，插中间会让老用户已保存的列宽与
    # 隐藏状态整体错位一列。宽度 74 能放下「高码率有损」5 个字。
    ("音质", lambda t: t.info.tier, 74),
]

#: 默认折叠的次要列：年份 / 时长 / 无损 / 来源 / 说明。
#: 文件名是用户定位文件的主要依据，默认展开。
HIDDEN_BY_DEFAULT = {4, 7, 8, 11, 13}

#: 歌名随窗口伸缩，其余列固定宽度
STRETCH_COLUMN = 1

STATUS_COLORS = {
    TrackStatus.DONE: QColor("#3fb950"),
    TrackStatus.FAILED: QColor("#f85149"),
    TrackStatus.NEEDS_REVIEW: QColor("#d29922"),
    TrackStatus.UNSUPPORTED: QColor("#8b949e"),
    TrackStatus.SKIPPED: QColor("#8b949e"),
    TrackStatus.MATCHED: QColor("#58a6ff"),
    TrackStatus.WRITING: QColor("#a371f7"),
    TrackStatus.READING: QColor("#a371f7"),
}


class TrackTableModel(QAbstractTableModel):
    #: 自定义角色：该行是否为「正在播放」（delegate 用它画左侧播放条与 ▶ 标记）
    PlayingRole = Qt.UserRole + 1

    def __init__(self, tracks: Optional[list[Track]] = None, parent=None):
        """建模型并把初始曲目建成 id 索引。

        ``_playing_*`` 三个字段是「正在播放」标记的三件套：路径 + CUE 轨号（联合标识）、
        对象引用（兜底匹配）、以及缓存的行号。行号必须缓存：delegate 每画一列都会问
        ``PlayingRole``，若每次线性扫列表，表格重绘会退化成 O(n²)。
        """
        super().__init__(parent)
        self._tracks: list[Track] = list(tracks) if tracks else []
        self._row_of: dict[int, int] = self._build_index()
        # 当前正在播放的曲目（path + CUE 轨号联合标识）。v1.6 队列并入列表后，
        # 表格就是播放队列，用整行加粗标记"正在播哪首"——不污染文本、不抢选择焦点。
        self._playing_path = ""
        self._playing_cue_seq = -1
        self._playing_track_ref = None
        # 播放行行号缓存：delegate 每列都会问 PlayingRole，逐次 O(n) 扫描会退化成
        # O(n²)，这里在结构或标记变化时一次算好。
        self._playing_row = -1

    # ------------------------------------------------------------ 播放标记

    @staticmethod
    def _identity(track: Track) -> tuple[str, int]:
        """取「曲目身份」：``(路径字符串, CUE 轨号)``。

        为什么要联合标识：CUE 分轨的十几个子轨共享同一个物理文件路径，只比路径会把
        整张专辑的行全部点亮。没有 CUE 条目时轨号为 -1，退化成「按文件比」。
        ``getattr`` 兜底是为了兼容早期没有 ``cue_track_entry`` 属性的 Track 实例。
        """
        entry = getattr(track, "cue_track_entry", None)
        seq = int(getattr(entry, "sequence", getattr(entry, "index", -1)) or -1) if entry else -1
        return (str(getattr(track, "path", "")), seq)

    def set_playing(self, track: Optional[Track]) -> None:
        """标记正在播放的行；``None`` 清除标记。"""
        ident = self._identity(track) if track is not None else ("", -1)
        if ident == (self._playing_path, self._playing_cue_seq):
            return
        old_rows = self._playing_rows()
        self._playing_path, self._playing_cue_seq = ident
        self._playing_track_ref = track
        self._refresh_playing_row()
        new_rows = self._playing_rows()
        for row in sorted(set(old_rows) | set(new_rows)):
            if 0 <= row < len(self._tracks):
                self.dataChanged.emit(
                    self.index(row, 0), self.index(row, self.columnCount() - 1)
                )

    def _refresh_playing_row(self) -> None:
        """重算并缓存「正在播放」的行号（取第一个匹配行）。

        只在结构变化或标记变化时调用：``set_tracks`` / ``add_tracks`` / ``remove_rows`` /
        ``set_playing``。不给它在 ``data()`` 里按需重算，就是因为会被每列调用。
        """
        rows = self._playing_rows()
        self._playing_row = rows[0] if rows else -1

    def _playing_rows(self) -> list[int]:
        """找出所有「正在播放」的行。

        正常情况只有 1 行，但同一文件被重复加入列表时可能多行 —— 标记要把它们全部
        点亮，不能只亮第一行。主匹配失败时退化成按**对象同一性**找：曲目在批处理中被
        替换（``Track`` 换了新实例）时路径与轨号可能一致，也可能都没变但对象已换，
        两套判据可以覆盖这两种情况。
        """
        if not self._playing_path:
            return []
        ref = getattr(self, "_playing_track_ref", None)
        rows = [
            i for i, t in enumerate(self._tracks)
            if self._identity(t) == (self._playing_path, self._playing_cue_seq)
        ]
        if not rows and ref is not None:
            rows = [i for i, t in enumerate(self._tracks) if t is ref]
        return rows

    def playing_row(self) -> int:
        """返回缓存的播放行号；越界（被删掉的行）统一返回 -1。

        外面（mini 播放器、快捷键）拿它做「定位到当前曲」，越界给 -1 比抛 IndexError
        更省事，调用方只需判一次 ``>= 0``。
        """
        if 0 <= self._playing_row < len(self._tracks):
            return self._playing_row
        return -1

    def _default_font(self):
        """取应用默认字体作为加粗的基准。

        延迟导入 ``QGuiApplication``：本模块在无 GUI 的测试里也会被 import（模型本身
        不需要 QApplication 就能构造），模块级导入 ``QtGui`` 在纯 headless 环境易踩坑。
        """
        from PySide6.QtGui import QGuiApplication

        return QGuiApplication.font()

    def _build_index(self) -> dict[int, int]:
        """id(track) -> 行号。上千首时避免每次刷新都做 O(n) 的 list.index 扫描。"""
        return {id(t): i for i, t in enumerate(self._tracks)}

    # ---- Qt 接口 ----
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        """返回行数。有父索引时返回 0 —— 这是表格模型，不支持树形层级。"""
        return 0 if parent.isValid() else len(self._tracks)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        """返回列数，由 ``COLUMNS`` 表驱动；有父索引时返回 0。"""
        return 0 if parent.isValid() else len(COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole):
        """表头文案与行号。

        水平表头走 ``i18n.tr_text`` 翻译（``COLUMNS`` 里存的是中文原文，作为翻译键）；
        垂直表头返回 1 起的行号。非 ``DisplayRole`` 一律返回 ``None``，让视图用默认值。
        """
        if role != Qt.DisplayRole:
            return None
        if orientation == Qt.Horizontal:
            return i18n.tr_text(COLUMNS[section][0])
        return section + 1

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole):
        """按角色取单元格数据，是整个表格的绘制入口。

        分支要点：

        * ``DisplayRole``：取值函数包在 try 里，**单条曲目的属性异常不能让整张表崩**。
          状态/无损/鉴定/来源/说明这几列是界面枚举（不是用户数据），要过 i18n。
        * ``PlayingRole`` / 播放行的 ``FontRole``：驱动左侧播放条与整行加粗。
        * ``ForegroundRole``：状态列按状态着色，置信度列按 0.8 / 0.62 两档分级，
          失败行的说明列标红。
        * ``FontRole`` + 歌名列：有 ``working.title`` 时加粗，表示「标签已改待写盘」。
        """
        if not index.isValid():
            return None
        track = self._tracks[index.row()]
        getter = COLUMNS[index.column()][1]

        if role == Qt.DisplayRole:
            try:
                value = getter(track)
            except Exception:  # noqa: BLE001
                return ""
            text = "" if value is None else str(value)
            # 状态 / 无损类型 / 鉴定结论 / 来源 / 说明是界面枚举，不是用户数据
            if index.column() == 10:
                return i18n.tr_verdict(text)
            if index.column() in (0, 8, 11, 13, 14):
                return i18n.tr_text(text)
            return text

        if role == Qt.ToolTipRole:
            return self._tooltip(track)

        if role == self.PlayingRole:
            return self._playing_row == index.row()

        if role == Qt.FontRole and self._playing_row >= 0 and self._playing_row == index.row():
            bold = QFont(self._default_font())
            bold.setBold(True)
            return bold

        if role == Qt.ForegroundRole:
            if index.column() == 0:
                color = STATUS_COLORS.get(track.status)
                if color:
                    return QBrush(color)
            if index.column() == 9 and track.confidence:
                if track.confidence >= 0.8:
                    return QBrush(QColor("#3fb950"))
                if track.confidence >= 0.62:
                    return QBrush(QColor("#d29922"))
                return QBrush(QColor("#f85149"))
            if index.column() == 12 and track.notes:
                if track.status is TrackStatus.FAILED:
                    return QBrush(QColor("#f85149"))
            return None

        if role == Qt.FontRole and index.column() == 1:
            font = QFont()
            font.setBold(bool(track.working.title))
            return font

        if role == Qt.TextAlignmentRole and index.column() in (5, 6, 7, 8, 9, 14):
            return int(Qt.AlignCenter)

        return None

    def _tooltip(self, track: Track) -> str:
        """拼整行悬浮提示：路径、状态、技术规格，再按需追加 CUE、备份、歌词来源、
        变更字段、无损鉴定结论与说明。

        逐项 ``if`` 而非固定模板：曲目在扫描早期只有路径与规格，鉴定/备份/歌词字段都
        是后补的，硬拼会出现一排「None」。空行不占提示框高度，用户也读不出多余信息。
        """
        lines = [
            i18n.tr_format("路径：{path}", path=track.path),
            i18n.tr_format("状态：{status}", status=i18n.tr_text(track.status.value)),
            i18n.tr_format(
                "技术：{value}",
                value=f"{track.info.fmt} / {track.info.spec_text} / "
                f"{track.info.bitrate_text} / {i18n.tr_text(track.info.kind_text)}",
            ),
            i18n.tr_format("音质：{value}", value=i18n.tr_text(track.info.tier_text)),
        ]
        if track.cue:
            lines.append(
                i18n.tr_format(
                    "CUE：{name}（{count} 轨）",
                    name=track.cue.cue_path.name,
                    count=len(track.cue.tracks),
                )
            )
        if track.backup_path:
            lines.append(i18n.tr_format("备份：{path}", path=track.backup_path))
        if track.lyrics_src:
            lines.append(i18n.tr_format("歌词来源：{source}", source=i18n.tr_text(track.lyrics_src)))
        if track.changed_fields:
            lines.append(
                i18n.tr_format(
                    "变更字段：{fields}", fields=", ".join(track.changed_fields)
                )
            )
        if track.authenticity is not None:
            from .i18n import tr_verdict

            auth = track.authenticity
            lines.append(
                i18n.tr_format(
                    "无损鉴定：{verdict}（{detail}）",
                    verdict=tr_verdict(auth.verdict),
                    detail=i18n.tr_text(auth.detail_text),
                )
            )
            lines.extend(f"  · {i18n.tr_text(r)}" for r in auth.reasons)
        if track.notes:
            lines.append(i18n.tr_text("说明："))
            lines.extend(f"  · {i18n.tr_text(n)}" for n in track.notes)
        return "\n".join(lines)

    # ---- 数据操作 ----
    def set_tracks(self, tracks: list[Track]) -> None:
        """整表替换（打开文件夹、清空后重填）。

        必须 ``beginResetModel``/``endResetModel`` 成对：否则视图的行数缓存不更新，
        滚动条与选择区都会错位。内部 ``list(tracks)`` 拷贝一份 —— 模型删行用 ``pop``，
        共享引用会把调用方持有的列表一起删掉。
        """
        self.beginResetModel()
        # 拷贝一份：模型删行用 list.pop，共享引用会把调用方的列表也删掉
        self._tracks = list(tracks)
        self._row_of = self._build_index()
        self._refresh_playing_row()
        self.endResetModel()

    def add_tracks(self, tracks: list[Track]) -> int:
        """追加若干曲目到末尾，返回实际追加数量。

        空列表直接返回 0：``beginInsertRows`` 传 ``last = -1`` 会让 Qt 断言失败。
        用 ``extend`` 而非逐个 append —— 一次插入区间比为每行发一次信号快得多。
        """
        if not tracks:
            return 0
        self.beginInsertRows(QModelIndex(), len(self._tracks), len(self._tracks) + len(tracks) - 1)
        self._tracks.extend(tracks)
        self._row_of = self._build_index()
        self._refresh_playing_row()
        self.endInsertRows()
        return len(tracks)

    def track_at(self, row: int) -> Optional[Track]:
        """按行号取曲目；越界返回 ``None``（筛选代理与 delegate 都靠这个判空）。"""
        if 0 <= row < len(self._tracks):
            return self._tracks[row]
        return None

    def tracks(self) -> list[Track]:
        """返回曲目列表的浅拷贝，防止调用方直接改模型内部顺序。"""
        return list(self._tracks)

    def refresh_row(self, track: Track) -> None:
        """按对象刷新单行（标签写回后调）。

        走 ``id()`` 索引 O(1) 定位；找不到说明该曲目已不在模型里（别的线程删过），
        静默返回 —— 这里抛异常会让批处理线程整个挂掉。
        """
        row = self._row_of.get(id(track))
        if row is None:
            return
        self.dataChanged.emit(self.index(row, 0), self.index(row, len(COLUMNS) - 1))

    def refresh_all(self) -> None:
        """刷新全部单元格（改设置、切主题、批量鉴定完成后调）。

        空表提前返回：``index(len-1, ...)`` 在空表时是 -1，会让 Qt 打警告。
        """
        if not self._tracks:
            return
        self.dataChanged.emit(
            self.index(0, 0), self.index(len(self._tracks) - 1, len(COLUMNS) - 1)
        )

    def remove_rows(self, rows: list[int]) -> int:
        """删除若干行。

        beginRemoveRows() 必须与 endRemoveRows() 成对出现，否则视图收不到
        行数变化通知，删除后列表会残留空行（不重新补位）。
        """
        removed = 0
        for row in sorted(set(rows), reverse=True):
            if 0 <= row < len(self._tracks):
                self.beginRemoveRows(QModelIndex(), row, row)
                try:
                    self._tracks.pop(row)
                    removed += 1
                finally:
                    self.endRemoveRows()
        if removed:
            self._row_of = self._build_index()
            self._refresh_playing_row()
        return removed

    def remove_tracks(self, tracks: list[Track]) -> int:
        """按对象删除（清理/隔离后调用）。用 id 索引定位，避免逐行扫描。"""
        rows = [self._row_of[id(t)] for t in tracks if id(t) in self._row_of]
        return self.remove_rows(rows)

    def clear(self) -> None:
        """清空全部曲目。走 ``set_tracks([])``，复用同一套重置通知。"""
        self.set_tracks([])


class TrackFilterProxy(QSortFilterProxyModel):
    """按文本与「只看无损 / 只看失败」筛选。"""

    def __init__(self, parent=None):
        """初始化六路筛选条件：文本、只看无损、只看问题、鉴定分组、规格、音质。

        ``setSortRole(Qt.DisplayRole)`` 必须设：默认排序角色是 ``EditRole``，而本模型
        只实现 ``DisplayRole``，不设会导致点表头排序时全部当成空值、顺序错乱。
        """
        super().__init__(parent)
        self._text = ""
        self._lossless_only = False
        self._problems_only = False
        self._verdict_group = "all"
        self._spec_filter = "all"
        self._tier_filter = "all"
        self.setSortRole(Qt.DisplayRole)

    def set_verdict_group(self, group: str) -> None:
        """按鉴定结论筛选：all / true / fake / suspect / suspect_any / unknown。"""
        self._verdict_group = group or "all"
        self.invalidateFilter()

    def set_text(self, text: str) -> None:
        """设置文本筛选词（大小写不敏感，前后空白去掉）。

        ``invalidateFilter()`` 是重筛的唯一入口 —— 只改字段不调用，视图不会刷新。
        """
        self._text = (text or "").strip().lower()
        self.invalidateFilter()

    def set_spec_filter(self, key: str) -> None:
        """按采样率 / 位深 / DSD 规格筛选（全部 / 44.1k / 48k / 96k / 176.4k+ / DSD / 位深）。"""
        self._spec_filter = key or "all"
        self.invalidateFilter()

    def set_tier_filter(self, key: str) -> None:
        """按音质档位筛选（全部 / 仅 DSD / 母带级及以上 / … / 仅有损）。

        语义是「**该档及以上**」，用 ``TIER_RANK`` 比较而不是枚举顺序 —— 枚举
        顺序会随插入新档位而漂移，显式权重才是稳定的。

        ``未知``（rank 0）在**所有**档位（含「仅有损」）下都被排除：它是「还没
        探测出参数」的行（连 ``fmt`` 都空），不是低质量结果。用户选「母带级及
        以上」时不想看到它，选「仅有损」时同样不想 —— 那一档是为了找出该替换
        的低质量文件，把未探测行混进来会误导。前五档用「低于门槛即排除」天然
        满足这条，「仅有损」是唯一的反向集合，所以必须逐档显式匹配。
        """
        self._tier_filter = key or "all"
        self.invalidateFilter()

    def set_lossless_only(self, enabled: bool) -> None:
        """开关「只看无损」。

        判据是 ``info.lossless``（由格式与频谱特征推出），不是「文件名带 flac」——
        所以假的 .flac（MP3 转码冒充）仍会通过这一层，需要叠加鉴定分组筛选。
        """
        self._lossless_only = enabled
        self.invalidateFilter()

    def set_problems_only(self, enabled: bool) -> None:
        """开关「只看问题」：失败 / 待复核 / 不支持，或鉴定结论可疑。"""
        self._problems_only = enabled
        self.invalidateFilter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        """七道筛选叠加，全部通过才显示该行。

        顺序按「判断成本从低到高」排列，短路掉大多数行：

        1. 无损开关 —— 读一个 bool。
        2. 音质档位 —— 一次纯算术（不读文件、不解码）+ 一次整数比较。
        3. 规格筛选 —— 采样率/位深比对。DSD 的判定要兼容三种来源：显式 ``dsd_rate``、
           格式名 DSF/DFF、以及「1bit + 采样率 ≥352.8k」这种只体现在参数上的 DSD。
           位深筛选一律先排除 DSD —— DSD 的 1bit 不是 PCM 位深，混进「16bit」筛选
           会让用户以为 DSD 转成了 16bit。
        4. 鉴定分组 —— ``suspect_any`` 是「可疑 + 假无损」的合并快捷项。
        5. 只看问题 —— 状态三选一，或鉴定结论可疑。
        6. 文本 —— 拼文件名/歌名/歌手/专辑/格式做子串匹配，**放最后**：要拼接五个
           字符串并转小写，是这里最贵的一步。
        """
        model = self.sourceModel()
        if model is None:
            return True
        track = model.track_at(source_row)
        if track is None:
            return False
        if self._lossless_only and not track.info.lossless:
            return False
        if self._tier_filter != "all":
            # 成本最低的一道：只算一次档位（纯算术，不解码），再与门槛比较。
            # 放在规格筛选之前是刻意的 —— 它比规格筛选的多种分支更短。
            from ..core.quality import TIER_RANK

            rank = TIER_RANK.get(track.info.tier, 0)
            key = self._tier_filter
            if key == "dsd":
                if rank < TIER_RANK["DSD64"]:
                    return False
            elif key in ("master", "hires", "cd", "lossless"):
                floor = {
                    "master": TIER_RANK["母带级"],
                    "hires": TIER_RANK["Hi-Res"],
                    "cd": TIER_RANK["CD 级"],
                    "lossless": TIER_RANK["无损"],
                }[key]
                if rank < floor:
                    return False
            elif key == "lossy":
                # 严格限定在「有损两档」，**不能**写成 ``rank < 有损门槛``：
                # 「未知」的 rank 是 0，任何「低于某门槛」的写法都会把它一起
                # 纳进来。但「未知」是**还没探测出参数**（连 fmt 都空），不是
                # 有损 —— 用户选「仅有损」是想找出该替换的低质量文件，把未探测
                # 行混进来会误导。而且其它「及以上」筛选天然会把空行排除，只有
                # 反向比较会漏掉，逻辑上也不对称。
                if rank not in (TIER_RANK["高码率有损"], TIER_RANK["有损"]):
                    return False
        if self._spec_filter != "all":
            info = track.info
            sr = info.sample_rate or 0
            bits = info.bit_depth or 0
            is_dsd = bool(info.dsd_rate) or info.fmt in ("DSF", "DFF") or (
                bits == 1 and sr >= 352800
            )
            key = self._spec_filter
            if key == "dsd":
                if not is_dsd:
                    return False
            elif key == "sr44100":
                if sr != 44100:
                    return False
            elif key == "sr48000":
                if sr != 48000:
                    return False
            elif key == "sr96000":
                if sr != 96000:
                    return False
            elif key == "sr_hi":
                if sr < 176400:
                    return False
            elif key == "bit16":
                if is_dsd or bits != 16:
                    return False
            elif key == "bit24":
                if is_dsd or bits != 24:
                    return False
            elif key == "bit32":
                if is_dsd or bits < 32:
                    return False
        if self._verdict_group != "all":
            from ..core.authenticity import group_of

            verdict = track.authenticity.verdict if track.authenticity else ""
            group = group_of(verdict)
            if self._verdict_group == "suspect_any":
                if group not in ("fake", "suspect"):
                    return False
            elif group != self._verdict_group:
                return False
        if self._problems_only:
            problematic = track.status in (
                TrackStatus.FAILED,
                TrackStatus.NEEDS_REVIEW,
                TrackStatus.UNSUPPORTED,
            ) or (track.authenticity is not None and track.authenticity.is_suspicious)
            if not problematic:
                return False
        if self._text:
            haystack = " ".join(
                [
                    track.path.name,
                    track.working.title,
                    track.working.artist,
                    track.working.album,
                    track.info.fmt,
                ]
            ).lower()
            if self._text not in haystack:
                return False
        return True
