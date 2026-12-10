"""自定义视觉组件：状态卡片、品牌栏、胶囊标签。

Qt 的 QSS 能力有限（无阴影、无过渡），"现代感"主要靠三件事做出来：
精确的留白比例、四层色阶的深度、以及只在关键处出现的高饱和强调色。
这些组件负责后两者。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from . import density, glass, i18n, theme

#: 界面不透明度（整窗）范围与默认值，与 ``Settings.ui_opacity`` 一致
UI_OPACITY_MIN = 10
UI_OPACITY_MAX = 100
UI_OPACITY_DEFAULT = 95


def app_icon_path() -> Path | None:
    """定位应用图标文件（源码 / 打包 / 绿色版三种形态统一处理）。"""
    from ..core.paths import asset_path

    return asset_path("app.png")


def app_icon_pixmap(size: int):
    """返回缩放后的 QPixmap；无图标资源时返回 None。"""
    from PySide6.QtGui import QPixmap

    path = app_icon_path()
    if path is None:
        return None
    pix = QPixmap(str(path))
    if pix.isNull():
        return None
    return pix.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)


class StatCard(glass.GlassMixin, QFrame):
    """统计卡片：磨砂玻璃底 + 小标题 + 等宽大数字，可点击做筛选。

    玻璃底板由 :class:`glass.GlassMixin` 绘制，QSS 里 ``QFrame#statCard``
    的 background 相应改为 transparent。
    """

    clicked = Signal(str)

    glass_radius = 12.0
    glass_tint = "BG_CARD"
    glass_shadow = True

    def __init__(
        self,
        key: str,
        title: str,
        color_name: str = "fg",
        parent: Optional[QWidget] = None,
    ):
        """建统计卡片：玻璃底 + 小标题 + 大数字，固定 70px 高。

        ``color_name`` 存**语义色名**（如 ``OK``/``WARN``）而不是解析后的 ``QColor``：
        切主题时 ``restyle()`` 要按新调色板重新取色，存死颜色就换不过来了。
        """
        super().__init__(parent)
        self.setObjectName("statCard")
        self.key = key
        # 存「语义色名」而不是解析后的颜色：这样切主题时能跟着换
        self.color_name = color_name
        self._value = 0
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedHeight(70)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 9, 14, 9)
        layout.setSpacing(1)

        self.title_label = QLabel(title)
        self.title_label.setObjectName("statLabel")

        self.value_label = QLabel("0")
        self.value_label.setObjectName("statValue")

        layout.addWidget(self.title_label)
        layout.addWidget(self.value_label)
        self.restyle()

    def set_value(self, value: int, suffix: str = "") -> None:
        """更新数值与后缀（如「12 首」），并重算文字颜色。

        ``suffix`` 与数字同色同字号，所以拼成一个字符串塞进同一个 QLabel，
        不用再套布局 —— 卡片只有 70px 高，多一层布局会挤压留白。
        """
        self._value = value
        self.value_label.setText(f"{value}{suffix}")
        self.restyle()

    def restyle(self) -> None:
        """按当前主题重算数字颜色。全零时转灰，避免整排彩色数字互相干扰。"""
        color = getattr(theme, self.color_name.upper(), theme.FG) if self._value else theme.FG_MUTE
        self.value_label.setStyleSheet(f"color:{color};")

    def paintEvent(self, event) -> None:  # noqa: N802
        # 底板先画：磨砂玻璃 + 柔和投影，然后才是 QFrame 与文字
        """两段绘制：先铺玻璃底，再画顶部状态条与右下角迷你波形。

        为什么分两次开 ``QPainter``：``super().paintEvent()`` 会让 QFrame 走自己的
        绘制流程，若和自绘共用一个 painter，画笔状态（brush/pen/剪裁）会被互相污染。
        波形是装饰性的固定高度序列，不映射真实数据 —— 它只负责「这是个音频工具」的
        视觉暗示，接了真实数据反而会随扫描过程乱跳，干扰读数。
        """
        painter = QPainter(self)
        self.paint_glass_background(painter)
        painter.end()

        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        color = QColor(
            getattr(theme, self.color_name.upper(), theme.FG)
            if self._value
            else theme.FG_MUTE
        )
        # 顶部 2px 状态条：从直角改成圆角，贴合玻璃面板的圆角语言
        color.setAlpha(110 if self._value else 45)
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(
            QRectF(12.0, 0.0, float(max(0, self.width() - 24)), 2.0), 1.0, 1.0
        )

        # 右下角迷你波形：给数据卡一点"音频"质感，不参与数值表达
        color.setAlpha(46 if self._value else 20)
        heights = (0.28, 0.52, 0.36, 0.72, 0.44, 0.62)
        bar_w, gap = 3, 3
        total = len(heights) * bar_w + (len(heights) - 1) * gap
        x = self.width() - 14 - total
        base_y = self.height() - 10
        painter.setPen(Qt.NoPen)
        painter.setBrush(color)
        for factor in heights:
            h = max(2, int(22 * factor))
            painter.drawRoundedRect(QRectF(x, base_y - h, bar_w, h), 1.5, 1.5)
            x += bar_w + gap
        painter.end()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        """点击发 ``clicked(key)``，由主窗口把卡片映射成筛选条件。

        用 ``mouseRelease`` 而非 ``mousePress``：允许用户按下后拖开取消（Qt 标准
        按钮语义）。左键以外的键忽略，避免右键菜单的按下动作触发筛选。
        """
        if event.button() == Qt.LeftButton:
            self.clicked.emit(self.key)
        super().mouseReleaseEvent(event)


class LogoMark(QWidget):
    """程序标识：渐变圆角方块 + 音序竖条，纯 QPainter 绘制（任意 DPI 清晰）。"""

    def __init__(self, size: int = 30, parent: Optional[QWidget] = None):
        """记录标识边长并按方形固定尺寸。

        尺寸在构造时固定：标识出现在顶栏与「关于」页两处，尺寸各不相同，
        用固定尺寸比跟着父布局拉伸更容易保证比例（拉成非正方形会变成扁方块）。
        """
        super().__init__(parent)
        self._size = size
        self.setFixedSize(QSize(size, size))

    def paintEvent(self, event) -> None:  # noqa: N802
        """纯 QPainter 画标识：渐变圆角方块 + 四根音序竖条。

        不用位图资源的原因：任意 DPI 都清晰，且不占安装包体积。竖条高度写死成
        递增再收的节奏（0.26/0.46/0.60/0.38），模拟一段音频波形的视觉印象。
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        s = float(self._size)
        rect = QRectF(0.5, 0.5, s - 1, s - 1)

        path = QPainterPath()
        path.addRoundedRect(rect, s * 0.28, s * 0.28)

        gradient = QLinearGradient(0, 0, s, s)
        gradient.setColorAt(0.0, QColor("#5b8dff"))
        gradient.setColorAt(1.0, QColor("#2a3fb0"))
        painter.fillPath(path, gradient)

        # 音序竖条
        heights = (0.26, 0.46, 0.60, 0.38)
        bar_w = s * 0.10
        gap = s * 0.055
        total = len(heights) * bar_w + (len(heights) - 1) * gap
        x = (s - total) / 2
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(255, 255, 255, 235))
        for factor in heights:
            h = s * factor
            painter.drawRoundedRect(
                QRectF(x, (s - h) / 2, bar_w, h), bar_w / 2, bar_w / 2
            )
            x += bar_w + gap
        painter.end()


