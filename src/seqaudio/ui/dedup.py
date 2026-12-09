"""一键去重的分组审查对话框。

为什么是这个布局
----------------
去重是「发现 + 归组 + **由人决定**」，所以界面的第一要务不是"一键清空"，而是
让用户在三秒内看懂三件事：哪些组、每组为什么被判为重复、我要处理哪几个。
因此左树只放「档 + 项数 + 可释放」，右表放能支撑判断的横向证据（档位/置信度/
判定依据/规格/标签完整度/路径/修改时间），危险操作放在最下方且默认最保守。

安全设计（与 ``CleanupDialog`` 同一套语义，不另造一套）
-----------------------------------------------------
* 默认方式永远是**可还原**的（回收站 → 隔离区 → 彻底删除）；
* 彻底删除必须额外勾选确认，按钮同时换 ``dangerSolid`` 样式 + 文案带数量；
* 「每组至少保留 1 个」在 UI 层表现为按钮禁用并说明原因，真正的拒绝在
  ``core.dedup.validate_selection``（UI 只是提前反馈，不是唯一防线）；
* D3 组默认不勾选、D4 组默认不出现：弱判据必须用户主动打开/勾选。

性能取舍
--------
组内表格按需渲染（选中哪个组才填那个组的行）。一组 50 个副本时若在构造期
全部填好，光 ``QTableWidgetItem`` 就要建 650 个，切换组会明显卡顿（AC-13 要求
≤ 300 ms）。这里改成「只渲染当前组」，切组成本与组规模无关。
"""

from __future__ import annotations

import logging
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.dedup import (
    TIER_D1,
    TIER_D2,
    TIER_D3,
    TIER_D4,
    DedupGroup,
    DedupItem,
    DedupResult,
    validate_selection,
)
from ..core.quarantine import human_size
from . import i18n, theme
from .cleanup import MODE_DELETE, MODE_QUARANTINE, MODE_RECYCLE, _make_table
from .widgets import Card

log = logging.getLogger(__name__)

#: 档位 → 颜色（与设计 §8.1 一致：D1 最刺眼、D4 最淡）
TIER_COLORS: dict[str, str] = {
    TIER_D1: theme.BAD,
    TIER_D2: theme.WARN,
    TIER_D3: theme.FG_MUTE,
    TIER_D4: theme.FG_DIM,
}

#: 档位 → i18n key
TIER_KEYS: dict[str, str] = {
    TIER_D1: "dedup_tier_d1",
    TIER_D2: "dedup_tier_d2",
    TIER_D3: "dedup_tier_d3",
    TIER_D4: "dedup_tier_d4",
}

#: 对比表列宽。13 列里前两列是操作列，其余是证据列。
#:
#: 这里存的是 i18n **键**而不是译文：模块级常量在 import 时就求值，若直接存
#: ``i18n.tr(...)`` 的结果，用户在设置里切换语言后表头会停留在启动时的语言
#: （对话框每次都新建，但常量不会重新求值）。
TABLE_HEADER_KEYS: tuple[str, ...] = (
    "dedup_col_process",
    "dedup_col_keep",
    "dedup_col_name",
    "dedup_col_tier",
    "dedup_col_evidence",
    "dedup_col_conf",
    "dedup_col_format",
    "dedup_col_spec",
    "dedup_col_size",
    "dedup_col_duration",
    "dedup_col_tags",
    "dedup_col_path",
    "dedup_col_mtime",
)
TABLE_WIDTHS: tuple[int, ...] = (
    46, 46, 200, 52, 210, 62, 62, 92, 78, 62, 82, 240, 132,
)

#: 列索引常量，避免裸数字
COL_SELECT = 0
COL_KEEP = 1
COL_NAME = 2
COL_TIER = 3
COL_EVIDENCE = 4
COL_CONF = 5
COL_FMT = 6
COL_SPEC = 7
COL_SIZE = 8
COL_DURATION = 9
COL_TAGS = 10
COL_PATH = 11
COL_MTIME = 12


