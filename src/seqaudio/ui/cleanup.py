"""假无损清理与隔离区管理。

安全设计
--------
删除用户的无损母带是这个软件里风险最高的操作 —— 1.7GB 的 DFF 误删一次，
重新找资源可能要好几天。所以这里的原则是：

* 默认选项永远是**可还原**的（回收站 / 隔离区），彻底删除必须额外勾选确认；
* 确认框里把每个文件、大小、判定依据都列出来，不做"共 N 个文件"这种糊涂账；
* 彻底删除按钮的文案带上数量，让用户在按下去之前就知道后果是什么。
"""

from __future__ import annotations

import logging
import os
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from ..core.model import Track
from ..core.quarantine import QuarantineStore, human_size
from ..core.authenticity import VERDICT_COLORS
from . import i18n, theme
from .widgets import Card

log = logging.getLogger(__name__)

MODE_RECYCLE = "recycle"
MODE_QUARANTINE = "quarantine"
MODE_DELETE = "delete"


def _make_table(headers: list[str], widths: list[int]) -> QTableWidget:
    """建一个统一的只读多选表格（两个对话框共用）。

    几条设置各有明确的理由：

    * ``SelectRows`` + ``ExtendedSelection``：整行选中，支持 Ctrl/Shift 多选 —— 清理与还原天然是批量操作，逐单元格选没有意义；
    * ``NoEditTriggers``：双击不该变成编辑。清理文件时误改成一个不存在的名字，比不能编辑危险得多；
    * ``NoFocus``：表格不抢键盘焦点，让对话框的默认按钮（回车）始终有效；
    * ``setHorizontalScrollBarPolicy(AlwaysOff)``：列宽总和略小于窗口时 Qt 仍会冒出横向滚动条，很难看，直接关掉；
    * ``setHighlightSections(False)``：点表头时不要高亮整列 —— 这个表不支持按列排序，高亮会让人以为点了有用；
    * ``setShowGrid(False)`` + 交替行色：现代观感，网格线在这种「清单」式表格里是噪声。

    最后一列 ``setStretchLastSection(True)``：
    两处调用里最后一列都是「原路径」，长度不定，让它吃掉剩余宽度。
    """
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.setShowGrid(False)
    table.setAlternatingRowColors(True)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setSelectionMode(QAbstractItemView.ExtendedSelection)
    table.setWordWrap(False)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setFocusPolicy(Qt.NoFocus)
    table.verticalHeader().setDefaultSectionSize(28)
    for index, width in enumerate(widths):
        table.setColumnWidth(index, width)
    table.horizontalHeader().setStretchLastSection(True)
    # 列宽总和略小于窗口时也会冒出横向滚动条，直接关掉更干净
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    table.horizontalHeader().setHighlightSections(False)
    return table