class BrandBar(QFrame):
    """顶部工具条：英文品牌 + 版本 + 右侧状态胶囊 + 界面不透明度 + 底部渐变细线。

    系统标题栏已经显示应用图标与「音序管家」中文标题，这里不再重复摆放，
    否则一屏会出现两个图标、两行标题。

    Signals:
        opacityChanged(int): 滑杆拖动中实时发出（10–100），主窗口立即改整窗透明度。
        opacityReleased(int): 松手时发出，主窗口据此落盘（拖动过程中不写文件）。
    """

    opacityChanged = Signal(int)
    opacityReleased = Signal(int)

    def __init__(self, version: str, parent: Optional[QWidget] = None):
        """搭顶部工具条：英文品牌、状态胶囊、界面不透明度滑杆。

        不重复画应用图标与中文标题 —— 系统标题栏已经有了，一屏两个图标会显得粗糙。
        滑杆沿用迷你条的同款交互约定：``valueChanged`` 实时改透明度，
        ``sliderReleased`` 才落盘（拖动过程每像素都写配置会把磁盘打满）。
        """
        super().__init__(parent)
        self.setObjectName("brandBar")
        # 高度走密度缩放：这个值也是 1080P 下纵向预算的一部分（56 → 49）
        self.setFixedHeight(density.px(56))

        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 8, 16, 8)
        layout.setSpacing(11)

        # 原生标题栏已显示图标 + 中文标题，工具条只保留英文品牌与版本，
        # 避免同一屏出现两个图标、两行标题。
        sub = QLabel(f"SEQAUDIO MANAGER  ·  v{version}")
        sub.setObjectName("brandSub")
        sub_font = QFont(sub.font())
        sub_font.setLetterSpacing(QFont.AbsoluteSpacing, 0.6)
        sub.setFont(sub_font)
        layout.addWidget(sub)

        layout.addStretch(1)
        self.status_pill = Pill("就绪", theme.FG_DIM)
        layout.addWidget(self.status_pill)

        # 界面不透明度：小标签 + 滑杆 + 百分比。沿用迷你条的同款交互（拖即时生效，
        # 松手才落盘），高度不加 —— 品牌条仍是固定 56 px。
        layout.addSpacing(10)
        self.opacity_label = QLabel(i18n.tr_text("界面不透明度"))
        self.opacity_label.setObjectName("hint")
        layout.addWidget(self.opacity_label)

        self.opacity_slider = QSlider(Qt.Horizontal)
        self.opacity_slider.setObjectName("uiOpacity")
        self.opacity_slider.setRange(UI_OPACITY_MIN, UI_OPACITY_MAX)
        self.opacity_slider.setValue(UI_OPACITY_DEFAULT)
        self.opacity_slider.setFixedWidth(96)
        self.opacity_slider.setCursor(Qt.PointingHandCursor)
        self.opacity_slider.setToolTip(
            i18n.tr_text("界面不透明度（10–100%，默认 95%）")
        )
        self.opacity_slider.valueChanged.connect(self._on_opacity_changed)
        self.opacity_slider.sliderReleased.connect(self._on_opacity_released)
        layout.addWidget(self.opacity_slider)

        self.opacity_value = QLabel(f"{UI_OPACITY_DEFAULT}%")
        self.opacity_value.setObjectName("hint")
        self.opacity_value.setFont(mono_font(11))
        self.opacity_value.setFixedWidth(38)
        self.opacity_value.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        layout.addWidget(self.opacity_value)

    # ------------------------------------------------------------ 不透明度

    def set_opacity(self, value: int) -> None:
        """同步滑杆与百分比标签（**不发信号**，避免回环把主窗口的写入再触发一遍）。

        注意 ``0`` 是合法输入而不是「没传值」：这里只把 ``None`` 当缺省，
        非 ``None`` 一律夹紧到 10–100（``0 or 95`` 的写法会把 0 悄悄变成 95）。
        """
        raw = UI_OPACITY_DEFAULT if value is None else value
        try:
            number = int(raw)
        except (TypeError, ValueError):
            number = UI_OPACITY_DEFAULT
        clamped = max(UI_OPACITY_MIN, min(UI_OPACITY_MAX, number))
        blocked = self.opacity_slider.blockSignals(True)
        try:
            self.opacity_slider.setValue(clamped)
        finally:
            self.opacity_slider.blockSignals(blocked)
        self.opacity_value.setText(f"{clamped}%")

    def opacity(self) -> int:
        """当前滑杆值（10–100）。"""
        return int(self.opacity_slider.value())

    def _on_opacity_changed(self, value: int) -> None:
        """拖动中：只更新百分比文字并发实时信号，不写配置。"""
        self.opacity_value.setText(f"{int(value)}%")
        self.opacityChanged.emit(int(value))

    def _on_opacity_released(self) -> None:
        """松手：发 ``opacityReleased``，主窗口据此落盘。

        与 ``valueChanged`` 分开是刻意的 —— 拖动一次会产生几十次值变化，
        每次都写配置文件既慢又伤盘。
        """
        self.opacityReleased.emit(int(self.opacity_slider.value()))

    def paintEvent(self, event) -> None:  # noqa: N802
        """画三样装饰：左上角柔光、右侧极淡波形线、底部 1px 渐变收口线。

        全部用人眼几乎察觉不到的 alpha（34/12/0、90/40/0）：顶栏是信息区，装饰过重会
        压过状态胶囊与滑杆的读数。波形右端收在「界面不透明度」控件之前，避免压到
        滑杆标签上 —— 那里是 v1.8 新加的可交互控件，装饰必须让位。
        """
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        # 左上角柔光：给顶栏一点"录音棚灯"的氛围，静态、不闪动
        glow = QRadialGradient(86, self.height() / 2, 230)
        accent = QColor(theme.ACCENT)
        accent.setAlpha(34)
        mid_glow = QColor(theme.ACCENT)
        mid_glow.setAlpha(12)
        edge_glow = QColor(theme.ACCENT)
        edge_glow.setAlpha(0)
        glow.setColorAt(0.0, accent)
        glow.setColorAt(0.55, mid_glow)
        glow.setColorAt(1.0, edge_glow)
        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(QRectF(-110, -140, 430, 330))

        # 右侧极淡波形线：音频工具的视觉符号，不遮挡文字
        # 右端收在「界面不透明度」控件之前（v1.8 新增），避免压到滑杆标签上
        wave = QPainterPath()
        left = max(self.width() - 640, 360)
        right = max(left + 80, self.width() - 300)
        mid = self.height() / 2 - 4
        samples = 90
        for index in range(samples + 1):
            x = left + (right - left) * index / samples
            amp = math.sin(index * 0.28) * math.sin(index * 0.07 + 0.6)
            wave.lineTo(x, mid - amp * 9)
        wave_color = QColor(theme.CYAN)
        wave_color.setAlpha(34)
        pen = QPen(wave_color)
        pen.setWidthF(1.1)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(wave)

        # 底部 1px 渐变线：从强调色淡出到透明，作为品牌区的收口
        gradient = QLinearGradient(0, 0, self.width(), 0)
        top = QColor(theme.ACCENT)
        top.setAlpha(90)
        mid = QColor(theme.CYAN)
        mid.setAlpha(40)
        tail = QColor(theme.ACCENT)
        tail.setAlpha(0)
        gradient.setColorAt(0.0, top)
        gradient.setColorAt(0.45, mid)
        gradient.setColorAt(1.0, tail)
        painter.fillRect(0, self.height() - 1, self.width(), 1, gradient)
        painter.end()

    def set_status(self, text: str, color: str = theme.FG_DIM) -> None:
        """更新右侧状态胶囊的文案与颜色（就绪/扫描中/处理中……）。"""
        self.status_pill.set_text(text, color)


