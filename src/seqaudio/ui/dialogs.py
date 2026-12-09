"""对话框：手动编辑标签、候选匹配选择、重命名预览、水印清理预览。"""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..core.model import MatchCandidate, Tags, Track
from ..core.rename import RenamePlan
from . import i18n, theme
from .widgets import Card


class TagEditDialog(QDialog):
    """手动修改单曲标签（需求 2.5：识别不准时可手动修改信息与封面）。"""

    FIELDS = [
        ("歌名", "title"),
        ("歌手", "artist"),
        ("专辑", "album"),
        ("专辑艺术家", "albumartist"),
        ("年份", "date"),
        ("流派", "genre"),
        ("曲目号", "track"),
        ("碟号", "disc"),
    ]

    def __init__(self, track: Track, parent=None):
        """建单曲标签编辑窗（两列字段 + 歌词 + 封面）。

        **尺寸按屏幕可用空间算，不写死**：

        * 默认 880×720，但会被屏幕可用区压到「至少 780×560」的上限内；
        * 矮屏（笔记本 768 高）上宁可出滚动条，也不能让 Qt 把输入框压成十几像素的一条 —— 所以尺寸只在构造时算一次，且 ``setMinimumSize`` 锁住下限。

        字段布局用 ``i % 2 == 0`` 拆成左右两列：八字段的固定顺序是按「常用度」排的，而不是按左侧/右侧分组 —— 这样左右两列各自从上往下读都是依赖顺序，不会出现「歌手在右、专辑在左」这种跳跃。

        ``textChanged`` 里把文本同步到 tooltip：``QLineEdit`` 显示不下长文本时会从右侧截断，而专辑名全名恰恰是最需要看全的信息，悬停能看到完整值。

        四个 ``Card`` 分区（曲目信息 / 歌词 / 封面）用不同主题色标记，这是纯视觉引导 —— 用户在一屏里找「封面在哪」不需要读标题。
        """
        super().__init__(parent)
        self.track = track
        self.setWindowTitle(f"编辑标签 — {track.path.name}")
        # 两列字段并排，窗口太窄时每个输入框只剩一百多像素，长歌名/专辑名
        # 直接被截断。默认给足宽度，并给每个输入框设下限，窗口再被缩小时
        # 也不会挤成看不见文字。
        #
        # 高度按屏幕可用空间给：屏幕较矮时宁可出滚动条，
        # 也不能让 Qt 把输入框压成十几像素的一条。
        screen = parent.screen() if parent is not None else None
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        max_h = 720
        max_w = 880
        if screen is not None:
            avail = screen.availableGeometry()
            max_h = min(max_h, max(560, avail.height() - 70))
            max_w = min(max_w, max(780, avail.width() - 80))
        self.resize(max_w, max_h)
        self.setMinimumSize(780, 560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        body = QWidget()
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(10)

        # ---- 曲目信息 ----
        info_card = Card("曲目信息", track.info.fmt)
        self.edits: dict[str, QLineEdit] = {}

        # 文件名（只读）+ 按文件名补全。
        # 文件名不是标签，改它不等于改标签，所以不做成可编辑字段；但抓轨工具
        # 常把真实歌名只留在文件名里（title 写成 Track 01），这里给一个一键
        # 反向补全的入口，比让用户对着两列手动抄要可靠。
        name_row = QHBoxLayout()
        name_row.setSpacing(8)
        filename_label = QLabel(track.path.name)
        filename_label.setStyleSheet(f"color:{theme.FG_DIM};")
        filename_label.setToolTip(str(track.path))
        filename_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.fill_hint = QLabel("")
        self.fill_hint.setStyleSheet(f"color:{theme.FG_MUTE}; font-size:11px;")
        self.fill_hint.setVisible(False)
        fill_btn = QPushButton("按文件名补全")
        fill_btn.setObjectName("ghost")
        fill_btn.setCursor(Qt.PointingHandCursor)
        fill_btn.setToolTip(
            "把文件名里的「轨道号 / 歌手 / 歌名」填进上面的字段（只填空值或占位符，不覆盖已有内容）"
        )
        fill_btn.clicked.connect(self._fill_from_filename)
        name_row.addWidget(self._dim_label("文件名"))
        name_row.addWidget(filename_label, 1)
        name_row.addWidget(fill_btn)
        info_card.add_layout(name_row)
        info_card.add_widget(self.fill_hint)

        rows: list[tuple[str, QWidget]] = []
        left_form: list[tuple[str, QWidget]] = []
        right_form: list[tuple[str, QWidget]] = []
        for i, (label, key) in enumerate(self.FIELDS):
            edit = QLineEdit(track.working.get(key))
            edit.setMinimumWidth(250)
            edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            edit.setToolTip(edit.text())
            edit.textChanged.connect(
                lambda text, e=edit: e.setToolTip(text)
            )
            self.edits[key] = edit
            (left_form if i % 2 == 0 else right_form).append((label, edit))

        two_col = QHBoxLayout()
        two_col.setSpacing(18)
        two_col.addLayout(self._mini_form(left_form), 1)
        two_col.addLayout(self._mini_form(right_form), 1)
        info_card.add_layout(two_col)

        self.comment_edit = QTextEdit(track.working.comment)
        # 注释常被拿来放整段说明/水印，56px 只够两行，文字直接被裁掉
        self.comment_edit.setFixedHeight(92)
        info_card.add_widget(self._dim_label("注释"))
        info_card.add_widget(self.comment_edit)
        body_layout.addWidget(info_card)

        # ---- 歌词 ----
        lyrics_card = Card("歌词", "支持 LRC 时间轴", theme.PURPLE)
        self.lyrics_edit = QTextEdit(track.working.lyrics)
        self.lyrics_edit.setMinimumHeight(120)
        self.lyrics_edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        lyrics_card.add_widget(self.lyrics_edit)

        # ---- 封面 ----
        cover_card = Card("封面", "", theme.CYAN)
        cover_row = QHBoxLayout()
        cover_row.setSpacing(14)
        self.cover_label = QLabel("无封面")
        self.cover_label.setFixedSize(104, 104)
        self.cover_label.setAlignment(Qt.AlignCenter)
        self.cover_label.setStyleSheet(
            f"border:1px dashed {theme.LINE}; border-radius:8px; "
            f"color:{theme.FG_MUTE}; background:{theme.BG_CARD};"
        )
        cover_row.addWidget(self.cover_label, 0, Qt.AlignTop)

        btn_col = QVBoxLayout()
        btn_col.setSpacing(6)
        pick_btn = QPushButton("选择图片…")
        pick_btn.setObjectName("ghost")
        pick_btn.setCursor(Qt.PointingHandCursor)
        pick_btn.clicked.connect(self._pick_cover)
        clear_btn = QPushButton("清除封面")
        clear_btn.setObjectName("ghost")
        clear_btn.setCursor(Qt.PointingHandCursor)
        clear_btn.clicked.connect(self._clear_cover)
        btn_col.addWidget(pick_btn)
        btn_col.addWidget(clear_btn)
        btn_col.addStretch(1)
        cover_row.addLayout(btn_col)
        cover_row.addStretch(1)
        cover_card.add_layout(cover_row)
        # 歌词与封面并排：封面预览固定 104px，卡片宽度跟随按钮文案，
        # 不再写死 286px（俄/法长译文会被裁掉）
        cover_card.setMaximumWidth(380)
        lower_row = QHBoxLayout()
        lower_row.setSpacing(10)
        lower_row.addWidget(lyrics_card, 1)
        lower_row.addWidget(cover_card)
        body_layout.addLayout(lower_row, 1)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(body)
        layout.addWidget(scroll, 1)

        self._pending_cover: Optional[bytes] = track.working.cover
        self._pending_mime = track.working.cover_mime
        self._render_cover()

        # ---- 底部操作 ----
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.Ok)
        ok_btn.setText("保存到列表")
        ok_btn.setObjectName("primary")
        ok_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn = buttons.button(QDialogButtonBox.Cancel)
        cancel_btn.setText("取消")
        cancel_btn.setObjectName("ghost")
        cancel_btn.setCursor(Qt.PointingHandCursor)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    @staticmethod
    def _mini_form(rows: list[tuple[str, QWidget]]) -> QFormLayout:
        """建一个紧凑的 ``QFormLayout``（两列布局里各一个）。

        ``AllNonFixedFieldsGrow`` 是关键：默认策略下只有最后一列会拉伸，而这里字段值全部是 ``QLineEdit``，需要它们各自吃掉所在列的剩余宽度 —— 不然右侧会留下一条空白，输入框只有一半宽。
        标签右对齐（``AlignRight | AlignVCenter``）：中文标签长度不一（「歌名」两字 vs 「专辑艺术家」五字），左对齐会让输入框起点参差不齐。
        """
        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(7)
        form.setHorizontalSpacing(8)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        for label, widget in rows:
            form.addRow(label, widget)
        return form

    @staticmethod
    def _dim_label(text: str) -> QLabel:
        """建一个弱化的小标签（走 ``hint`` 样式）。

        ``objectName = "hint"`` 而不是内联 ``setStyleSheet``：主主题的 QSS 里已有 ``#hint`` 规则，切换主题时它会跟着变；内联样式是死的，浅色主题下会变成看不清的灰。
        """
        label = QLabel(text)
        label.setObjectName("hint")
        return label

    def _fill_from_filename(self) -> None:
        """用文件名解析结果补标签：只填空值 / 占位符，不覆盖用户已有内容。"""
        from ..core.probe import (
            guess_from_filename,
            is_placeholder_artist,
            is_placeholder_title,
        )

        guessed = guess_from_filename(self.track.path)
        filled: list[str] = []
        for key, label in (("track", "曲目号"), ("artist", "歌手"), ("title", "歌名")):
            edit = self.edits.get(key)
            if edit is None:
                continue
            value = (getattr(guessed, key, "") or "").strip()
            if not value:
                continue
            current = edit.text().strip()
            placeholder = (
                (key == "title" and is_placeholder_title(current))
                or (key == "artist" and is_placeholder_artist(current))
            )
            if (not current or placeholder) and value != current:
                edit.setText(value)
                filled.append(label)
        if filled:
            self.fill_hint.setText(
                i18n.tr_format(
                    "已按文件名补全：{fields}（仍需点「保存到列表」才生效）",
                    fields="、".join(filled)
                    if i18n.current() in ("zh_CN", "zh_TW")
                    else ", ".join(filled),
                )
            )
        else:
            self.fill_hint.setText(i18n.tr_text("文件名里没有可用的新信息，字段保持原样"))
        self.fill_hint.setVisible(True)

    def _render_cover(self) -> None:
        """按 ``_pending_cover`` 重绘封面预览。

        三条分支：

        * **无封面** → 虚线边框 + 「无封面」文字。虚线是刻意的视觉语言，表示「这里是个可填充的空位」，与实线的「已有内容」区分；
        * **能解码** → 缩放到 102×102（``KeepAspectRatio`` + ``SmoothTransformation``）。平滑缩放很重要：封面多是几百像素的方图，用默认的快速缩放缩到 102 会出明显锯齿；
        * **解码失败** → 显示「无法预览」而不是留空。留空会让用户以为按钮没生效。

        注意这里**不缓存**解码结果：封面切换频率极低（用户手动选图），而缓存要考虑「同一份字节是否已经解过」，不值得。
        """
        if not self._pending_cover:
            self.cover_label.setText("无封面")
            self.cover_label.setStyleSheet(
                f"border:1px dashed {theme.LINE}; border-radius:8px; "
                f"color:{theme.FG_MUTE}; background:{theme.BG_CARD};"
            )
            self.cover_label.setPixmap(QPixmap())
            return
        pix = QPixmap()
        if pix.loadFromData(self._pending_cover):
            self.cover_label.setStyleSheet(
                f"border:1px solid {theme.LINE}; border-radius:8px;"
            )
            self.cover_label.setPixmap(
                pix.scaled(102, 102, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            )
        else:
            self.cover_label.setText(i18n.tr_text("无法预览"))

    def _pick_cover(self) -> None:
        """选一张本地图片作为封面。

        MIME 靠**魔数**判断而不是扩展名：``\x89PNG`` 头判 PNG，其余一律当 JPEG。扩展名在这件事上完全不可信 —— 用户可能把 PNG 存成 ``.jpg``，而写进标签的 MIME 会影响播放器/资源管理器能否正确显示封面。

        读文件失败静默返回：用户选了张没权限的图，弹个错误框不如什么也不做 —— 对话框还开着，他可以重新选一次。
        """
        path, _ = QFileDialog.getOpenFileName(
            self, i18n.tr_text("选择封面图片"), "", i18n.tr_text("图片 (*.jpg *.jpeg *.png *.webp)")
        )
        if not path:
            return
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError:
            return
        mime = "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
        self._pending_cover, self._pending_mime = data, mime
        self._render_cover()

    def _clear_cover(self) -> None:
        """清空待写入的封面。

        同时清 ``_pending_cover`` 与 ``_pending_mime``：只清前者会让 ``result_tags`` 带着一个空字节 + 旧 MIME 的类型组合，下游写标签时可能被当作「有一张 0 字节的 PNG」。
        """
        self._pending_cover, self._pending_mime = None, ""
        self._render_cover()

    def result_tags(self) -> Tags:
        """把界面上所有输入汇总成一份 ``Tags``（**已 strip**）。

        基底是 ``track.working.copy()`` 而不是新建空 ``Tags``：这个对话框只编辑八个文本字段 + 注释 + 歌词 + 封面，其余字段（bitrate、采样率、内嵌图之外的元数据）都该原样保留。新建空对象会让它们在保存后全部丢失。

        ``copy()`` 不能省 —— 直接在 ``working`` 上改会让「取消」变成无效操作。

        全部 ``strip()``：用户输入的首尾空格几乎总是误触，而标签里带首尾空格会导致排序、去重、搜索全部对不上（``"Abbey Road "`` != ``"Abbey Road"``）。
        """
        tags = self.track.working.copy()
        for key, edit in self.edits.items():
            tags.set(key, edit.text().strip())
        tags.comment = self.comment_edit.toPlainText().strip()
        tags.lyrics = self.lyrics_edit.toPlainText().strip()
        tags.cover = self._pending_cover
        tags.cover_mime = self._pending_mime
        return tags


class BatchTagEditDialog(QDialog):
    """批量编辑多首曲目的标签（V1.1）。

    每个字段前有复选框：**只有勾选的字段才会被批量修改**，未勾选的字段保持
    各曲目原值不变。勾选但留空表示清空该字段 —— 这样可以批量清空注释、流派等。
    """

    FIELDS = [
        ("歌名", "title"),
        ("歌手", "artist"),
        ("专辑", "album"),
        ("专辑艺术家", "albumartist"),
        ("年份", "date"),
        ("流派", "genre"),
        ("曲目号", "track"),
        ("碟号", "disc"),
        ("注释", "comment"),
    ]

    def __init__(self, tracks: list[Track], parent=None):
        """建批量编辑窗（字段前带复选框）。

        每个字段一个 ``QCheckBox`` + 一个 ``QLineEdit``，且**输入框初始禁用**、由复选框的 ``toggled`` 联动启用。这个联动不是装饰 —— 它把「这个字段要不要改」这个二值决定放在了与输入框物理相邻的位置，用户不需要先想清楚再动手。

        ``placeholderText`` 由 ``_placeholder`` 现算：所有选中曲目该字段一致时显示那个值，不一致显示「多个值」。这是理解批量编辑语义的唯一线索 —— 看到「多个值」就知道别指望这里有个「原值」可参考。

        「全选字段 / 全不选」两个快捷按钮：十个字段逐个点很烦，尤其「全不选」是改错之后的重置入口。
        """
        super().__init__(parent)
        self.tracks = tracks
        self.setWindowTitle(f"批量编辑标签 — {len(tracks)} 首曲目")
        self.resize(760, 660)
        self.setMinimumSize(700, 560)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        head = QLabel(f"将对选中的 {len(tracks)} 首曲目批量修改标签。")
        head.setObjectName("hint")
        layout.addWidget(head)

        toggle_row = QHBoxLayout()
        toggle_row.setSpacing(8)
        all_btn = QPushButton("全选字段")
        all_btn.setObjectName("ghost")
        all_btn.setCursor(Qt.PointingHandCursor)
        all_btn.clicked.connect(lambda: self._set_all(True))
        none_btn = QPushButton("全不选")
        none_btn.setObjectName("ghost")
        none_btn.setCursor(Qt.PointingHandCursor)
        none_btn.clicked.connect(lambda: self._set_all(False))
        toggle_row.addWidget(all_btn)
        toggle_row.addWidget(none_btn)
        toggle_row.addStretch(1)
        layout.addLayout(toggle_row)

        card = Card("字段", "打勾才修改", theme.CYAN)
        self.checks: dict[str, QCheckBox] = {}
        self.edits: dict[str, QLineEdit] = {}

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(7)
        form.setHorizontalSpacing(10)
        form.setLabelAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)

        for label, key in self.FIELDS:
            check = QCheckBox(label)
            check.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
            edit = QLineEdit()
            edit.setPlaceholderText(self._placeholder(key))
            edit.setMinimumWidth(240)
            edit.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            edit.setEnabled(False)
            check.toggled.connect(lambda checked, e=edit: e.setEnabled(checked))
            self.checks[key] = check
            self.edits[key] = edit
            form.addRow(check, edit)
        card.add_layout(form)
        layout.addWidget(card)

        note = QLabel(
            "勾选字段并填写新值；勾选但留空 = 清空该字段。\n"
            "未勾选的字段保持各曲目原值不变。"
        )
        note.setObjectName("hint")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch(1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.Ok)
        ok_btn.setText("应用到列表")
        ok_btn.setObjectName("primary")
        ok_btn.setCursor(Qt.PointingHandCursor)
        cancel_btn = buttons.button(QDialogButtonBox.Cancel)
        cancel_btn.setText("取消")
        cancel_btn.setObjectName("ghost")
        cancel_btn.setCursor(Qt.PointingHandCursor)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _set_all(self, checked: bool) -> None:
        """一次勾选/取消所有字段。

        逐个 ``setChecked`` 而不是设一个类级开关：``toggled`` 信号会跟着发出，输入框的启用状态靠它联动 —— 跳过信号的话勾选框全亮了但输入框还是灰的。
        """
        for check in self.checks.values():
            check.setChecked(checked)

    def _placeholder(self, key: str) -> str:
        """占位提示：所有曲目该字段一致时显示原值，不一致显示 <多个值>。"""
        values = {(t.working.get(key) or "").strip() for t in self.tracks}
        values.discard("")
        if not values:
            return "（当前为空）"
        if len(values) == 1:
            return next(iter(values))[:48]
        return i18n.tr_text("<多个值>")

    def result_values(self) -> dict[str, str]:
        """返回勾选字段的目标值；未勾选的字段不出现在结果里。"""
        values: dict[str, str] = {}
        for key, check in self.checks.items():
            if check.isChecked():
                values[key] = self.edits[key].text().strip()
        return values