def tier_label(tier: str) -> str:
    """档位显示名（走 i18n，缺词条时回退中文）。"""
    key = TIER_KEYS.get(tier)
    return i18n.tr(key) if key else tier


def _color(hex_value: str) -> QColor:
    """把十六进制色串包成 ``QColor``（``setForeground`` 需要 QColor 而不是字符串）。"""
    return QColor(hex_value)


def _mtime_text(item: DedupItem) -> str:
    """把文件修改时间格式化成本地时间字符串；``stat`` 失败给破折号。

    函数内 ``import time``：本模块在纯逻辑测试里也会被 import，而这两个函数
    只在真实对话框上用到，模块级导入无谓地拉长 import 链。

    返回破折号而不是空串：表格里空单元格看起来像「还没加载完」，破折号明确
    表达「这个信息拿不到」。
    """
    try:
        import time as _time

        return _time.strftime("%Y-%m-%d %H:%M", _time.localtime(item.path.stat().st_mtime))
    except OSError:
        return "—"


#: core 返回的错误文案 → (i18n 键, 组号正则)。
#:
#: 为什么不改 core 直接返回结构化错误：``validate_selection`` 是设计文档写死的
#: ``-> list[str]`` 契约，且 core 层不能依赖 i18n（那会把 UI 语言塞进判定层，
#: 脚本化调用也会拿到译文）。折中做法是在这里做一次「已知文案 → 词条」映射：
#: 匹配不到就原样显示（宁可露出中文，也不能吞掉一条安全警告）。
_ERROR_PATTERNS: tuple[tuple[str, str], ...] = (
    ("必须至少保留一个文件", "dedup_err_keep_one"),
    ("没有指定保留项", "dedup_err_no_keeper"),
    ("保留项不能被处理", "dedup_err_keeper_selected"),
    ("同一文件的重复条目", "dedup_err_duplicate_entry"),
)


def localize_errors(errors: list[str]) -> list[str]:
    """把 ``validate_selection`` 的中文错误文案换成当前语言的文案。"""
    import re as _re

    localized: list[str] = []
    for error in errors:
        for marker, key in _ERROR_PATTERNS:
            if marker not in error:
                continue
            match = _re.search(r"\d+", error)
            gid = int(match.group()) if match else 0
            localized.append(i18n.tr_format(key, gid=gid))
            break
        else:
            localized.append(error)
    return localized