class ElidedPushButton(QPushButton):
    """文案放不下时自动打省略号的按钮。

    为什么需要它
    ------------
    功能区是八列并列，每列宽度只取本列最长文案。俄/法语在 1040 窄窗下
    总宽会超过可用宽度，Qt 默认行为是把按钮压到比文案还窄、然后**硬裁**
    文字（「Добавить файл」直接被切掉半个字母，看不出是哪个词）。
    改成省略号后，用户一眼就知道"这里还有字"，悬停还有完整 tooltip。

    两处配合
    --------
    * ``sizeHint()``：保留完整文案的宽度 —— 列宽计算依赖它，否则布局
      一开始就按省略后的宽度算，永远显示省略号；
    * ``minimumSizeHint()``：给一个很窄的下限，允许父布局在空间不足时
      把按钮压窄，再由本类的 ``paintEvent`` 画出省略号。
    """

    #: 省略号后至少保留这么多像素给文字，避免只剩「…」
    MIN_TEXT_WIDTH = 18

    def __init__(
        self, text: str = "", parent: Optional[QWidget] = None
    ) -> None:
        """记住完整文案，实际显示交给 ``paintEvent`` 按可用宽度决定。

        ``_detail_tip`` 单独存：tooltip 首行永远是完整文案（被省略时用户唯一的
        辨认途径），详细说明另起一行，两者不能混在一起。
        """
        super().__init__(text, parent)
        self._full_text = text
        self._detail_tip = ""

    def setText(self, text: str) -> None:  # noqa: N802
        """改文案时同步刷新 tooltip 首行。

        语言热切换会重设所有按钮文案，若不同步，tooltip 会停留在旧语言上 —— 
        用户看到按钮是中文、悬停提示是俄文。
        """
        self._full_text = text
        super().setText(text)
        # 语言热切换时文案会变，tooltip 首行必须跟着变
        self._sync_tip()
        self.update()

    def full_text(self) -> str:
        """返回完整文案（未省略）。供布局计算列宽与测试断言使用。"""
        return self._full_text

    def displayed_text(self) -> str:
        """当前实际画出来的文案（可能带省略号）。"""
        metrics = self.fontMetrics()
        avail = max(0, self.width() - 2 * self._hpad())
        if avail <= 0:
            return ""
        return metrics.elidedText(self._full_text, Qt.ElideRight, avail)

    def _hpad(self) -> int:
        """QSS 里的横向 padding（左右各一份）。与 theme.QSS 保持一致。"""
        return 8

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        """给一个很窄的下限：允许父布局把按钮压到只剩「…」加一点文字。

        不能直接返回 ``super()`` 的下限 —— 那是完整文案的宽度，八列功能区在
        1040 窄窗 + 俄语下会撑破横向布局、出现滚动条。
        """
        base = super().minimumSizeHint()
        metrics = self.fontMetrics()
        text_w = min(base.width(), metrics.horizontalAdvance("…") + self.MIN_TEXT_WIDTH)
        return QSize(text_w + 2 * self._hpad(), base.height())

    def paintEvent(self, event) -> None:  # noqa: N802
        # 文案放得下就交给父类，省掉一次自绘（绝大多数情况）
        """放得下就直通父类；放不下则临时换文案、画完立刻还原。

        这个「临时改文案再还原」的写法是为了不必重写整套按钮绘制：QSS 背景、
        边框、hover 态、菜单箭头全部保留。绝大多数情况走上面那条直通分支，
        等于零额外开销。
        """
        if self.fontMetrics().horizontalAdvance(self._full_text) <= (
            self.width() - 2 * self._hpad()
        ):
            super().paintEvent(event)
            return
        # 放不下：临时把文字换成省略版本再交给父类，画完立刻还原，
        # 这样不用重写整套按钮绘制（QSS 背景、边框、hover、菜单箭头全保留）。
        elided = self.displayed_text()
        super().setText(elided)
        try:
            super().paintEvent(event)
        finally:
            super().setText(self._full_text)

    def resizeEvent(self, event) -> None:  # noqa: N802
        """宽度变化可能让「放得下/放不下」翻转，补一次重绘。"""
        super().resizeEvent(event)
        # 宽度变化可能让"放得下/放不下"翻转，补一次重绘
        self.update()

    def setToolTip(self, text: str) -> None:  # noqa: N802
        """tooltip 首行固定为完整文案，详情另起一行。

        被省略时用户唯一能确认"这是哪个功能"的途径就是 tooltip，
        所以不能把完整文案交给调用方自己记得加：这里统一兜底。
        """
        self._detail_tip = text or ""
        self._sync_tip()

    def _sync_tip(self) -> None:
        """按「完整文案 + 详情」重组 tooltip。

        详情与完整文案相同时只显示一行 —— 否则 tooltip 会出现两行一模一样的字。
        用 ``getattr`` 兜底：``setToolTip`` 可能在 ``__init__`` 完成前被父类调用。
        """
        detail = getattr(self, "_detail_tip", "")
        full = getattr(self, "_full_text", "")
        if detail and detail != full:
            super().setToolTip(f"{full}\n{detail}")
        else:
            super().setToolTip(full)