class CommandPaletteDialog(QDialog):
    """命令面板：按分组搜索操作与设置，Enter 直接执行（Ctrl+K）。"""

    def __init__(
        self,
        commands: list[tuple],
        parent=None,
    ):
        """建命令面板（搜索框 + 分组列表，Enter 直接执行）。

        ``_commands`` 是 ``(分组, 名称, 快捷键, 回调)`` 四元组的列表，由主窗口收集所有动作后传进来 —— 对话框自己不认识任何具体命令，这样新增功能只需在主窗口的注册表里加一条，面板自动跟上。

        ``self.search.setFocus()`` 放在末尾：面板是键盘唤起的（Ctrl+K），焦点必须直接落在搜索框上，用户张口就能打字；焦点留在列表上的话第一下按键会被当成导航，输入的首字直接丢失。
        ``_apply_filter("")`` 先跑一次渲染全部命令 —— 不能留空列表等第一次输入，用户打开面板就该看到全部可选项。
        """
        super().__init__(parent)
        self.setWindowTitle("命令面板")
        self.resize(640, 520)
        self._commands: list[tuple[str, str, str, Callable[[], None]]] = []
        for entry in commands:
            if len(entry) >= 4:
                group, name, shortcut, callback = entry[:4]
            else:
                name, shortcut, callback = entry[:3]
                group = "操作"
            self._commands.append((str(group), str(name), str(shortcut), callback))
        self._filtered: list[int] = []
        self.selected_command: Optional[Callable[[], None]] = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 12, 14, 10)
        layout.setSpacing(8)

        head = QLabel("命令面板")
        head.setObjectName("sectionTitle")
        layout.addWidget(head)

        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索命令或设置，例如「主题」「字体」「鉴定」「只看」…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        self.search.returnPressed.connect(self._accept_current)
        layout.addWidget(self.search)

        self.list = QListWidget()
        self.list.setAlternatingRowColors(False)
        self.list.itemActivated.connect(lambda _: self._accept_current())
        self.list.itemDoubleClicked.connect(lambda _: self._accept_current())
        layout.addWidget(self.list, 1)

        hint = QLabel("Enter 执行 · ↑↓ 选择 · Esc 关闭；设置类命令会立即生效并保存")
        hint.setObjectName("hint")
        layout.addWidget(hint)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("执行")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._accept_current)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._apply_filter("")
        self.search.setFocus()

    def _apply_filter(self, text: str) -> None:
        """按关键词过滤并**重建整个列表**（含分组标题）。

        ``haystack`` 同时拼了分组名、命令名、快捷键三者：
        用户找「上一首」可能打命令名，找「全局快捷键」可能打 ``Ctrl+``，只搜名称会让一半的检索意图落空。

        分组标题是**插入到结果里的普通条目**，因此有两个必须处理的地方：

        * ``setFlags(Qt.NoItemFlags)`` —— 标题不可选、不可点，否则回车会选中一个没有回调的标题；
        * ``setData(Qt.UserRole, None)`` 的缺席（即不设值）成为判据 —— ``_accept_current`` 靠「UserRole 是不是 None」来区分标题与命令。

        ``index`` 存的是 ``_commands`` 里的**原始下标**而不是过滤后的序号：过滤后行号与原始列表的下标不再对应，存原始下标才能在执行时拿对回调。

        ``_filtered`` 同步维护一份可见命令的原始下标表：外部只需要「当前过滤出哪些命令」时不必再扫一遍列表项。

        末尾把光标移到**第一个真命令**（跳过标题）：否则打开面板时光标停在第一个分组标题上，直接回车什么都不会发生。
        """
        keyword = (text or "").strip().lower()
        self.list.clear()
        self._filtered = []
        last_group = ""
        for index, (group, name, shortcut, _) in enumerate(self._commands):
            display_group = i18n.tr_text(group)
            display_name = i18n.tr_text(name)
            haystack = f"{display_group} {display_name} {shortcut}".lower()
            if keyword and keyword not in haystack:
                continue
            if display_group != last_group:
                header = QListWidgetItem(display_group)
                header.setFlags(Qt.NoItemFlags)
                header.setForeground(QBrush(QColor(theme.FG_DIM)))
                header.setBackground(QBrush(QColor(theme.BG_CARD)))
                font = header.font()
                font.setBold(True)
                header.setFont(font)
                header.setSizeHint(QSize(0, 26))
                self.list.addItem(header)
                last_group = display_group
            item = QListWidgetItem(
                f"{display_name}    {shortcut}" if shortcut else display_name
            )
            item.setData(Qt.UserRole, index)
            item.setSizeHint(QSize(0, 30))
            self.list.addItem(item)
            self._filtered.append(index)

        for row in range(self.list.count()):
            if self.list.item(row).data(Qt.UserRole) is not None:
                self.list.setCurrentRow(row)
                break

    def _accept_current(self) -> None:
        """确认：把光标所在的那条命令交出去。

        **从当前行开始向后环形找第一个「真命令」**，而不是直接用 ``currentItem``：
        列表里混着分组标题（``Qt.NoItemFlags``、``UserRole`` 为 ``None``），用户可能用方向键停在标题上直接回车。环形（``% count``）保证停在最后一个条目时也能回到开头找到命令。

        ``0 <= index < len(self._commands)`` 再校验一次：过滤后列表的行号与 ``_commands`` 的下标是两套编号，中间靠 ``UserRole`` 存原始下标，读出来的值必须再夹一次范围才敢拿去索引。
        """
        item = self.list.currentItem()
        if item is None:
            return
        row = self.list.currentRow()
        for offset in range(self.list.count()):
            candidate = self.list.item((row + offset) % self.list.count())
            index = candidate.data(Qt.UserRole)
            if index is not None and 0 <= index < len(self._commands):
                self.selected_command = self._commands[index][3]
                self.accept()
                return


