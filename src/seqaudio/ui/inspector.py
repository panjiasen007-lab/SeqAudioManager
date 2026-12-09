"""右侧详情检查器：封面、标签、规格与鉴定结论一屏看完。"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from ..core.authenticity import VERDICT_COLORS
from ..core.model import Track
from ..core.quarantine import human_size
from . import i18n, theme


class InspectorPanel(QWidget):
    editRequested = Signal()
    spectrumRequested = Signal()

    def __init__(self, parent: Optional[QWidget] = None):
        """构建右侧「曲目详情」面板（空态 + 可滚动的信息区）。

        空态与滚动区互斥显示：选中前显示一句引导，选中后整体切换成详情，
        比「显示一堆空字段」清楚得多。
        """
        super().__init__(parent)
        self._track: Optional[Track] = None

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(10)

        head = QLabel("曲目详情")
        head.setObjectName("sectionTitle")
        root.addWidget(head)

        self.empty = QLabel("选中一首曲目，查看封面、标签与鉴定详情")
        self.empty.setObjectName("hint")
        self.empty.setWordWrap(True)
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setMinimumHeight(120)
        root.addWidget(self.empty)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QScrollArea.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.scroll.setVisible(False)
        root.addWidget(self.scroll, 1)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(10)

        self.cover = QLabel("无封面")
        self.cover.setFixedSize(168, 168)
        self.cover.setAlignment(Qt.AlignCenter)
        self.cover.setStyleSheet(
            f"border:1px dashed {theme.LINE}; border-radius:10px;"
            f"color:{theme.FG_MUTE}; background:{theme.BG_CARD};"
        )
        cover_row = QHBoxLayout()
        cover_row.addStretch(1)
        cover_row.addWidget(self.cover)
        cover_row.addStretch(1)
        body_layout.addLayout(cover_row)

        self.title = QLabel("")
        self.title.setWordWrap(True)
        self.title.setStyleSheet(f"color:{theme.FG}; font-size:15px; font-weight:700;")
        self.title.setAlignment(Qt.AlignCenter)
        body_layout.addWidget(self.title)

        self.artist = QLabel("")
        self.artist.setWordWrap(True)
        self.artist.setStyleSheet(f"color:{theme.FG_DIM};")
        self.artist.setAlignment(Qt.AlignCenter)
        body_layout.addWidget(self.artist)

        self.album = QLabel("")
        self.album.setWordWrap(True)
        self.album.setStyleSheet(f"color:{theme.FG_MUTE}; font-size:11px;")
        self.album.setAlignment(Qt.AlignCenter)
        body_layout.addWidget(self.album)

        self._line = QFrame()
        self._line.setFixedHeight(1)
        body_layout.addWidget(self._line)

        self.info = QFormLayout()
        self.info.setContentsMargins(0, 0, 0, 0)
        self.info.setHorizontalSpacing(10)
        self.info.setVerticalSpacing(6)
        self.info.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._info_labels: dict[str, QLabel] = {}
        for key, label in (
            ("format", "格式"),
            ("spec", "规格"),
            ("duration", "时长"),
            ("bitrate", "码率"),
            ("size", "大小"),
            ("path", "路径"),
        ):
            value = QLabel("—")
            value.setWordWrap(key == "path")
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            value.setStyleSheet(f"color:{theme.FG_DIM};")
            self._info_labels[key] = value
            self.info.addRow(label, value)
        body_layout.addLayout(self.info)

        self.verdict = QLabel("")
        self.verdict.setWordWrap(True)
        self.verdict.setStyleSheet(
            f"padding:8px 10px; border:1px solid {theme.LINE_SOFT};"
            f"border-radius:8px; background:{theme.BG_CARD};"
        )
        body_layout.addWidget(self.verdict)

        button_row = QHBoxLayout()
        button_row.setSpacing(8)
        self.edit_btn = QPushButton("编辑标签")
        self.edit_btn.setObjectName("primary")
        self.edit_btn.setCursor(Qt.PointingHandCursor)
        self.edit_btn.clicked.connect(self.editRequested)
        self.spectrum_btn = QPushButton("查看频谱")
        self.spectrum_btn.setObjectName("ghost")
        self.spectrum_btn.setCursor(Qt.PointingHandCursor)
        self.spectrum_btn.clicked.connect(self.spectrumRequested)
        button_row.addWidget(self.edit_btn, 1)
        button_row.addWidget(self.spectrum_btn, 1)
        body_layout.addLayout(button_row)
        body_layout.addStretch(1)

        self.scroll.setWidget(body)

    def _apply_theme_styles(self) -> None:
        """按当前主题重刷面板内各标签的内联样式。

        这些标签的配色来自 ``theme`` 常量而非 QSS 类：详情面板的文字层级
        （标题/歌手/专辑/附加信息）需要在同一块区域里精确控制明度，
        用 QSS 选择器写会侵入全局样式表。

        因此切主题后必须调这个函数 —— QSS 重设不会覆盖已设的内联样式，
        不重刷面板会停留在旧主题的配色上。
        """
        self.title.setStyleSheet(f"color:{theme.FG}; font-size:15px; font-weight:700;")
        self.artist.setStyleSheet(f"color:{theme.FG_DIM};")
        self.album.setStyleSheet(f"color:{theme.FG_MUTE}; font-size:11px;")
        self._line.setStyleSheet(f"background:{theme.LINE_SOFT};")
        for label in self._info_labels.values():
            label.setStyleSheet(f"color:{theme.FG_DIM};")

    def set_track(self, track: Optional[Track]) -> None:
        """切换要展示的曲目（``None`` 显示空态）。

        传 ``None`` 时只切可见性就返回：空态下继续走后面的字段填充会
        在已隐藏的控件上写一堆旧数据，下次显示时先闪一下旧内容。
        """
        self._track = track
        self.empty.setVisible(track is None)
        self.scroll.setVisible(track is not None)
        self._apply_theme_styles()
        if track is None:
            return

        self.title.setText(track.working.title or track.original.title or track.path.stem)
        self.artist.setText(track.working.artist or track.original.artist or "—")
        album = track.working.album or track.original.album
        self.album.setText(album or "")

        info = track.info
        self._info_labels["format"].setText(info.fmt or "—")
        self._info_labels["spec"].setText(info.spec_text)
        self._info_labels["duration"].setText(track.duration_text)
        self._info_labels["bitrate"].setText(info.bitrate_text)
        self._info_labels["size"].setText(human_size(info.file_size) if info.file_size else "—")
        self._info_labels["path"].setText(str(track.path))

        self._render_cover(track)

        auth = track.authenticity
        if auth is None:
            self.verdict.setText(i18n.tr_text("尚未进行真假无损鉴定"))
            self.verdict.setStyleSheet(
                f"padding:8px 10px; border:1px solid {theme.LINE_SOFT};"
                f"border-radius:8px; color:{theme.FG_DIM}; background:{theme.BG_CARD};"
            )
            return
        color = VERDICT_COLORS.get(auth.verdict, theme.FG_DIM)
        text = f"<b style='color:{color}'>{i18n.tr_verdict(auth.verdict)}</b>"
        detail = auth.detail_text
        if detail:
            text += f"<br><span style='color:{theme.FG_DIM}'>{i18n.tr_text(detail)}</span>"
        self.verdict.setText(text)
        self.verdict.setStyleSheet(
            f"padding:8px 10px; border:1px solid {theme.LINE_SOFT};"
            f"border-radius:8px; background:{theme.BG_CARD};"
        )

    def refresh(self) -> None:
        """按当前曲目重绘（编辑标签、匹配结果回来之后调）。"""
        self.set_track(self._track)

    def _render_cover(self, track: Track) -> None:
        """渲染封面：有内嵌图就显示，没有则回到占位。

        ``loadFromData`` 失败时**不清掉**旧样式：损坏的封面数据不该让整个
        封面区域变成一块无边框的空白（看起来像布局坏了），保持占位更稳。
        """
        data = track.working.cover
        if data:
            pix = QPixmap()
            if pix.loadFromData(data):
                self.cover.setText("")
                self.cover.setStyleSheet(
                    f"border:1px solid {theme.LINE}; border-radius:10px;"
                )
                self.cover.setPixmap(
                    pix.scaled(166, 166, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                )
                return
        self.cover.setPixmap(QPixmap())
        self.cover.setText(i18n.tr_text("无封面"))
        self.cover.setStyleSheet(
            f"border:1px dashed {theme.LINE}; border-radius:10px;"
            f"color:{theme.FG_MUTE}; background:{theme.BG_CARD};"
        )