class Pill(QLabel):
    """胶囊标签：药丸底 + 彩色文字，用于状态与来源标识。"""

    def __init__(self, text: str, color: str = theme.FG_DIM, parent: Optional[QWidget] = None):
        """建胶囊标签：居中、最小 22×52，立刻套一次配色。"""
        super().__init__(parent)
        self.setAlignment(Qt.AlignCenter)
        self.setMinimumHeight(22)
        self.setMinimumWidth(52)
        self.set_text(text, color)

    def set_text(self, text: str, color: str = theme.FG_DIM) -> None:
        """设文案与颜色。

        两侧各补两个空格：QSS 的 ``padding`` 在部分平台对 QLabel 不生效，用空格
        补位是在所有平台上都稳的兜底做法。
        """
        self.setText(f"  {i18n.tr_text(text)}  ")
        self.setStyleSheet(
            f"""
            color: {color};
            background: rgba(255,255,255,0.045);
            border: 1px solid rgba(255,255,255,0.07);
            border-radius: 9px;
            padding: 2px 4px;
            font-size: 11px;
            """
        )


class SearchInput(QLineEdit):
    """带前置放大镜与占位提示的搜索框。"""

    def __init__(self, placeholder: str = "搜索", parent: Optional[QWidget] = None):
        """建搜索框：占位提示、一键清空按钮、固定 34px 高。"""
        super().__init__(parent)
        self.setObjectName("searchInput")
        self.setPlaceholderText(placeholder)
        self.setClearButtonEnabled(True)
        self.setFixedHeight(34)

    def paintEvent(self, event) -> None:  # noqa: N802
        """在 QLineEdit 之上补画前置放大镜（圆 + 手柄）。

        图标用 QPainter 现画而不是放图标资源：免去 DPI 缩放与配色跟随主题两个麻烦，
        颜色直接从 ``theme.FG_MUTE`` 取，切主题自动跟着变。
        """
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor(theme.FG_MUTE), 1.4)
        painter.setPen(pen)
        # 放大镜：圆 + 手柄
        painter.drawEllipse(QRectF(11, 10, 9, 9))
        painter.drawLine(19, 18, 23, 22)
        painter.end()