class CandidateDialog(QDialog):
    """候选匹配列表（需求 3.2.5）。"""

    def __init__(self, track: Track, candidates: list[MatchCandidate], parent=None):
        """建候选匹配列表。

        每行的显示格式是 ``[置信度%] 来源 | 标签``，有轨号时再追加「曲目 N」。置信度放最前是为了让「哪个更可信」在扫视时第一时间可见 —— 用户来这个对话框就是为了挑一个，而不是读全文。

        ``UserRole`` 存的是整个 ``MatchCandidate`` 对象而不是下标：候选列表是本次匹配的快照，不存在「外部数据变了、下标失效」的问题，存对象比存下标再去查一次表直接。

        ``itemDoubleClicked`` 直接 ``accept()``：双击选中是列表的通用手势，不必强迫用户再点一次「使用选中项」。

        头部 ``setWordWrap(True)``：本地歌名 + 歌手拼起来常超过 680 px，不换行就从右侧截断，而这行正是用户判断「选哪个候选」的依据。
        """
        super().__init__(parent)
        self.track = track
        self.candidates = candidates
        self.selected: Optional[MatchCandidate] = None
        self.setWindowTitle(f"选择匹配结果 — {track.path.name}")
        self.resize(680, 420)

        layout = QVBoxLayout(self)
        head = QLabel(
            f"本地信息：{track.working.title or track.path.stem}"
            + (f" — {track.working.artist}" if track.working.artist else "")
        )
        head.setStyleSheet("color:#8b909a;")
        # 歌名/歌手很长时单行会被对话框宽度截断
        head.setWordWrap(True)
        layout.addWidget(head)

        self.list = QListWidget()
        self.list.setAlternatingRowColors(True)
        for cand in candidates:
            item = QListWidgetItem(
                f"[{cand.confidence:.0%}] {cand.source}  |  {cand.label}"
                + (
                    i18n.tr_format("  曲目 {number}", number=cand.track)
                    if cand.track else ""
                )
            )
            item.setData(Qt.UserRole, cand)
            self.list.addItem(item)
        if candidates:
            self.list.setCurrentRow(0)
        self.list.itemDoubleClicked.connect(lambda _: self.accept())
        layout.addWidget(self.list, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("使用选中项")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        """确认当前候选并关闭。

        ``if item`` 而非 ``if item is not None`` 之外还挡了空列表——候选为空时 ``currentItem()`` 返回 ``None``，此时直接 ``accept()`` 会让 ``selected`` 保持 ``None`` 而对话框正常关闭，调用方得靠「result 是 Accepted 但 selected 为空」这种别扭状态判断。这里先判空、不关窗，语义更干净。
        """
        item = self.list.currentItem()
        if item:
            self.selected = item.data(Qt.UserRole)
            self.accept()


class RenamePreviewDialog(QDialog):
    """重命名预览（需求 3.5：先看效果确认后再执行）。"""

    def __init__(self, plan: RenamePlan, parent=None):
        """建重命名预览表（三列：状态 / 原名 / 新名）。

        顶部信息行的「跳过数」是**算出来的**而不是取的：
        ``len(plan.items) - len(plan.pending) - len(plan.blocked)``。
        ``RenamePlan`` 只暴露 ``pending``（要改的）与 ``blocked``（冲突的），「不变」这一类没有独立字段 —— 用总数减掉这两类即可，避免在 ``RenamePlan`` 上加一个恒等于减法的冗余属性。

        状态列三档：冲突 → 改名 → 不变。冲突排第一优先判断，因为一个被阻塞的条目即使 ``changed`` 也不该显示成「改名」。

        冲突行的新名位置显示 ``item.reason`` 而不是新文件名：用户需要知道「为什么改不了」（同名文件已存在 / 非法字符），而不是看到一个本来也不会生效的目标名。

        ``NoEditTriggers`` + ``resizeColumnsToContents``：这是只读预览表，允许编辑会让人误以为能在这里改文件名，而改的只是表格里的文字。
        """
        super().__init__(parent)
        self.plan = plan
        self.setWindowTitle(f"重命名预览 — {len(plan.pending)} 项待改名")
        self.resize(820, 520)

        layout = QVBoxLayout(self)
        info = QLabel(
            i18n.tr_format(
                "模板：{template}    待改名 {pending} 项，跳过 {skipped} 项，冲突 {conflicts} 项",
                template=i18n.tr_template(plan.template),
                pending=len(plan.pending),
                skipped=len(plan.items) - len(plan.pending) - len(plan.blocked),
                conflicts=len(plan.blocked),
            )
        )
        info.setStyleSheet("color:#8b909a;")
        info.setWordWrap(True)
        layout.addWidget(info)

        table = QTableWidget(len(plan.items), 3)
        table.setHorizontalHeaderLabels(["状态", "原文件名", "新文件名"])
        table.verticalHeader().setVisible(False)
        table.setAlternatingRowColors(True)
        from PySide6.QtWidgets import QAbstractItemView

        table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        for row, item in enumerate(plan.items):
            if not item.ok:
                status = "冲突"
            elif item.changed:
                status = "改名"
            else:
                status = "不变"
            table.setItem(row, 0, QTableWidgetItem(i18n.tr_text(status)))
            table.setItem(row, 1, QTableWidgetItem(item.old_path.name))
            table.setItem(row, 2, QTableWidgetItem(
                item.new_path.name if item.ok else i18n.tr_text(item.reason)
            ))
        table.resizeColumnsToContents()
        layout.addWidget(table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("执行重命名")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