class CleanupDialog(QDialog):
    """清理确认：列出文件 + 选择处理方式。"""

    def __init__(self, tracks: list[Track], parent=None):
        """建清理确认窗（列出待清理文件 + 三种处理方式）。

        三种方式按「危险度递增」排列：进回收站 → 移入隔离区 → 彻底删除。默认选中最安全的回收站，且「彻底删除」需要额外勾一个确认框 —— 这是分级防护：单选按钮之间的切换是很容易误触的，而彻底删除是不可逆的。

        ``total_bytes`` 只累加 ``t.path.exists()`` 的：待清理列表可能是在几分钟前扫描出来的，期间用户或别的程序可能已经删掉了一部分。不对存在性做检查，``stat()`` 会抛 ``FileNotFoundError``，整个对话框打不开。

        结尾 ``_refresh_buttons()``：按钮的文案、样式、可用性都由当前模式推导，构造完必须先算一次，否则初始状态下「开始清理」的样式是空的。
        """
        super().__init__(parent)
        self.tracks = tracks
        self.mode = MODE_RECYCLE
        self.setWindowTitle("清理假无损")
        self.resize(820, 640)
        self.setMinimumSize(720, 560)

        total_bytes = sum(t.path.stat().st_size for t in tracks if t.path.exists())
        fake = sum(1 for t in tracks if t.authenticity and t.authenticity.verdict == "假无损")
        suspect = len(tracks) - fake

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        title = QLabel(
            i18n.tr_format(
                "待清理 {count} 个文件，合计 {size}",
                count=len(tracks),
                size=human_size(total_bytes),
            )
        )
        title.setObjectName("sectionTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            i18n.tr_format(
                "其中确认假无损 {fake} 个，疑似假无损 / 升频 {suspect} 个。"
                "建议先用频谱确认再删除 —— 双击任意一行可查看频谱。",
                fake=fake,
                suspect=suspect,
            )
        )
        subtitle.setObjectName("hint")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        self.table = _make_table(["文件名", "判定", "格式", "大小", "判定依据"],
                                 [266, 92, 64, 74, 190])
        self.table.setRowCount(len(tracks))
        for row, track in enumerate(tracks):
            auth = track.authenticity
            items = [
                QTableWidgetItem(track.path.name),
                QTableWidgetItem(i18n.tr_verdict(auth.verdict) if auth else ""),
                QTableWidgetItem(track.info.fmt),
                QTableWidgetItem(human_size(track.path.stat().st_size)
                                 if track.path.exists() else "-"),
                QTableWidgetItem(i18n.tr_text(auth.detail_text) if auth else ""),
            ]
            items[1].setForeground(_color(VERDICT_COLORS.get(auth.verdict if auth else "", theme.FG_MUTE)))
            for column, item in enumerate(items):
                self.table.setItem(row, column, item)
        self.table.doubleClicked.connect(self._show_spectrum)
        layout.addWidget(self.table, 1)

        # ---- 处理方式 ----
        mode_card = Card("处理方式", "", theme.ACCENT)
        self.radio_recycle = QRadioButton("移入回收站（推荐）—— 可在资源管理器「回收站」中还原")
        self.radio_quarantine = QRadioButton("移入软件隔离区 —— 可在「隔离区」窗口里一键还原")
        self.radio_delete = QRadioButton("彻底删除 —— 不经过回收站，无法恢复")
        self.radio_recycle.setChecked(True)
        for radio in (self.radio_recycle, self.radio_quarantine, self.radio_delete):
            radio.setCursor(Qt.PointingHandCursor)
            mode_card.add_widget(radio)
            radio.toggled.connect(self._on_mode_changed)

        hint = QLabel("同名的 .lrc / .cue 会跟随音频一起处理，避免留下孤儿文件。")
        hint.setObjectName("hint")
        mode_card.add_widget(hint)
        layout.addWidget(mode_card)

        # ---- 危险操作确认 ----
        self.confirm_check = QCheckBox("我确认这些文件确实不需要了，并且理解彻底删除无法恢复")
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
        self.btn_ok = buttons.addButton("开始清理", QDialogButtonBox.AcceptRole)
        self.btn_ok.setCursor(Qt.PointingHandCursor)
        self.btn_ok.setObjectName("primary")
        cancel = buttons.addButton("取消", QDialogButtonBox.RejectRole)
        cancel.setObjectName("ghost")
        cancel.setCursor(Qt.PointingHandCursor)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._refresh_buttons()

    # ------------------------------------------------------------

    def _on_mode_changed(self) -> None:
        """处理方式切换：更新模式、显隐确认框、刷新按钮。

        **切回非彻底删除时清空确认勾选**（``setChecked(False)``）：用户勾了「我知道不可恢复」→ 切到回收站 → 再切回彻底删除，如果不重置，第二次进来时确认框已经勾好、按钮直接可用 —— 「我刚才确认过了」变成了对下一次操作的默认授权，这是分级防护的漏洞。

        三个 ``if/elif/else`` 而不是读 ``radio`` 组的值：这里只在有变化时被调用，逐项判断比维护一张「信号 → 模式」映射表更直白。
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

    def _refresh_buttons(self) -> None:
        """按当前模式刷新主按钮（文案 / 样式 / 可用性）与警告条。

        **改完 ``objectName`` 必须 ``unpolish`` + ``polish``**：
        QSS 是按控件当时匹配到的选择器算出的静态样式缓存，换 ``objectName`` 之后 Qt 不会自动重算 —— 表现是「按钮从 primary 变成 dangerSolid 了但颜色没变」。这一对调用是 Qt 里改 objectName 后重刷样式的标准做法，两处缺一处都会失效。

        按钮文案在两种模式下完全不同（「开始清理」vs「彻底删除 N 个文件」）而不是只换颜色：危险操作的按钮必须**用文字**说清后果，只靠红色暗示不够 —— 色盲用户和习惯快速点击的人都可能忽略。

        ``btn_ok.setEnabled(not dangerous or self.confirm_check.isChecked())``：彻底删除模式下，未勾选确认就不允许点。这是最后一道防线，不依赖用户读警告条。
        """
        dangerous = self.mode == MODE_DELETE
        self.btn_ok.setText(
            i18n.tr_format("彻底删除 {count} 个文件", count=len(self.tracks))
            if dangerous else i18n.tr_text("开始清理")
        )
        self.btn_ok.setObjectName("dangerSolid" if dangerous else "primary")
        # 切换 objectName 后必须重新应用样式，否则 QSS 不会重算
        self.btn_ok.style().unpolish(self.btn_ok)
        self.btn_ok.style().polish(self.btn_ok)
        self.warning.setVisible(dangerous)
        if dangerous:
            self.warning.setText(
                i18n.tr_format(
                    "⚠ 这些文件将直接从磁盘移除，不进入回收站，也无法通过回收站还原。"
                    "共 {count} 个文件。",
                    count=len(self.tracks),
                )
            )
        self.btn_ok.setEnabled(not dangerous or self.confirm_check.isChecked())

    def _show_spectrum(self) -> None:
        """对选中行里**第一个**文件打开频谱图。

        只取第一个（``rows[0]``）：频谱窗口画的是单个音频文件，多选时打开多个窗口会把屏幕铺满。用户想看第二个，取消多选、单选它即可。

        ``sorted({...})`` 去重再取最小：``selectedIndexes()`` 对「整行多选」会返回该行每一列的索引，不去重的话 ``rows`` 里同一个行号出现 N 次（N = 列数）。

        ``from .spectrum import open_spectrum`` 局部导入：频谱模块会拉起 numpy 与 FFT 相关依赖，而多数用户从不点这个按钮 —— 没必要让「打开清理对话框」就付出加载成本。
        """
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        if not rows:
            return
        from .spectrum import open_spectrum

        open_spectrum(self.tracks[rows[0]], self)


class QuarantineDialog(QDialog):
    """隔离区管理：还原 / 彻底删除。"""

    def __init__(self, store: Optional[QuarantineStore] = None, parent=None):
        """建隔离区管理窗。

        ``store`` 默认现造一个 ``QuarantineStore()``：传参是为测试注入（指向临时目录），正常使用时走进默认的「软件数据目录 / quarantine」。

        ``hint`` 那段话说清了整个交互模型：「还原会回到原路径；若原位置已被占用，会另存为『文件名 (已恢复)』」。这句文案不是装饰 —— 它是用户在点「还原」之前唯一能知道「我的文件会变成什么名字」的地方，而那个行为（绝不覆盖）在代码里是刻意设计的。
        """
        super().__init__(parent)
        self.store = store or QuarantineStore()
        self.setWindowTitle("隔离区")
        self.resize(860, 580)
        self.setMinimumSize(720, 480)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 14)
        layout.setSpacing(10)

        self.title = QLabel("隔离区")
        self.title.setObjectName("sectionTitle")
        layout.addWidget(self.title)

        hint = QLabel("被隔离的文件保存在软件数据目录下，还原时会回到原路径；"
                      "若原位置已被占用，会另存为「文件名 (已恢复)」。")
        hint.setObjectName("hint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.table = _make_table(["文件名", "判定", "大小", "隔离时间", "原路径"],
                                 [210, 90, 76, 124, 280])
        layout.addWidget(self.table, 1)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_restore = QPushButton("还原选中")
        self.btn_restore.setObjectName("primary")
        self.btn_restore.clicked.connect(self.restore_selected)
        self.btn_purge = QPushButton("彻底删除选中")
        self.btn_purge.setObjectName("danger")
        self.btn_purge.clicked.connect(self.purge_selected)
        self.btn_open = QPushButton("打开隔离区目录")
        self.btn_open.setObjectName("ghost")
        self.btn_open.clicked.connect(self.open_folder)
        for button in (self.btn_restore, self.btn_purge, self.btn_open):
            button.setCursor(Qt.PointingHandCursor)
            button.setFixedHeight(34)
        row.addWidget(self.btn_restore)
        row.addWidget(self.btn_purge)
        row.addWidget(self.btn_open)
        row.addStretch(1)
        close = QPushButton("关闭")
        close.setObjectName("ghost")
        close.setCursor(Qt.PointingHandCursor)
        close.setFixedHeight(34)
        close.clicked.connect(self.accept)
        row.addWidget(close)
        layout.addLayout(row)

        self._entries = []
        self.reload()

    # ------------------------------------------------------------

    def reload(self) -> None:
        """重新读 manifest 并重绘整表。

        **每次全量重读而不是增量**：隔离区的变更来源不止本对话框（批量清理、别的实例、用户手动改 manifest），增量更新几乎必然与实际不符。条目数量级在几百，重建成本可忽略。

        两列单独上色：判定列按 ``VERDICT_COLORS`` 着色（假无损/疑似升频各有颜色，这是用户扫视时最快的判据），原路径列压成 ``FG_MUTE``（它是参考信息，不该和文件名抢注意力）。

        标题在空/非空两态给不同文案（「隔离区 · 空」vs「隔离区 · N 个文件 · 占用 X」）：空态下说「占用 0 B」不如直接说「空」。

        ``has_entries`` 只控制两个按钮 —— 它们是全局操作（还原/清空全部），不需要选中行；针对单条的操作另有入口。
        """
        self._entries = self.store.entries()
        self.table.setRowCount(len(self._entries))
        for row, entry in enumerate(self._entries):
            values = [
                os.path.basename(entry.stored),
                i18n.tr_verdict(entry.verdict) if entry.verdict else "-",
                entry.size_text,
                entry.moved_at,
                entry.original,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 1:
                    item.setForeground(_color(VERDICT_COLORS.get(entry.verdict, theme.FG_MUTE)))
                if column == 4:
                    item.setForeground(_color(theme.FG_MUTE))
                self.table.setItem(row, column, item)

        total = sum(e.size for e in self._entries)
        self.title.setText(
            i18n.tr_format(
                "隔离区 · {count} 个文件 · 占用 {size}",
                count=len(self._entries),
                size=human_size(total),
            )
            if self._entries else i18n.tr_text("隔离区 · 空")
        )
        has_entries = bool(self._entries)
        self.btn_restore.setEnabled(has_entries)
        self.btn_purge.setEnabled(has_entries)

    def _selected_entries(self):
        """取当前选中的记录（按行号去重、过滤越界）。

        ``{index.row() for index in selectedIndexes()}`` 先集合去重：整行多选时每个单元格都会报一次，不去重会把同一条记录处理 N 次（表现为「还原了 5 个文件」但实际只有 1 个）。

        ``0 <= r < len(self._entries)`` 再夹一次范围：表格行数与 ``_entries`` 通过 ``reload`` 同步，但若两次刷新之间有条目被外部改动，行号可能已经越界。
        """
        rows = sorted({index.row() for index in self.table.selectedIndexes()})
        return [self._entries[r] for r in rows if 0 <= r < len(self._entries)]

    def restore_selected(self) -> None:
        """批量还原选中的记录。

        **逐条处理、各自成败，不因一条失败而中断**：隔离区里的文件可能被用户手动删掉过，也可能原目录已不可写。一条失败不影响其他 —— 这正是批量操作该有的语义。

        失败只 ``log.warning`` 而结果只报总数（「成功 3 / 5」）：逐条弹窗会让恢复 20 个文件变成点 20 次确定。细节留在日志里，需要时再查。

        结束后 ``reload()``：还原把 ``purged`` 置真，这些记录不该再出现在列表里。
        """
        entries = self._selected_entries()
        if not entries:
            return
        ok = 0
        for entry in entries:
            success, message = self.store.restore(entry)
            if success:
                ok += 1
            else:
                log.warning("还原失败 %s：%s", entry.original, message)
        QMessageBox.information(
            self,
            i18n.tr_text("还原完成"),
            i18n.tr_format(
                "成功还原 {ok} / {total} 个文件。", ok=ok, total=len(entries)
            ),
        )
        self.reload()

    def purge_selected(self) -> None:
        """从隔离区永久删除选中的记录（二次确认）。

        注释里那句「隔离区里已经删过一次了，但这里仍是不可恢复操作」点明了为什么要再确认：用户的心里模型是「隔离区的文件还能拿回来」，从这里彻底删除打破了那个预期。
        默认按钮设成 ``No``（第三个参数）：回车键不该执行破坏性操作。

        ``sum(1 for entry in entries if self.store.purge(entry)[0])``：用生成器求和统计成功数，失败的不计入 —— 报「已永久删除 5 个」而实际只删了 3 个会让人以为已经清理干净了。
        """
        entries = self._selected_entries()
        if not entries:
            return
        # 隔离区里已经"删过一次"了，但这里仍是不可恢复操作，必须二次确认
        reply = QMessageBox.warning(
            self,
            i18n.tr_text("彻底删除"),
            i18n.tr_format(
                "将从隔离区永久删除 {count} 个文件，无法恢复。\n\n继续？",
                count=len(entries),
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        ok = sum(1 for entry in entries if self.store.purge(entry)[0])
        QMessageBox.information(
            self,
            i18n.tr_text("完成"),
            i18n.tr_format("已永久删除 {ok} 个文件。", ok=ok),
        )
        self.reload()

    def open_folder(self) -> None:
        """在资源管理器里打开隔离区目录。

        失败时**弹窗**（与 ``AboutDialog._open_log_dir`` 的静默失败不同）：这里的失败有具体信息量（目录不存在说明隔离区是空的），而用户点这个按钮的意图就是「我要去看看那些文件」，什么都没发生会让他以为按钮坏了。
        """
        try:
            os.startfile(str(self.store.root))  # type: ignore[attr-defined]
        except OSError as exc:
            QMessageBox.warning(self, i18n.tr_text("无法打开"), str(exc))


def _color(hex_value: str):
    """把 ``#RRGGBB`` 字符串转成 ``QColor``（局部导入）。

    ``from PySide6.QtGui import QColor`` 放在函数内：本模块只有两三处需要它，而 ``QColor`` 会连带加载 ``QtGui`` 里的绘制相关符号。放在模块顶部对启动时间没有可测影响，但局部导入让「这个模块主要负责控件装配、绘制是附带的」这件事在代码里更明显。
    """
    from PySide6.QtGui import QColor

    return QColor(hex_value)