class SectionHeader(QWidget):
    """区块标题：左侧 2px 强调竖条 + 标题 + 右侧可选说明。"""

    def __init__(
        self,
        title: str,
        hint: str = "",
        color: str = theme.ACCENT,
        parent: Optional[QWidget] = None,
    ):
        """区块标题：3×13 强调竖条 + 标题 + 可选说明 + 右侧弹性空白。

        竖条用 ``QFrame`` + QSS 画，而不是自绘：尺寸固定、不需要抗锯齿，
        QSS 一行就够，也便于后面按主题改色。
        """
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        bar = QFrame()
        bar.setFixedSize(3, 13)
        bar.setStyleSheet(f"background:{color}; border-radius:1px;")
        layout.addWidget(bar, 0, Qt.AlignVCenter)

        label = QLabel(title)
        label.setObjectName("sectionTitle")
        layout.addWidget(label)

        if hint:
            hint_label = QLabel(hint)
            hint_label.setObjectName("hint")
            layout.addWidget(hint_label)

        layout.addStretch(1)


class Card(glass.GlassMixin, QFrame):
    """卡片容器：磨砂玻璃底 + 左侧强调竖条标题 + 内容区。

    比 QGroupBox 更可控 —— QGroupBox 的 title 定位依赖 subcontrol 规则，
    在不同 DPI 下容易压到边框上；这里用普通布局，天然对齐。

    底板由 :class:`glass.GlassMixin` 在 ``paintEvent`` 里画（磨砂 + 边缘光），
    对应 QSS 里 ``QFrame#card`` 的 ``background`` 必须是 ``transparent`` ——
    否则 QSS 会先铺一层不透明底，把玻璃层完全盖掉。
    """

    glass_radius = 14.0
    glass_tint = "BG_CARD"

    def __init__(
        self,
        title: str,
        hint: str = "",
        color: str = theme.ACCENT,
        parent: Optional[QWidget] = None,
    ):
        """建卡片：外层竖向布局 = 标题区 + ``body`` 内容区。

        ``body`` 单独做成 QWidget 是为了让调用方拿 ``body_layout`` 自由追加控件，
        而标题区不必被反复重建。边距 13/11/13/12 略微上小下大 —— 视觉重心略偏上，
        卡片显得更稳。
        """
        super().__init__(parent)
        self.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(13, 11, 13, 12)
        outer.setSpacing(9)

        outer.addWidget(SectionHeader(title, hint, color))

        self.body = QWidget()
        self.body_layout = QVBoxLayout(self.body)
        self.body_layout.setContentsMargins(0, 0, 0, 0)
        self.body_layout.setSpacing(6)
        outer.addWidget(self.body)

    def paintEvent(self, event) -> None:  # noqa: N802
        """先画磨砂玻璃底板，再交给 QFrame 画内容。

        顺序不能反：玻璃是「底」，子控件是不透明的标签/按钮，必须先铺底。
        QSS 里 ``QFrame#card`` 的 background 已改为 transparent，所以这里
        画完不会有第二层底色盖上来。
        """
        painter = QPainter(self)
        self.paint_glass_background(painter)
        painter.end()
        super().paintEvent(event)

    def add_widget(self, widget: QWidget) -> None:
        """往内容区追加一个控件，由 ``body_layout`` 负责竖向排布。

        调用方拿不到 ``body_layout`` 也能加控件，避免每处都写
        ``card.body_layout.addWidget(...)`` —— 那是内部实现，不该泄漏到调用方。
        """
        self.body_layout.addWidget(widget)

    def add_layout(self, layout) -> None:
        """往内容区追加一个子布局（横向并排的场景）。"""
        self.body_layout.addLayout(layout)

    def add_form(self, rows: list[tuple[str, QWidget]]) -> None:
        """``(标签, 控件)`` 列表补齐为表单，标签右对齐、控件撑满。

        标签开启自动换行：德语/俄语等长译文在窄侧栏里不会被裁掉半截。
        """
        from PySide6.QtWidgets import QFormLayout

        form = QFormLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setVerticalSpacing(8)
        form.setHorizontalSpacing(10)
        form.setLabelAlignment(Qt.AlignRight | Qt.AlignVCenter)
        form.setFieldGrowthPolicy(QFormLayout.AllNonFixedFieldsGrow)
        form.setRowWrapPolicy(QFormLayout.DontWrapRows)
        for label, widget in rows:
            if label:
                label_widget = QLabel(label)
                label_widget.setWordWrap(True)
                form.addRow(label_widget, widget)
            else:
                form.addRow("", widget)
        self.body_layout.addLayout(form)