class DedupDialog(QDialog):
    """去重结果审查：左树分组 + 右表组内对比 + 下方清理方式。

    ``exec()`` 返回 ``Accepted`` 时，调用方需读 ``groups``（已按用户勾选/保留
    状态修改后的同一批对象）与 ``mode``。
    """

    def __init__(self, result: DedupResult, settings=None, parent=None):
        """建去重确认对话框：过滤分组、搭界面、填树。

        ``include_suspect`` 的二次过滤是给后端兜底的：``core`` 层在配置为假时本不该
        返回 D4 组，但「不该」不等于「不会」（配置热改、旧缓存），UI 再挡一次
        比让用户看到本应隐藏的低置信组好。

        ``exec()`` 返回 ``Accepted`` 后调用方读的是**同一批** ``DedupGroup`` 对象 —— 
        本对话框全程原地改 ``item.selected`` / ``item.keep``，不复制，这样
        「用户在界面上勾了什么」不需要再通过一层映射传回。
        """
        super().__init__(parent)
        self.result = result
        self.settings = settings
        self.mode = MODE_RECYCLE
        self.confirmed = False
        self._row_items: list[DedupItem] = []

        include_suspect = bool(getattr(settings, "dedup_include_suspect", False))
        # D4 组只在用户显式开启时出现；这里再兜一层，防止后端把所有档都返回
        self.groups: list[DedupGroup] = [
            group for group in result.groups
            if include_suspect or group.tier != TIER_D4
        ]

        self.setWindowTitle(self._window_title())
        self.resize(1180, 720)
        self.setMinimumSize(940, 600)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        self.title = QLabel(self._window_title())
        self.title.setObjectName("sectionTitle")
        layout.addWidget(self.title)

        hint = QLabel(i18n.tr("dedup_hint"))
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        # 降级 / 未完成提示：这两件事必须显式写出来，不能静默
        self.warn_label = QLabel("")
        self.warn_label.setWordWrap(True)
        self.warn_label.setStyleSheet(f"color:{theme.WARN}; font-weight:600;")
        self.warn_label.setVisible(False)
        layout.addWidget(self.warn_label)
        warnings: list[str] = []
        if result.ffmpeg_missing:
            warnings.append(i18n.tr("dedup_fallback_meta_only"))
        if result.cancelled:
            warnings.append(i18n.tr("dedup_cancelled"))
        if warnings:
            self.warn_label.setText(" · ".join(warnings))
            self.warn_label.setVisible(True)

        # ---- 主体：左树 + 右表 ----
        body = QHBoxLayout()
        body.setSpacing(12)

        left = Card(i18n.tr("dedup_groups"), "", theme.CYAN)
        left.setFixedWidth(320)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(6)
        self.btn_filter_all = QPushButton(i18n.tr("dedup_filter_all"))
        self.btn_filter_strong = QPushButton(i18n.tr("dedup_filter_strong"))
        for button in (self.btn_filter_all, self.btn_filter_strong):
            button.setCheckable(True)
            button.setObjectName("ghost")
            button.setFixedHeight(28)
            button.setCursor(Qt.PointingHandCursor)
            filter_row.addWidget(button)
        self.btn_filter_all.setChecked(True)
        self.btn_filter_all.clicked.connect(lambda: self._set_filter(False))
        self.btn_filter_strong.clicked.connect(lambda: self._set_filter(True))
        left.add_layout(filter_row)

        self.tree = QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels([i18n.tr("dedup_col_group"), i18n.tr("dedup_col_reclaim")])
        self.tree.setRootIsDecorated(False)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        self.tree.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.tree.header().setSectionResizeMode(0, QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.tree.currentItemChanged.connect(self._on_group_changed)
        left.add_widget(self.tree)
        body.addWidget(left, 0)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(8)
        self.table = _make_table(
            [i18n.tr(key) for key in TABLE_HEADER_KEYS], list(TABLE_WIDTHS)
        )
        self.table.setColumnWidth(COL_SELECT, TABLE_WIDTHS[COL_SELECT])
        self.table.cellClicked.connect(self._on_cell_clicked)
        self.table.cellDoubleClicked.connect(self._on_cell_double_clicked)
        right_layout.addWidget(self.table, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_audition = QPushButton(i18n.tr("dedup_audition"))
        self.btn_locate = QPushButton(i18n.tr("dedup_locate"))
        self.btn_spectrum = QPushButton(i18n.tr("dedup_spectrum"))
        self.btn_keep = QPushButton(i18n.tr("dedup_set_keep"))
        self.btn_keep_all = QPushButton(i18n.tr("dedup_keep_all"))
        self.btn_select_strong = QPushButton(i18n.tr("dedup_select_strong"))
        self.btn_clear_checks = QPushButton(i18n.tr("dedup_clear_checks"))
        for button in (
            self.btn_audition, self.btn_locate, self.btn_spectrum,
            self.btn_keep, self.btn_keep_all, self.btn_select_strong, self.btn_clear_checks,
        ):
            button.setObjectName("ghost")
            button.setFixedHeight(30)
            button.setCursor(Qt.PointingHandCursor)
            actions.addWidget(button)
        actions.addStretch(1)
        self.btn_audition.clicked.connect(self._on_audition)
        self.btn_locate.clicked.connect(self._on_locate)
        self.btn_spectrum.clicked.connect(self._on_spectrum)
        self.btn_keep.clicked.connect(self._on_set_keep)
        self.btn_keep_all.clicked.connect(self._on_keep_all)
        self.btn_select_strong.clicked.connect(self._on_select_all_strong)
        self.btn_clear_checks.clicked.connect(self._on_clear_checks)
        right_layout.addLayout(actions)
        body.addWidget(right, 1)
        layout.addLayout(body, 1)

        # ---- 处理方式（照抄 CleanupDialog 的三选一 + 确认勾选）----
        mode_card = Card(i18n.tr("dedup_mode_title"), "", theme.ACCENT)
        self.radio_recycle = QRadioButton(i18n.tr("dedup_mode_recycle"))
        self.radio_quarantine = QRadioButton(i18n.tr("dedup_mode_quarantine"))
        self.radio_delete = QRadioButton(i18n.tr("dedup_mode_delete"))
        self.radio_recycle.setChecked(True)
        for radio in (self.radio_recycle, self.radio_quarantine, self.radio_delete):
            radio.setCursor(Qt.PointingHandCursor)
            mode_card.add_widget(radio)
            radio.toggled.connect(self._on_mode_changed)
        companion = QLabel(i18n.tr("dedup_companion_hint"))
        companion.setObjectName("hint")
        companion.setWordWrap(True)
        mode_card.add_widget(companion)
        layout.addWidget(mode_card)

        self.confirm_check = QCheckBox(i18n.tr("dedup_confirm_delete"))
        self.confirm_check.setCursor(Qt.PointingHandCursor)
        self.confirm_check.setVisible(False)
        self.confirm_check.toggled.connect(self._refresh_buttons)
        layout.addWidget(self.confirm_check)

        self.warning = QLabel("")
        self.warning.setWordWrap(True)
        self.warning.setStyleSheet(f"color:{theme.BAD}; font-weight:600;")
        self.warning.setVisible(False)
        layout.addWidget(self.warning)

        buttons = QDialogButtonBox()
        self.btn_ok = buttons.addButton(i18n.tr("dedup_execute"), QDialogButtonBox.AcceptRole)
        self.btn_ok.setCursor(Qt.PointingHandCursor)
        self.btn_ok.setObjectName("primary")
        cancel = buttons.addButton(i18n.tr("msg_cancel"), QDialogButtonBox.RejectRole)
        cancel.setObjectName("ghost")
        cancel.setCursor(Qt.PointingHandCursor)
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._populate_tree()
        self._refresh_buttons()

    # ------------------------------------------------------------ 标题与树

    def _window_title(self) -> str:
        """按组数、可释放空间与「是否扫描未完成」拼标题。

        用 ``getattr(self, "groups", getattr(self.result, ...))`` 三级兜底：这个
        方法在 ``__init__`` 里就被调用，此时 ``self.groups`` 可能还没赋值。

        取消过扫描时追加「扫描未完成」——用户扫了三分钟点停止，标题必须告诉他
        「这不是全部结果」，否则他会以为只剩这些重复。
        """
        title = i18n.tr_format(
            "一键去重 · 已发现 {count} 组 · 可释放 {size}",
            count=len(getattr(self, "groups", getattr(self.result, "groups", []))),
            size=human_size(getattr(self.result, "total_wasted", 0)),
        )
        if getattr(self.result, "cancelled", False):
            title += " · " + i18n.tr("dedup_cancelled")
        return title

    def _strong_only(self) -> bool:
        """当前是否只显示强证据组（D1/D2）。"""
        return bool(getattr(self, "btn_filter_strong", None) and self.btn_filter_strong.isChecked())

    def _set_filter(self, strong_only: bool) -> None:
        """切换「只看高置信」并重建左树。

        两个按钮的 ``setChecked`` 互斥设置：它们是普通按钮不是互斥组，不手动
        互斥会出现两个同时按下的状态。
        """
        self.btn_filter_strong.setChecked(strong_only)
        self.btn_filter_all.setChecked(not strong_only)
        self._populate_tree()

    def _populate_tree(self) -> None:
        """重建左树。保留当前选中组（若仍可见），避免筛选后跳回第一组。"""
        current_gid = None
        item = self.tree.currentItem()
        if item is not None:
            current_gid = item.data(0, Qt.UserRole)
        self.tree.clear()
        target: Optional[QTreeWidgetItem] = None
        for group in self.groups:
            if self._strong_only() and not group.is_strong:
                continue
            node = QTreeWidgetItem(
                [
                    i18n.tr_format(
                        "组 {gid} · {tier} · {count} 项",
                        gid=group.gid,
                        tier=tier_label(group.tier),
                        count=len(group.items),
                    ),
                    human_size(group.wasted_bytes),
                ]
            )
            node.setData(0, Qt.UserRole, group.gid)
            node.setForeground(0, _color(TIER_COLORS.get(group.tier, theme.FG_MUTE)))
            node.setToolTip(0, group.detail)
            node.setToolTip(1, group.detail)
            self.tree.addTopLevelItem(node)
            if group.gid == current_gid:
                target = node
        if self.tree.topLevelItemCount():
            if target is None:
                target = self.tree.topLevelItem(0)
            self.tree.setCurrentItem(target)
        else:
            self.table.setRowCount(0)
            self._row_items = []

    def _current_group(self) -> Optional[DedupGroup]:
        """取左树当前选中项对应的 ``DedupGroup``；无选中返回 ``None``。

        用 ``data(0, Qt.UserRole)`` 存 ``gid`` 再线性查找：树项数量是组数（几十），
        线性查找比维护一张字典表更不容易出错。
        """
        item = self.tree.currentItem()
        if item is None:
            return None
        gid = item.data(0, Qt.UserRole)
        for group in self.groups:
            if group.gid == gid:
                return group
        return None

    def _on_group_changed(self, *_args) -> None:
        """左树选择变化：重渲染右侧表格并刷新按钮状态。

        两个动作必须一起做 —— 只渲染表格会让「执行清理」按钮统计的仍是上一组
        的勾选数。
        """
        group = self._current_group()
        self._render_group(group)
        self._refresh_buttons()

    # ------------------------------------------------------------ 表格渲染

    def _render_group(self, group: Optional[DedupGroup]) -> None:
        """把一组的全部项渲染进右侧表格。

        ``_row_items`` 与表格行一一对应，是这个对话框里唯一的「行号 → 对象」
        映射表；勾选、设保留、试听都靠它。不维护这张表就只能从单元格文本反查，
        既不安全也不支持重名文件。
        """
        if group is None:
            self.table.setRowCount(0)
            self._row_items = []
            return
        items = list(group.items)
        self._row_items = items
        self.table.setRowCount(len(items))
        for row, item in enumerate(items):
            self._fill_row(row, item, group)

    def _fill_row(self, row: int, item: DedupItem, group: DedupGroup) -> None:
        """填一行：九列数值 + 三个视觉标记（档位色、保留色、居中）。

        三处约定：

        * 单元格不存在才创建，且 ``setFlags(Qt.ItemIsEnabled)`` —— 去掉可编辑与
          可选中标志，避免用户双击进入编辑态；
        * 档位列上色是 AC-15 ③ 的可见性要求：用户要一眼看出这行是 D1（完全相同）
          还是 D3/D4（弱证据），否则「默认勾选」的差异就成了黑箱；
        * 证据与路径过长，正文放不下，全部塞进 tooltip。
        """
        info = item.track.info
        tags = item.track.working
        values = {
            COL_SELECT: "☑" if item.selected else "☐",
            COL_KEEP: "●" if item.keep else "○",
            COL_NAME: item.path.name,
            COL_TIER: tier_label(item.tier),
            COL_EVIDENCE: item.evidence,
            COL_CONF: f"{item.confidence:.2f}",
            COL_FMT: item.fmt.lstrip(".").upper(),
            COL_SPEC: info.spec_text,
            COL_SIZE: human_size(item.size),
            COL_DURATION: info.duration_text,
            COL_TAGS: f"{tags.filled_ratio():.0%}",
            COL_PATH: str(item.path.parent),
            COL_MTIME: _mtime_text(item),
        }
        for column, text in values.items():
            cell = self.table.item(row, column)
            if cell is None:
                from PySide6.QtWidgets import QTableWidgetItem

                cell = QTableWidgetItem("")
                cell.setFlags(Qt.ItemIsEnabled)
                self.table.setItem(row, column, cell)
            cell.setText(str(text))
        # 档位列上色：一眼能看出"这一行是 D1 还是 D2"（AC-15 ③ 的可见性要求）
        self.table.item(row, COL_TIER).setForeground(
            _color(TIER_COLORS.get(item.tier, theme.FG_MUTE))
        )
        keep_color = _color(theme.OK if item.keep else theme.FG_DIM)
        self.table.item(row, COL_KEEP).setForeground(keep_color)
        for column in (COL_SELECT, COL_KEEP, COL_TIER, COL_CONF, COL_SIZE, COL_DURATION, COL_TAGS):
            cell = self.table.item(row, column)
            cell.setTextAlignment(Qt.AlignCenter)
        if item.evidence:
            self.table.item(row, COL_EVIDENCE).setToolTip(item.evidence)
        self.table.item(row, COL_NAME).setToolTip(str(item.path))

    def _row_of_item(self, row: int) -> Optional[DedupItem]:
        """行号 → ``DedupItem``；越界返回 ``None``。"""
        if 0 <= row < len(self._row_items):
            return self._row_items[row]
        return None

    def _selected_rows(self) -> list[int]:
        """当前选中行的去重升序列表（多选时 ``selectedIndexes`` 会给出每列一条）。"""
        return sorted({index.row() for index in self.table.selectedIndexes()})

    def _current_row_item(self) -> Optional[DedupItem]:
        """当前选中行对应的项（多选时取第一行）。"""
        rows = self._selected_rows()
        if rows:
            return self._row_of_item(rows[0])
        return None

    # ------------------------------------------------------------ 交互

    def _on_cell_clicked(self, row: int, column: int) -> None:
        """单元格单击：勾选列切换选中、保留列切换保留项。

        保留项不允许勾选 —— 这里**直接挡住**而不是事后在 ``validate_selection``
        里报错：用户已经点下去了再告诉他「不能这样」是更差的体验。
        挡住时仍刷一次按钮状态，让「执行清理」的计数与界面保持一致。
        """
        item = self._row_of_item(row)
        group = self._current_group()
        if item is None or group is None:
            return
        if column == COL_SELECT:
            # 保留项不允许勾选：这里直接挡住，比事后报错好得多
            if item.keep:
                self._refresh_buttons()
                return
            item.selected = not item.selected
            self._fill_row(row, item, group)
            self._refresh_buttons()
        elif column == COL_KEEP:
            self._on_item_keep(item)

    def _on_cell_double_clicked(self, row: int, column: int) -> None:
        """双击非勾选/保留列 → 打开频谱对比。

        排除那两列：双击本来就是它们唯一的切换手势，再叠一个打开窗口会让
        「双击勾选」变成「勾选并弹窗」。
        """
        if column in (COL_SELECT, COL_KEEP):
            return
        item = self._row_of_item(row)
        if item is not None:
            self._open_spectrum(item)

    def _on_item_keep(self, item: DedupItem) -> None:
        """组内「保留」单选：点哪一行，哪一行成为保留项，其余自动取消勾选。"""
        group = self._current_group()
        if group is None:
            return
        for member in group.items:
            member.keep = member is item
            if member.keep:
                member.selected = False
        self._render_group(group)
        self._refresh_tree_row(group)
        self._refresh_buttons()

    def _refresh_tree_row(self, group: DedupGroup) -> None:
        """可释放字节随勾选变化，树上的数字也要跟着更新。"""
        for index in range(self.tree.topLevelItemCount()):
            node = self.tree.topLevelItem(index)
            if node.data(0, Qt.UserRole) == group.gid:
                node.setText(1, human_size(group.reclaimable_bytes))
                return

    def _on_set_keep(self) -> None:
        """把当前选中行设为保留项（工具栏按钮与右键菜单共用）。"""
        item = self._current_row_item()
        if item is not None:
            self._on_item_keep(item)

    def _on_keep_all(self) -> None:
        """整组不解 —— 等价于取消本组处理。"""
        group = self._current_group()
        if group is None:
            return
        for member in group.items:
            member.selected = False
        self._render_group(group)
        self._refresh_tree_row(group)
        self._refresh_buttons()

    def _on_select_all_strong(self) -> None:
        """一键勾选所有 D1/D2 组的非保留项（PRD Q4 的折中方案）。"""
        for group in self.groups:
            if not group.is_strong:
                continue
            keeper = group.keep_item
            for member in group.items:
                member.selected = (member is not keeper)
            self._refresh_tree_row(group)
        group = self._current_group()
        if group is not None:
            self._render_group(group)
        self._refresh_buttons()

    def _on_clear_checks(self) -> None:
        """取消全部勾选（保留项不受影响）。

        遍历所有组而不是只清当前组：这个按钮的语义是「我全都不想删了」，
        只清当前组会让用户逐组点几十次。
        """
        for group in self.groups:
            for member in group.items:
                member.selected = False
            self._refresh_tree_row(group)
        group = self._current_group()
        if group is not None:
            self._render_group(group)
        self._refresh_buttons()

    def _on_audition(self) -> None:
        """试听当前行前 10 s。复用主窗口的播放通道，不新建解码器。"""
        item = self._current_row_item()
        if item is None:
            return
        bridge = getattr(self.parent(), "player_bridge", None)
        if bridge is None:
            QMessageBox.information(self, i18n.tr("dedup_audition"), i18n.tr("dedup_no_player"))
            return
        try:
            bridge.play_track(item.track, 0)
        except Exception as exc:  # noqa: BLE001 - 播放失败不该炸掉审查窗口
            log.warning("试听失败：%s", exc)
            QMessageBox.warning(self, i18n.tr("dedup_audition"), str(exc))

    def _on_locate(self) -> None:
        """在资源管理器中选中当前行对应的文件。

        路径来自用户扫描的目录，可能含引号、``&``、``|`` 等 cmd 元字符，
        因此必须走参数列表形式调用（见 :func:`paths.reveal_in_explorer`），
        不能拼字符串交给 ``os.system``。
        """
        item = self._current_row_item()
        if item is None:
            return
        from ..core import paths

        if not paths.reveal_in_explorer(item.path):
            QMessageBox.warning(self, i18n.tr("dedup_locate"), i18n.tr("dedup_locate_failed"))

    def _on_spectrum(self) -> None:
        """对当前选中行打开频谱窗口。"""
        item = self._current_row_item()
        if item is not None:
            self._open_spectrum(item)

    def _open_spectrum(self, item: DedupItem) -> None:
        """打开频谱对比窗口；解码失败只提示不崩。

        ``open_spectrum`` 依赖 ffmpeg 与真实解码：坏的或已删除的文件会抛。
        这里必须包住 —— 一个打不开的频谱不该让整个去重对话框退出，用户还有
        几十组待确认。
        """
        from .spectrum import open_spectrum

        try:
            open_spectrum(item.track, self)
        except Exception as exc:  # noqa: BLE001 - 频谱依赖解码，失败只提示
            log.warning("打开频谱失败：%s", exc)
            QMessageBox.warning(self, i18n.tr("dedup_spectrum"), str(exc))

    # ------------------------------------------------------------ 按钮状态

    def _on_mode_changed(self) -> None:
        """切换处理方式（回收站 / 隔离 / 彻底删除）。

        彻底删除额外要求勾选确认框，且切走时把确认框重置 —— 否则用户勾了
        「我确认彻底删除」再切回回收站，那个勾还留着，下次切回删除就直接生效。
        """
        if self.radio_delete.isChecked():
            self.mode = MODE_DELETE
        elif self.radio_quarantine.isChecked():
            self.mode = MODE_QUARANTINE
        else:
            self.mode = MODE_RECYCLE
        self.confirm_check.setVisible(self.mode == MODE_DELETE)
        if self.mode != MODE_DELETE:
            self.confirm_check.setChecked(False)
        self._refresh_buttons()

    def pending_paths(self) -> list:
        """待清理路径（按 path 小写去重，CUE 多分轨只算一次）。"""
        from ..core.dedup import selected_paths

        return selected_paths(self.groups)

    def _refresh_buttons(self) -> None:
        """按当前勾选与模式刷新主按钮文案、样式、警告条与可用性。

        ``unpolish`` + ``polish`` 是必需的：切换 ``objectName`` 后 QSS 不会自动
        重新匹配选择器，不重刷样式按钮会保持上一套配色（危险操作显示成普通蓝）。

        ``self.confirmed`` 在这里同步而不是在 ``accept()`` 里算：调用方读它判断
        「用户真的确认了要删」，与按钮可用性必须用同一套判据。
        """
        errors = localize_errors(validate_selection(self.groups))
        pending = self.pending_paths()
        dangerous = self.mode == MODE_DELETE
        self.btn_ok.setText(
            i18n.tr_format("彻底删除 {count} 个文件", count=len(pending))
            if dangerous else i18n.tr_format("执行清理（{count} 个文件）", count=len(pending))
        )
        self.btn_ok.setObjectName("dangerSolid" if dangerous else "primary")
        # 切换 objectName 后必须重新应用样式，否则 QSS 不会重算（照抄 CleanupDialog）
        self.btn_ok.style().unpolish(self.btn_ok)
        self.btn_ok.style().polish(self.btn_ok)

        if dangerous:
            self.warning.setText(
                i18n.tr_format(
                    "⚠ 这些文件将直接从磁盘移除，不进入回收站，也无法通过回收站还原。共 {count} 个文件。",
                    count=len(pending),
                )
            )
        elif errors:
            self.warning.setText(" · ".join(errors))
        else:
            self.warning.setText("")
        self.warning.setVisible(bool(errors) or dangerous)

        allowed = not errors and bool(pending)
        self.btn_ok.setEnabled(allowed and (not dangerous or self.confirm_check.isChecked()))
        self.confirmed = allowed

    def _on_accept(self) -> None:
        # 再校一次：用户在勾选后可能又点了"全部设为保留"，这里必须拦住
        """点「确定」：再校一遍勾选合法性，通过才 ``accept()``。

        重校不是冗余：用户可能先勾了一堆，再点「全部设为保留」，此时勾选列表
        与保留项的约束已被破坏。干燥地信 ``_refresh_buttons`` 里缓存的结果，
        就会把「保留项也被删掉」这种数据事故放出去。
        """
        errors = validate_selection(self.groups)
        if errors:
            QMessageBox.warning(self, i18n.tr("dedup"), " · ".join(errors))
            return
        if not self.pending_paths():
            QMessageBox.information(self, i18n.tr("dedup"), i18n.tr("dedup_nothing_selected"))
            return
        if self.mode == MODE_DELETE and not self.confirm_check.isChecked():
            return
        self.accept()
