"""播放列表管理对话框：保存当前列表、载入、重命名、删除、排序。

设计取舍
--------
不开三四个菜单项，而是一个两栏对话框：
左栏「已保存的列表」，右栏「选中列表的内容」，底部是载入动作。
用户点一次就能看清「我有哪些列表、里面是什么」，比逐级菜单少两次点击。
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core.playlists import PlaylistStore, clean_name
from . import i18n, theme
from .widgets import Card


class PlaylistDialog(QDialog):
    """``loadRequested(paths, append)``：把选中列表交给主窗口载入。"""

    loadRequested = Signal(list, bool)

    def __init__(
        self,
        store: PlaylistStore,
        current_paths: Iterable[str] = (),
        parent: Optional[QWidget] = None,
    ) -> None:
        """建播放列表管理窗。

        ``current_paths`` 是**当前正在播的列表**（主窗口传进来），这个对话框用它做两件事：底部提示里显示「当前列表 N 首」、以及「覆盖为当前列表 / 保存当前列表」时作为数据源。
        存成 ``list[str]`` 而不是 ``Path``：播放列表的落盘格式就是字符串路径，在这里统一成同一种类型，比较与写盘都不用反复转换。

        ``_build()`` 之后立刻 ``reload()``：构建阶段只搭骨架，填充数据全交给 ``reload`` —— 这样「保存/重命名/删除后刷新」走的是和首次打开完全相同的代码路径，不会出现「第一次打开有数据、操作后列表空了」这种只在一条路径上验证过的 bug。
        """
        super().__init__(parent)
        self.store = store
        self._current_paths = [str(p) for p in current_paths if str(p)]
        self.setWindowTitle(i18n.tr_text("播放列表"))
        self.resize(760, 480)
        self._build()
        self.reload()

    # ------------------------------------------------------------ 构建

    def _build(self) -> None:
        """搭两栏骨架（左：已保存列表；右：选中列表的内容）+ 底部动作。

        两栏等宽（各 ``addWidget(card, 1)``）而不是左窄右宽：左边要显示「名字 · 曲目数」，右边显示文件名，两者长度量级相近，按比例分配反而会让一边频繁截断。

        **双击右栏直接载入**（``itemDoubleClicked`` → ``_load(append=False)``）：这是列表控件的通用手势，用户不必每次都去找底部的「载入」按钮。
        左栏的 ``currentItemChanged`` 连到 ``_render_tracks`` —— 选中哪个列表，右栏就显示哪个列表的内容，不需要「查看」按钮。

        按钮分三级视觉权重：

        * ``btn_load`` 用 ``primary``（实心）—— 这是本对话框的主操作；
        * 其余用 ``ghost``（细描边）；
        * ``btn_delete`` 额外挂 ``danger`` 语义，让破坏性操作在排版上就能被认出。

        ``hint`` 标签放在两栏与底栏之间：它是状态说明（共几个列表、各几首），位置居中偏下，不会抢两栏的注意力，又始终可见。
        """
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 12)
        root.setSpacing(10)

        columns = QHBoxLayout()
        columns.setSpacing(10)

        # ---- 左：已保存列表 ----
        left_card = Card(i18n.tr_text("已保存的列表"), "", theme.CYAN)
        self.saved_list = QListWidget()
        self.saved_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.saved_list.currentItemChanged.connect(lambda *_: self._render_tracks())
        left_card.add_widget(self.saved_list)
        left_buttons = QHBoxLayout()
        left_buttons.setSpacing(6)
        self.btn_new = self._ghost(i18n.tr_text("保存当前列表…"), self._save_current_as)
        self.btn_overwrite = self._ghost(i18n.tr_text("覆盖为当前列表"), self._overwrite)
        left_buttons.addWidget(self.btn_new)
        left_buttons.addWidget(self.btn_overwrite)
        left_card.add_layout(left_buttons)
        columns.addWidget(left_card, 1)

        # ---- 右：列表内容 ----
        right_card = Card(i18n.tr_text("列表内容"), "", theme.PURPLE)
        self.track_list = QListWidget()
        self.track_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self.track_list.itemDoubleClicked.connect(lambda *_: self._load(append=False))
        right_card.add_widget(self.track_list)
        right_buttons = QHBoxLayout()
        right_buttons.setSpacing(6)
        self.btn_move_up = self._ghost(i18n.tr_text("上移"), lambda: self._move(-1))
        self.btn_move_down = self._ghost(i18n.tr_text("下移"), lambda: self._move(1))
        self.btn_remove = self._ghost(i18n.tr_text("从列表移除"), self._remove_track)
        for button in (self.btn_move_up, self.btn_move_down, self.btn_remove):
            right_buttons.addWidget(button)
        right_buttons.addStretch(1)
        right_card.add_layout(right_buttons)
        columns.addWidget(right_card, 1)
        root.addLayout(columns, 1)

        # ---- 底部 ----
        self.hint = QLabel("")
        self.hint.setObjectName("hint")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        self.btn_rename = self._ghost(i18n.tr_text("重命名…"), self._rename)
        self.btn_delete = self._ghost(i18n.tr_text("删除"), self._delete)
        self.btn_delete.setObjectName("danger")
        footer.addWidget(self.btn_rename)
        footer.addWidget(self.btn_delete)
        footer.addStretch(1)
        self.btn_append = self._ghost(i18n.tr_text("追加到当前列表"), lambda: self._load(append=True))
        self.btn_load = QPushButton(i18n.tr_text("载入到当前列表"))
        self.btn_load.setObjectName("primary")
        self.btn_load.setCursor(Qt.PointingHandCursor)
        self.btn_load.clicked.connect(lambda: self._load(append=False))
        self.btn_close = self._ghost(i18n.tr_text("关闭"), self.reject)
        footer.addWidget(self.btn_append)
        footer.addWidget(self.btn_load)
        footer.addWidget(self.btn_close)
        root.addLayout(footer)

    def _ghost(self, text: str, slot) -> QPushButton:
        """建一个统一的次要按钮（ghost 样式 + 手型光标 + 30 px 高）。

        集中成一个工厂方法的价值在于一致性：这个对话框有九个按钮，如果逐个手写样式，必然出现「有的 28 px 有的 32 px」「有的忘了设光标」。

        ``setMinimumHeight(30)`` 而不是固定高：字号随语言/DPI 变化时，固定高会把文字压扁，最小高能让它自己撑开。
        """
        button = QPushButton(text)
        button.setObjectName("ghost")
        button.setCursor(Qt.PointingHandCursor)
        button.setMinimumHeight(30)
        button.clicked.connect(slot)
        return button

    # ------------------------------------------------------------ 数据

    def reload(self) -> None:
        """重新读盘并保持选中项尽量不变。"""
        selected = self.selected_name()
        self.saved_list.clear()
        for playlist in self.store.all():
            item = QListWidgetItem(f"{playlist.name}  ·  {playlist.count}")
            item.setData(Qt.UserRole, playlist.name)
            item.setToolTip(f"{playlist.name}（{playlist.count} 首）")
            self.saved_list.addItem(item)
            if playlist.name == selected:
                self.saved_list.setCurrentItem(item)
        if self.saved_list.currentItem() is None and self.saved_list.count():
            self.saved_list.setCurrentRow(0)
        self._render_tracks()
        self._refresh_actions()

    def selected_name(self) -> str:
        """当前选中列表的名字；没选中时返回空串。

        返回空串而不是 ``None``：调用处全部是 ``if not name: return`` 的形式，空串和 ``None`` 都是假值，省掉类型分支。

        名字存在 ``Qt.UserRole`` 里而不是取 ``item.text()``：显示文本是 ``名字  ·  曲目数`` 这种拼接串，从里面反向切出名字要处理分隔符出现在名字里的情况。
        """
        item = self.saved_list.currentItem()
        return str(item.data(Qt.UserRole)) if item is not None else ""

    def _render_tracks(self) -> None:
        """把选中列表的曲目渲染到右栏，并更新底部提示。

        **每次全量重建**（``clear()`` 后重新 ``addItem``）而不是增量更新：列表通常在几十到几百首，重建成本可忽略；而增量更新要处理「顺序变了 / 删了一首 / 换了个列表」三种情况，很容易漏刷。

        右栏每行只显示文件名（``Path(path).name``），完整路径放 tooltip：同一首歌可能在不同目录有多个副本，全路径一行放不下，而用户扫视时只关心歌名。``Path(path).name or path`` 兜住「路径解析出空名字」的畸形记录。

        未选中任何列表时也把 ``hint`` 更新成「共 N 个列表；当前列表 M 首」—— 否则清空右栏后提示还停在上一个列表的信息上，看起来像没刷新。

        两个分支末尾都调 ``_refresh_actions()``：它的判据依赖「有没有选中列表」与「右栏有没有选中行」，渲染完必须重算一次。
        """
        self.track_list.clear()
        name = self.selected_name()
        playlist = self.store.get(name) if name else None
        if playlist is None:
            self.hint.setText(
                i18n.tr_format("共 {saved} 个列表；当前列表 {current} 首",
                               saved=self.store.count(), current=len(self._current_paths))
            )
            self._refresh_actions()
            return
        for entry in playlist.tracks:
            path = str(entry.get("path", ""))
            item = QListWidgetItem(Path(path).name or path)
            item.setToolTip(path)
            self.track_list.addItem(item)
        self.hint.setText(
            i18n.tr_format("共 {saved} 个列表；「{name}」{count} 首；当前列表 {current} 首",
                           saved=self.store.count(), name=playlist.name,
                           count=playlist.count, current=len(self._current_paths))
        )
        self._refresh_actions()

    def _refresh_actions(self) -> None:
        """按「是否选中列表 / 是否选中曲目」统一刷新按钮可用性。

        两组判据刻意不同：

        * 对列表的操作（覆盖 / 重命名 / 删除 / 载入 / 追加）只需要 ``has_saved``；
        * 对单曲的操作（上移 / 下移 / 移除）还需要 ``has_track``。

        ``has_track`` 里带 ``count() > 0`` 是必要的冗余：某个列表被外部清空后 ``currentRow()`` 可能还停在 0，只看行号会误判「有一首可选」。

        集中在单个方法里算，和 ``mini_player._refresh_enabled`` 是同一套思路 —— 避免「每处操作各改几个按钮」导致状态互相矛盾。
        """
        has_saved = bool(self.selected_name())
        has_track = self.track_list.currentRow() >= 0 and self.track_list.count() > 0
        for button in (self.btn_overwrite, self.btn_rename, self.btn_delete,
                       self.btn_load, self.btn_append):
            button.setEnabled(has_saved)
        for button in (self.btn_move_up, self.btn_move_down, self.btn_remove):
            button.setEnabled(has_saved and has_track)

    # ------------------------------------------------------------ 动作

    def _ask_name(self, title: str, default: str = "") -> str:
        """弹输入框问列表名，返回清洗后的名字（取消则空串）。

        ``clean_name`` 在返回前执行：用户可能输入带 ``/`` ``:`` ``*`` 的名字，而播放列表最终会落到文件名上。清洗放在**这里**而不是 ``store.save`` 里，是为了让用户在输入时就看到结果 —— 输入框里回显的原名被静默改写比事后发现「名字和我填的不一样」要好。

        取消时返回空串：调用方统一用 ``if not name: return`` 处理，不需要区分「取消」和「输入了空名字」。
        """
        text, accepted = QInputDialog.getText(self, title, i18n.tr_text("列表名称："), text=default)
        return clean_name(text) if accepted else ""

    def _save_current_as(self) -> None:
        """把当前播放列表另存为一个新名字。

        先挡「当前列表是空的」：存一个 0 首的列表没有意义，而且会让左栏多出一条点开什么都没有的记录。这个检查放在这里而不是靠禁用按钮 —— 按钮状态随时可能因为外部列表变化而滞后。

        重名时问一次覆盖：``store.save`` 本身是「有则覆盖」，但「另存为」这个动作的语义预期是「新建」。不问就让用户以为自己在备份，实际把旧的覆盖掉了。

        成功后 ``reload()`` 再 ``_select(name)``：``reload`` 会清空重建列表（选中态丢失），必须再定位回新建的那一条 —— 否则用户保存完看到的是列表顶部被选中，分不清到底有没有成功。
        """
        if not self._current_paths:
            QMessageBox.information(self, i18n.tr_text("播放列表"),
                                    i18n.tr_text("当前列表是空的，先添加歌曲再保存。"))
            return
        name = self._ask_name(i18n.tr_text("保存当前列表"))
        if not name:
            return
        if self.store.get(name) is not None:
            reply = QMessageBox.question(
                self, i18n.tr_text("播放列表"),
                i18n.tr_format("「{name}」已存在，覆盖它吗？", name=name),
            )
            if reply != QMessageBox.Yes:
                return
        if self.store.save(name, self._current_paths):
            self.reload()
            self._select(name)

    def _overwrite(self) -> None:
        """用当前播放列表覆盖选中的已保存列表。

        **不弹确认框**：这是用户明确的、针对某个具体列表的操作，按钮文案「覆盖为当前列表」已经把后果说清楚了。再多一次确认只会训练用户无脑点「是」。
        （对比 ``_delete`` 就弹确认 —— 那才是真正不可逆的。）

        ``not self._current_paths`` 时直接返回：用空列表覆盖会把用户存的列表清空，而这个按钮的意图从来不是清空。要清空得用右栏的「从列表移除」。
        """
        name = self.selected_name()
        if not name or not self._current_paths:
            return
        if self.store.save(name, self._current_paths):
            self.reload()
            self._select(name)

    def _select(self, name: str) -> None:
        """按名字在左栏定位并选中。

        ``reload`` 之后必须靠它恢复选中：重建列表会丢失选中态，而用户在「保存 / 重命名 / 覆盖」之后期望仍然停在刚操作的那个列表上。

        返回 ``None`` 提前退出而不是 ``break``：找到就停，后面的行不用再比。
        """
        for row in range(self.saved_list.count()):
            item = self.saved_list.item(row)
            if str(item.data(Qt.UserRole)) == name:
                self.saved_list.setCurrentRow(row)
                return

    def _rename(self) -> None:
        """重命名选中的列表。

        ``new == old`` 时直接返回（不当作失败）：用户没改就点确定，不该弹「重命名失败」—— 那不是失败，是没操作。

        ``store.rename`` 返回 ``False`` 时报「名称已存在或非法」，把两种可能都列在一条消息里：``clean_name`` 已过滤非法字符，所以失败时大概率是重名，但没必要为此再查一次存储。
        """
        old = self.selected_name()
        if not old:
            return
        new = self._ask_name(i18n.tr_text("重命名列表"), old)
        if not new or new == old:
            return
        if not self.store.rename(old, new):
            QMessageBox.warning(self, i18n.tr_text("播放列表"),
                                i18n.tr_text("重命名失败：名称已存在或非法。"))
            return
        self.reload()
        self._select(new)

    def _delete(self) -> None:
        """删除选中的列表（**只删列表，不动磁盘文件**）。

        确认框文案里明确写「只删列表，不删磁盘文件」：这是本对话框最容易被误解的操作 —— 用户看到「删除」很容易以为歌也没了。这句话的作用是消除这个恐惧，让确认框不只是个绊脚石。
        """
        name = self.selected_name()
        if not name:
            return
        reply = QMessageBox.question(
            self, i18n.tr_text("播放列表"),
            i18n.tr_format("删除列表「{name}」？只删列表，不删磁盘文件。", name=name),
        )
        if reply != QMessageBox.Yes:
            return
        self.store.delete(name)
        self.reload()

    def _move(self, delta: int) -> None:
        """上移/下移选中曲目。

        ``delta`` 取 ``-1`` / ``+1``：两个按钮共用一份逻辑，不需要写成 ``_move_up`` / ``_move_down`` 两份几乎相同的代码。

        移动后 ``_render_tracks()`` 再按新位置重设选中行：重建列表会丢选中态，不重设的话用户按一次「上移」就失去了焦点，无法继续连按。
        ``max(0, min(row + delta, count - 1))`` 夹住边界 —— 把第一首上移时 ``row + delta`` 是负数，不夹会抛 ``IndexError``。
        """
        name = self.selected_name()
        row = self.track_list.currentRow()
        if not name or row < 0:
            return
        if self.store.move_at(name, row, delta):
            self._render_tracks()
            self.track_list.setCurrentRow(max(0, min(row + delta, self.track_list.count() - 1)))

    def _remove_track(self) -> None:
        """从列表里移除选中曲目。

        移除后重设选中行到 ``row``（被删项原来的位置），并 ``min(row, count - 1)`` 夹住末尾：删的是最后一首时 ``row`` 会越界。这样连续删同一位置的多首很方便，不需要每次重新点。

        ``_render_tracks()`` 之外还要 ``reload()``：左栏显示的是「名字 · 曲目数」，删掉一首后那个数字要变 —— ``_render_tracks`` 只刷右栏。
        """
        name = self.selected_name()
        row = self.track_list.currentRow()
        if not name or row < 0:
            return
        if self.store.remove_at(name, row):
            self._render_tracks()
            if self.track_list.count():
                self.track_list.setCurrentRow(min(row, self.track_list.count() - 1))
            self.reload()

    def _load(self, *, append: bool) -> None:
        """把选中列表交给主窗口载入或追加。

        ``append`` 为真时追加到当前列表，为假时替换。用 ``*`` 强制关键字调用，避免调用处写成 ``_load(True)`` 让人读不出那个 ``True`` 是什么意思。

        空列表直接返回不关窗：用户点「载入」发现对话框关了但什么都没发生，会怀疑是不是卡了。

        ``loadRequested.emit(paths, append)`` 后 ``accept()``：信号是同步的（同线程直连），主窗口先拿到路径，再关窗 —— 顺序反了会让主窗口在对话框已销毁时还在更新它。
        """
        name = self.selected_name()
        playlist = self.store.get(name) if name else None
        if playlist is None or not playlist.tracks:
            return
        self.loadRequested.emit(playlist.paths(), bool(append))
        self.accept()