def mono_font(size: int = 12, bold: bool = False) -> QFont:
    """等宽字体（数据列专用），走 ui/fonts 统一解析。"""
    from .fonts import mono_font as _mono

    return _mono(size, bold)


class EmptyState(QWidget):
    """列表为空时的引导层：虚线框图标 + 主副文案，居中绘制。

    空白表格是最容易显得"未完成"的地方 —— 有一句明确的下一步引导，
    用户才知道该做什么。
    """

    def __init__(
        self,
        title: str = "把音频文件拖到这里",
        subtitle: str = "支持 FLAC / APE / WAV / WV / TTA / DSF / MP3 等 · 无损优先",
        parent: Optional[QWidget] = None,
    ):
        """建空列表引导层：主文案 + 副文案，透明且不接收鼠标事件。

        ``WA_TransparentForMouseEvents`` 是关键 —— 引导层叠在表格上，若吃掉鼠标
        事件，用户就没法点击或拖放文件到空表格里，引导层反而挡住了操作。
        """
        super().__init__(parent)
        self.title = title
        self.subtitle = subtitle
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)

    def paintEvent(self, event) -> None:  # noqa: N802
        """居中画三层：虚线圆角框 + 框内波形 + 主副两行文案。

        全部手绘而不摆子控件：引导层要跟着父控件缩放重新居中，用布局做要多包两层
        容器且居中会有偏差；直接按 ``self.width()/2`` 算坐标最省事也最准。
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        cx = self.width() / 2
        cy = self.height() / 2 - 26

        # 圆角虚线框
        box = QRectF(cx - 34, cy - 78, 68, 68)
        pen = QPen(QColor(theme.LINE), 1.4)
        pen.setStyle(Qt.DashLine)
        pen.setDashPattern([3, 3])
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(box, 14, 14)

        # 框内波形
        bar_color = QColor(theme.FG_MUTE)
        painter.setPen(Qt.NoPen)
        painter.setBrush(bar_color)
        heights = (10, 20, 28, 16, 22)
        bar_w, gap = 3.0, 3.4
        total = len(heights) * bar_w + (len(heights) - 1) * gap
        x = cx - total / 2
        for h in heights:
            painter.drawRoundedRect(QRectF(x, cy - 44 - h / 2, bar_w, h), 1.5, 1.5)
            x += bar_w + gap

        # 主文案
        font = QFont(self.font())
        font.setPixelSize(14)
        font.setBold(True)
        painter.setFont(font)
        painter.setPen(QColor(theme.FG_DIM))
        painter.drawText(
            QRectF(0, cy + 4, self.width(), 26),
            Qt.AlignHCenter | Qt.AlignTop,
            self.title,
        )

        # 副文案
        sub_font = QFont(self.font())
        sub_font.setPixelSize(11)
        painter.setFont(sub_font)
        painter.setPen(QColor(theme.FG_MUTE))
        painter.drawText(
            QRectF(0, cy + 30, self.width(), 22),
            Qt.AlignHCenter | Qt.AlignTop,
            self.subtitle,
        )
        painter.end()
