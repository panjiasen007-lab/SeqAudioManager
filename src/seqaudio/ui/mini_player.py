"""迷你播放条：无边框、圆角、呼吸发光的独立小窗。

设计约束
--------
* **绝不新建引擎**：本窗口不 import ``seqaudio.player``，只发信号给主窗口，
  由主窗口复用同一个 ``PlayerBridge``。
* **不复用 PlayerBar**：主条是横向宽布局，塞进 440 px 会被压缩裁切（上一版
  的"按钮显示不全 / 播放键变整块蓝"就是这么来的）。这里全部控件自绘，尺寸
  固定，图标用 ``QPainter`` 画，不依赖字体。
* 三行歌词直接读 ``PlayerLyricsPanel._lines / _current`` —— 同一个对象，
  LRC、偏移、联网结果天然一致。
* 配色全部来自 ``theme``；切换主题时 ``refresh_theme()`` 重刷。
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSlider,
    QComboBox,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from . import i18n, theme
from .glyphs import draw_glyph as _draw_glyph
from .player_bar import VOLUME_SCALE, format_mmss

MINI_WIDTH = 440
MINI_HEIGHT = 260
CARD_MARGIN = 16
CARD_RADIUS = 14
LYRIC_LINES = 3
OPACITY_MIN = 10
OPACITY_MAX = 100
OPACITY_DEFAULT = 80

# ---- 左上角旋转封面（v1.8.2）----
#: 转盘直径（px）。34~38 px 是标题行在不挤压按钮/标题截断前提下放得下的尺寸。
SPIN_COVER_SIZE = 36
#: 匀速旋转角速度（度/秒）。约 4 s 一圈：能看出在转，又不晃眼。
SPIN_SPEED_DPS = 90.0
#: 旋转定时器周期（ms，≈30 fps）。只重绘一个 36 px 的小控件，开销可忽略。
SPIN_TICK_MS = 33
#: 封面图占盘面的直径比例（黑胶盘露出一圈纹理环）。
SPIN_COVER_RATIO = 0.66

MODES = ("sequential", "shuffle", "repeat_one", "repeat_all")
_MODE_ICON = {
    "sequential": "mode_seq",
    "shuffle": "mode_shuffle",
    "repeat_one": "mode_one",
    "repeat_all": "mode_all",
}


class _IconButton(QAbstractButton):
    """自绘圆形按钮：固定尺寸 + hover/pressed 反馈，图标不依赖字体。"""

    def __init__(
        self,
        icon_key: str,
        size: int = 30,
        *,
        accent: bool = False,
        tip: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        """建一个固定尺寸的圆形按钮。

        尺寸在构造时用 ``setFixedSize`` 钉死，而不是交给 ``sizeHint`` 去谈 —— 迷你条总高只有 260 px，一行控制区的可用高度是算出来的，控件必须老老实实占位。
        上一版直接复用主窗口的 ``PlayerBar``，横向 700 px 的布局被压进 440 px 后按钮互相挤压、播放键被拉成整块蓝色，根因就是布局在谈尺寸。

        ``accent=True`` 只给中央播放键用：实心主题色圆底 + 反色图标，让唯一的主操作在七个按钮里一眼可辨。
        ``setFocusPolicy(Qt.NoFocus)`` 让按钮不参与 Tab 链 —— 这是个无边框悬浮小窗，没有焦点环可画，抢到焦点后反而会吃掉主窗口的键盘快捷键。
        """
        super().__init__(parent)
        self.icon_key = icon_key
        self._accent = bool(accent)
        self.setFixedSize(size, size)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_Hover, True)
        if tip:
            self.setToolTip(tip)

    def sizeHint(self):  # noqa: N802 - Qt 命名
        """返回固定尺寸，恒等于 ``self.size()``。

        基类实现会按图标与文本估算，而这个按钮压根不画文本；覆写成「问我就答我自己多大」，布局算行高时才不会因为尺寸提示和实际尺寸不一致而抖动。
        """
        return self.size()

    def enterEvent(self, event) -> None:  # noqa: N802
        """鼠标进入 → 立刻重绘。

        ``WA_Hover`` 属性只会让 Qt 在事件里带上 hover 状态，**不会自动触发 ``update()``**；不在这里手动刷一次，悬停高亮要等到别的原因导致重绘（比如转盘定时器）才出现，看起来就是「鼠标划过去没反应」。
        """
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        """鼠标离开 → 重绘，把悬停底色擦掉。

        与 ``enterEvent`` 成对：进入画、离开清，两处缺一处就会留下一个「亮着不放」的按钮残影。
        """
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        """自绘圆底 + 矢量图标。

        三条分支的视觉语义各不相同：

        * ``accent`` 键：实心主题色圆底，``pressed`` 时再 ``darker(115)`` 压实一点，图标用 ``BG_BASE``（反色）—— 这是播放键专属。
        * 普通键按下：填 ``SURFACE_ACTIVE``；悬停：填 ``SURFACE_HOVER``；否则纯透明。
        * 图标颜色：悬停或按下时提到 ``FG``（正常前景），否则 ``FG_DIM`` 退到背景里。

        ``rect`` 先 ``adjusted(1, 1, -1, -1)`` 内缩 1 px：抗锯齿描边会溢出半个像素，不内缩的话圆在最外圈会被窗口边界裁掉一小段，看起来像「缺了个口」。
        图标用 ``_draw_glyph`` 再内缩 7 px 绘制，不依赖字体 —— 字体缺字或系统字体替换都会让图标变成豆腐块，这是上一版踩过的坑。
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        hovered = self.underMouse()
        pressed = self.isDown()
        if self._accent:
            fill = QColor(theme.ACCENT_HOVER if hovered else theme.ACCENT)
            if pressed:
                fill = fill.darker(115)
            painter.setPen(Qt.NoPen)
            painter.setBrush(fill)
            painter.drawEllipse(rect)
            color = QColor(theme.BG_BASE)
        else:
            if pressed:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(theme.SURFACE_ACTIVE))
                painter.drawEllipse(rect)
            elif hovered:
                painter.setPen(Qt.NoPen)
                painter.setBrush(QColor(theme.SURFACE_HOVER))
                painter.drawEllipse(rect)
            color = QColor(theme.FG if hovered else theme.FG_DIM)
        _draw_glyph(painter, self.icon_key, rect.adjusted(7.0, 7.0, -7.0, -7.0), color)


class _SeekSlider(QSlider):
    """进度条：点击任意位置直接跳到该处（QSlider 默认只翻页）。"""

    jumpRequested = Signal(int)

    def mousePressEvent(self, event) -> None:  # noqa: N802
        """点击进度条任意位置直接跳转，而不是翻页。

        ``QSlider`` 的默认行为是点一下走一个 ``pageStep``，用户想拖到中间必须先挪到 handle 上。这里把点击坐标换算成比例：

        ``value = min + round(x / width * (max - min))``

        三个防御：

        * ``self.maximum() > self.minimum()`` —— 空曲目时区间是 ``0..0``，除法没意义；
        * ``span = max(1, width())`` —— 控件还没被布局算出宽度时 ``width()`` 可能是 0；
        * ``min(1.0, max(0.0, ...))`` —— handle 有宽度，边界点击可能算出负值或 >1。

        跳转信号单独发 ``jumpRequested`` 而不是只靠 ``setValue``：主窗口要的是「跳到这个毫秒」，而不是「滑杆值变了」。
        """
        if event.button() == Qt.LeftButton and self.maximum() > self.minimum():
            span = max(1, self.width())
            ratio = min(1.0, max(0.0, event.position().x() / span))
            value = self.minimum() + round(ratio * (self.maximum() - self.minimum()))
            self.setValue(value)
            self.jumpRequested.emit(int(value))
            event.accept()
            return
        super().mousePressEvent(event)


class _Card(QFrame):
    """圆角卡片：QSS 的 border-radius 不会裁剪顶层窗口，只能自绘。"""

    def paintEvent(self, _event) -> None:  # noqa: N802
        """自绘圆角渐变卡片 + 1 px 细描边。

        **为什么不写 QSS**：``border-radius`` 只在「控件被 Qt 当作独立绘制的子控件」时生效，而本类挂在无边框顶层窗口上、且祖先是 ``WA_TranslucentBackground`` 的透明窗口 —— 这条路 QSS 的圆角不裁剪，四角会露出直角底色。只能自己 ``addRoundedRect`` 建路径再 ``fillPath``。

        ``rect`` 内缩 0.5 px 是给 1 px 描边留位置：``drawPath`` 的线以路径为中心向两侧各溢 0.5 px，不内缩就会被裁成半透明的一条。
        渐变从 ``SURFACE_CARD`` 到 ``BG_PANEL`` 自上而下 —— 顶部略亮，符合「光从上方来」的直觉，也让卡片和背后桌面拉开层次。
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, CARD_RADIUS, CARD_RADIUS)
        gradient = QLinearGradient(rect.topLeft(), rect.bottomLeft())
        gradient.setColorAt(0.0, QColor(theme.SURFACE_CARD))
        gradient.setColorAt(1.0, QColor(theme.BG_PANEL))
        painter.fillPath(path, gradient)
        painter.setPen(QPen(QColor(theme.LINE), 1.0))
        painter.drawPath(path)


class _SpinCover(QWidget):
    """黑胶唱片样式的旋转封面（迷你条标题行最左侧，v1.8.2）。

    行为
    ----
    * 深色圆盘 + 主题色细环纹 + 中心孔；盘面中央叠当前曲目封面图。
    * 播放中匀速旋转；暂停/停止/无曲目时**缓停**（角速度逐拍衰减到 0，
      不瞬间冻结）；拿到新曲目重新起转时同样渐入。
    * 拿不到封面（无曲目/无内嵌图）时画默认唱片纹理——环纹是对称的，另加
      一枚随盘旋转的高亮标记点，让"在转"即使无封面也看得见。
    * 窗口隐藏时停表（``suspend``），重新显示且在播放时恢复（``resume``），
      避免不可见时白白重绘。

    性能：QTimer 驱动 ``update()`` 重绘一个 36 px 控件，≈30 fps，开销可忽略。
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """初始化转盘的全部动画状态（此时不启动定时器）。

        三个速度变量各司其职，刻意分开：

        * ``_angle``：当前角度，绘制用；
        * ``_speed``：**当前**角速度，由 ``_tick`` 逐拍逼近目标；
        * ``_target_speed``：**目标**角速度，只有播放态切换才改。

        把「想要的速度」和「此刻的速度」拆开，是缓停/渐入能实现的前提 ——
        只有一个变量的话，暂停就得直接归零，转盘会瞬间冻住。

        ``setTimerType(Qt.CoarseTimer)``：默认的 ``PreciseTimer`` 会为了毫秒级精度穿透系统省电策略，而这里只是个 30 fps 的装饰性旋转，粗定时器足够，CPU 占用能低一个台阶。
        """
        super().__init__(parent)
        self.setFixedSize(SPIN_COVER_SIZE, SPIN_COVER_SIZE)
        self._angle = 0.0            # 当前旋转角（度）
        self._speed = 0.0            # 当前角速度（度/秒），缓停/渐起都靠它
        self._target_speed = 0.0     # 目标角速度：播放中 = SPIN_SPEED_DPS，否则 0
        self._pixmap: Optional[QPixmap] = None
        self._timer = QTimer(self)
        self._timer.setInterval(SPIN_TICK_MS)
        self._timer.setTimerType(Qt.CoarseTimer)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------ 数据

    def set_cover(self, data: Optional[bytes | bytearray]) -> None:
        """用当前曲目的封面字节（内嵌图）更新盘面；拿不到就画默认纹理。"""
        pixmap = QPixmap()
        if data and isinstance(data, (bytes, bytearray)) and pixmap.loadFromData(bytes(data)):
            self._pixmap = pixmap
        else:
            self._pixmap = None
        self.update()

    def set_spinning(self, spinning: bool) -> None:
        """播放态切换：``True`` 渐入匀速旋转，``False`` 缓停。"""
        self._target_speed = SPIN_SPEED_DPS if spinning else 0.0
        if spinning:
            self.resume()
        else:
            self._maybe_stop_timer()

    def suspend(self) -> None:
        """窗口隐藏时停表（不清角度，恢复时从原角度继续）。"""
        self._timer.stop()

    def resume(self) -> None:
        """需要转动时恢复定时器（正在旋转或刚切到播放态）。"""
        if self._target_speed > 0.0 and not self._timer.isActive():
            self._timer.start()

    # ------------------------------------------------------------ 动画

    def _tick(self) -> None:
        # 指数趋近目标速度：起转渐入、停止渐出（"缓停"，不瞬间冻结）
        """定时器每拍：逼近目标速度、推进角度、重绘。

        核心是这行指数趋近：

        ``self._speed += (self._target_speed - self._speed) * 0.22``

        系数 0.22 让速度在约 10 拍（≈330 ms）内收敛到目标 ——
        起转有「马达带起来」的渐入感，暂停有「唱片惯性滑停」的缓出感。
        换成线性加减速，起停都会是硬切，看着很廉价。

        停止判定放在角度推进**之前**：``_target_speed <= 0`` 且 ``|_speed| < 1``
        （每秒不到 1 度，肉眼已看不出）就归零、停表、补一次重绘收尾。
        少了这次补绘，最后一帧会停在「还有 0.8 度没转完」的角度上。

        ``% 360.0`` 保证角度不无限增长 —— 长时间播放后 ``rotate()`` 拿到上亿度，浮点精度会开始掉，边缘出现锯齿。
        """
        self._speed += (self._target_speed - self._speed) * 0.22
        if self._target_speed <= 0.0 and abs(self._speed) < 1.0:
            self._speed = 0.0
            self._timer.stop()
            if abs(self._angle - round(self._angle)) < 360.0:
                self.update()
            return
        self._angle = (self._angle + self._speed * (SPIN_TICK_MS / 1000.0)) % 360.0
        self.update()

    def _maybe_stop_timer(self) -> None:
        """目标速度为 0 且已基本停转时停表；仍在滑行则让 ``_tick`` 收尾。"""
        if self._target_speed <= 0.0 and abs(self._speed) < 1.0:
            self._speed = 0.0
            self._timer.stop()

    # ------------------------------------------------------------ 绘制

    def paintEvent(self, _event) -> None:  # noqa: N802
        """绘制黑胶盘面：深色圆盘 → 旋转坐标系 → 环纹 / 封面 → 中心孔。

        结构上分成「不旋转」和「旋转」两层：

        * 盘体与外圈描线在 ``save()`` 之前画，不随角度转；
        * ``translate(center) + rotate(angle)`` 之后画环纹、封面、标记点，全部跟随。
        最后 ``restore()`` 退回原坐标系再画中心孔 —— 孔在盘心，转不转都是同一个圆。

        两条分支的用途：

        * **有封面**：``setClipPath`` 裁成圆形再 ``drawPixmap``，否则方形封面会盖住盘面；画完立刻 ``setClipping(False)``，不然后面所有绘制都被圆形裁掉。
        * **无封面**：中心填 ``SURFACE_ACTIVE`` 当唱片标签，另在 ``radius*0.72`` 处画一枚高亮标记点。这枚点是关键的「在转」证据 —— 环纹是同心圆，旋转时**完全看不出变化**，没有标记点用户会以为卡住了。

        中心孔半径取 ``max(2.0, radius*0.14)``：36 px 盘面上 5 px 的孔，再小就被抗锯齿吃掉变成一个脏点。
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        side = float(min(self.width(), self.height()))
        radius = side / 2.0 - 0.5
        center = QPointF(self.width() / 2.0, self.height() / 2.0)

        # ---- 盘体：深色圆盘 + 边缘描线 ----
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(theme.BG_BASE))
        painter.drawEllipse(center, radius, radius)
        painter.setPen(QPen(QColor(theme.LINE), 1.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(center, radius - 0.5, radius - 0.5)

        painter.save()
        painter.translate(center)
        painter.rotate(self._angle)

        # ---- 环纹：两圈主题色细环（黑胶沟槽的示意）----
        groove_color = QColor(theme.ACCENT)
        groove_color.setAlpha(70)
        groove = QPen(groove_color)
        groove.setWidthF(1.0)
        painter.setPen(groove)
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QPointF(0.0, 0.0), radius * 0.80, radius * 0.80)
        painter.drawEllipse(QPointF(0.0, 0.0), radius * 0.60, radius * 0.60)

        # ---- 盘面中央的封面（随盘旋转）----
        cover_radius = radius * SPIN_COVER_RATIO
        if self._pixmap is not None and not self._pixmap.isNull():
            clip = QPainterPath()
            clip.addEllipse(QPointF(0.0, 0.0), cover_radius, cover_radius)
            painter.setClipping(True)
            painter.setClipPath(clip)
            source = QRectF(self._pixmap.rect())
            target = QRectF(-cover_radius, -cover_radius, cover_radius * 2.0, cover_radius * 2.0)
            painter.drawPixmap(target, self._pixmap, source)
            painter.setClipping(False)
            # 封面外缘压一圈细环，和盘面区分
            painter.setPen(QPen(QColor(theme.LINE), 1.0))
            painter.setBrush(Qt.NoBrush)
            painter.drawEllipse(QPointF(0.0, 0.0), cover_radius, cover_radius)
        else:
            # 默认唱片纹理：中心标签区 + 一枚随盘旋转的高亮标记点
            painter.setPen(Qt.NoPen)
            label_color = QColor(theme.SURFACE_ACTIVE)
            painter.setBrush(label_color)
            painter.drawEllipse(QPointF(0.0, 0.0), cover_radius, cover_radius)
            marker = QColor(theme.ACCENT)
            marker.setAlpha(200)
            painter.setBrush(marker)
            painter.drawEllipse(
                QPointF(radius * 0.72, 0.0), max(1.2, radius * 0.09), max(1.2, radius * 0.09)
            )
        painter.restore()

        # ---- 中心孔 ----
        hole = QColor(theme.BG_BASE)
        painter.setPen(QPen(QColor(theme.LINE), 1.0))
        painter.setBrush(hole)
        hole_r = max(2.0, radius * 0.14)
        painter.drawEllipse(center, hole_r, hole_r)


class MiniPlayerWindow(QWidget):
    """迷你形态：标题栏 + 进度 + 全套播放控制 + 三行歌词 + 透明度。"""

    playRequested = Signal()
    pauseRequested = Signal()
    stopRequested = Signal()
    prevRequested = Signal()
    nextRequested = Signal()
    seekRequested = Signal(int)
    volumeChanged = Signal(float)
    modeChanged = Signal(str)
    playlistRequested = Signal()
    viewModeToggled = Signal()
    closeRequested = Signal()

    def __init__(self, settings, lyrics_panel, parent: Optional[QWidget] = None):
        """装配整个迷你窗（不接触任何播放器对象）。

        **构造期绝不新建引擎**：这里不 ``import seqaudio.player``，所有操作都靠信号外发，由主窗口转给同一个 ``PlayerBridge``。否则打开迷你窗就会开出第二条播放链，两个引擎抢同一个声卡设备。

        几个必要设置：

        * ``FramelessWindowHint | Window``：去掉系统标题栏，靠自绘卡片做圆角；
        * ``WA_TranslucentBackground``：卡片圆角外必须是透明的，否则四角是黑块；
        * ``setFixedSize``：迷你窗不支持拉伸 —— 内部五行布局的高度是硬算的，拉伸只会让控件之间出现空档。

        发光用 ``QGraphicsDropShadowEffect`` + ``QPropertyAnimation`` 循环改 ``blurRadius``（12↔30，2.4 s，``InOutSine``）：正弦缓动让呼吸不过冲，线性缓动会在端点有明显的停顿感。
        偏移设为 ``(0, 0)`` —— 有偏移就成了投影，不是四周均匀的外发光。

        结尾四步的顺序不能乱：先 ``apply_opacity`` 把上次的透明度还原，再 ``refresh_theme`` 上色（它会遍历所有按钮 ``update()``），然后 ``set_track(None)`` / ``set_state('IDLE')`` 落到空态。
        """
        super().__init__(parent)
        self.settings = settings
        self.lyrics_panel = lyrics_panel

        self._state = "IDLE"
        self._mode = "sequential"
        self._track: Optional[dict] = None
        self._total_ms = 0
        self._position_ms = 0
        self._volume_db = 0.0
        self._volume_mode = "bypass"
        self._enabled = True
        self._nav_enabled = False
        self._dragging_slider = False
        self._drag_origin = QPoint()
        self._dragging = False

        self.setObjectName("miniPlayer")
        self.setWindowTitle(i18n.tr("ui_mini_title"))
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(MINI_WIDTH, MINI_HEIGHT)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(CARD_MARGIN, CARD_MARGIN, CARD_MARGIN, CARD_MARGIN)
        outer.setSpacing(0)
        self.card = _Card(self)
        self.card.setObjectName("miniCard")
        outer.addWidget(self.card)

        self._shadow = QGraphicsDropShadowEffect(self.card)
        self._shadow.setBlurRadius(18.0)
        self._shadow.setOffset(0.0, 0.0)
        self._shadow.setColor(self._glow_color(120))
        self.card.setGraphicsEffect(self._shadow)

        self._glow = QPropertyAnimation(self._shadow, b"blurRadius", self)
        self._glow.setDuration(2400)
        self._glow.setStartValue(12.0)
        self._glow.setEndValue(30.0)
        self._glow.setEasingCurve(QEasingCurve.InOutSine)
        self._glow.setLoopCount(-1)

        inner = QVBoxLayout(self.card)
        inner.setContentsMargins(10, 8, 10, 8)
        inner.setSpacing(4)
        inner.addLayout(self._build_title_row())
        inner.addLayout(self._build_progress_row())
        inner.addLayout(self._build_controls_row())
        inner.addLayout(self._build_lyrics())
        inner.addLayout(self._build_opacity_row())

        self._opacity = OPACITY_DEFAULT
        self.apply_opacity(int(getattr(settings, "playback_mini_opacity", OPACITY_DEFAULT) or OPACITY_DEFAULT))
        self.refresh_theme()
        self.set_track(None)
        self.set_state("IDLE")
        self.update_lyrics()

    # ------------------------------------------------------------ 构建

    def _glow_color(self, alpha: int) -> QColor:
        """把主题强调色包成指定 alpha 的 ``QColor``，供阴影/发光使用。

        ``max(0, min(255, alpha))`` 是硬性钳制：``setAlpha`` 超出 0–255 时 Qt 会按位截断（比如 300 → 44），颜色会莫名其妙变透明，而不是报错。
        """
        color = QColor(theme.ACCENT)
        color.setAlpha(max(0, min(255, int(alpha))))
        return color

    def _build_title_row(self) -> QHBoxLayout:
        """标题行：转盘封面 + 曲名（可伸缩） + 最小化/还原/关闭。

        **转盘放最左**：36 px 的圆是这一行唯一能提供「正在播放」动感的元素，放在文字左侧符合从左到右的阅读起点。

        曲名用 ``addWidget(..., 1)`` 吃掉剩余宽度，并显式 ``setMinimumWidth(0)``
        —— 默认 ``QLabel`` 的最小宽度等于它的 sizeHint，长曲名会把右边三个按钮挤出窗口。置 0 后它才肯被压缩，截断交给绘制阶段。

        三个窗口按钮 26 px，比控制区的 30 px 更小：它们不是播放操作，视觉权重应该低于控制区，也不该诱导误触。
        ``btn_max`` 实际发的是 ``viewModeToggled`` —— 迷你窗没有真正的「最大化」，那个键的含义是「切回主窗口」。
        """
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 0, 0)
        row.setSpacing(6)
        # 左上角旋转封面（v1.8.2）：黑胶转盘，播放中匀速旋转
        self.spin_cover = _SpinCover()
        row.addWidget(self.spin_cover, 0, Qt.AlignVCenter)
        self.title_label = QLabel(i18n.tr_text("未在播放"))
        self.title_label.setObjectName("miniTitle")
        font = QFont(self.title_label.font())
        font.setBold(True)
        font.setPixelSize(13)
        self.title_label.setFont(font)
        self.title_label.setMinimumWidth(0)
        row.addWidget(self.title_label, 1)

        self.btn_min = _IconButton("min", 26, tip=i18n.tr("ui_mini_minimize"))
        self.btn_max = _IconButton("max", 26, tip=i18n.tr("ui_mini_maximize"))
        self.btn_close = _IconButton("close", 26, tip=i18n.tr("ui_mini_close"))
        self.btn_min.clicked.connect(self.showMinimized)
        self.btn_max.clicked.connect(self.viewModeToggled.emit)
        self.btn_close.clicked.connect(self.closeRequested.emit)
        for button in (self.btn_min, self.btn_max, self.btn_close):
            row.addWidget(button)
        return row

    def _build_progress_row(self) -> QHBoxLayout:
        """进度行：可点击跳转的滑杆 + ``mm:ss / mm:ss`` 时间。

        滑杆内部量程固定为「毫秒」（``set_maximum`` 由 ``_refresh_progress`` 设成总时长），不归一化到 0–1000。这样 ``value`` 直接就是毫秒，省掉一层比例换算，也避免短曲目下精度不足（3 s 的歌用 1000 格只有 3 ms 分辨率）。
        初始给的 ``setRange(0, 1000)`` 只是占位，防止构造到第一次 ``set_track`` 之间出现 ``max == min`` 的退化区间。

        三处滑动信号分工不同：``jumpRequested`` 是点击跳转、``sliderPressed/Released`` 是拖动开始/结束（拖动期间冻结位置轮询）。
        时间字号 10 px，是这一屏里最小的文字 —— 它是参考信息，不该抢曲名的注意力。
        """
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(6)
        self.progress = _SeekSlider(Qt.Horizontal)
        self.progress.setObjectName("miniProgress")
        self.progress.setRange(0, 1000)
        self.progress.setValue(0)
        self.progress.setCursor(Qt.PointingHandCursor)
        self.progress.jumpRequested.connect(self._on_seek_jump)
        self.progress.sliderPressed.connect(self._on_slider_pressed)
        self.progress.sliderReleased.connect(self._on_slider_released)
        self.time_label = QLabel("00:00 / 00:00")
        self.time_label.setObjectName("miniTime")
        time_font = QFont(self.time_label.font())
        time_font.setPixelSize(10)
        self.time_label.setFont(time_font)
        row.addWidget(self.progress, 1)
        row.addWidget(self.time_label)
        return row

    def _build_controls_row(self) -> QHBoxLayout:
        """控制行：主操作键居中偏左，音量图标 + 滑杆贴右。

        **播放键 38 px 且 accent**：七个键里唯一带实心底色的，尺寸也比别人大 8 px，让「按哪儿播」不需要找。

        顺序是「视图 / 上一首 / 播放 / 停止 / 下一首 / 模式 / 列表」，刻意把停止键留在播放键右侧而不是最右 —— 高频操作挤在一起，低频的列表与模式往外放。

        中间 ``addStretch(1)`` 把音量区推到右端：没有它，音量会紧贴列表键，两个功能不同的区块糊在一起。

        音量滑杆量程 ``-60*VOLUME_SCALE .. 0``，与主窗口共用 ``VOLUME_SCALE`` 换算常数 —— 两边刻度必须一致，否则同一个 0 dB 在迷你窗和主条上滑杆位置不同，用户会以为音量被改了。
        """
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(4)
        self.btn_view = _IconButton("view", 30, tip=i18n.tr("ui_view_main"))
        self.btn_prev = _IconButton("prev", 30, tip=i18n.tr("ui_mini_prev"))
        self.btn_play = _IconButton("play", 38, accent=True, tip=i18n.tr("ui_mini_play"))
        self.btn_stop = _IconButton("stop", 30, tip=i18n.tr("ui_mini_stop"))
        self.btn_next = _IconButton("next", 30, tip=i18n.tr("ui_mini_next"))
        self.btn_mode = _IconButton("mode_seq", 30, tip=i18n.tr("ui_mini_mode"))
        self.btn_playlist = _IconButton("list", 30, tip=i18n.tr("ui_playlist"))
        self.btn_view.clicked.connect(self.viewModeToggled.emit)
        self.btn_prev.clicked.connect(self.prevRequested.emit)
        self.btn_play.clicked.connect(self._on_play_clicked)
        self.btn_stop.clicked.connect(self.stopRequested.emit)
        self.btn_next.clicked.connect(self.nextRequested.emit)
        self.btn_mode.clicked.connect(self.cycle_mode)
        self.btn_playlist.clicked.connect(self.playlistRequested.emit)
        for button in (self.btn_view, self.btn_prev, self.btn_play,
                       self.btn_stop, self.btn_next, self.btn_mode, self.btn_playlist):
            row.addWidget(button)
        row.addStretch(1)

        self.btn_volume = _IconButton("volume", 24, tip=i18n.tr("ui_mini_volume"))
        self.btn_volume.clicked.connect(self._toggle_mute)
        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setObjectName("miniVolume")
        self.volume_slider.setRange(-60 * VOLUME_SCALE, 0)
        self.volume_slider.setValue(0)
        self.volume_slider.setFixedWidth(92)
        self.volume_slider.setToolTip(i18n.tr("ui_mini_volume"))
        self.volume_slider.valueChanged.connect(self._on_volume_slider)
        row.addWidget(self.btn_volume)
        row.addWidget(self.volume_slider)
        return row

    def _build_lyrics(self) -> QVBoxLayout:
        """三行歌词容器（``LYRIC_LINES`` 行空标签，内容由 ``update_lyrics`` 填）。

        ``_lines`` 与本控件不互相持有：这里**先建好标签**，再由 ``update_lyrics()`` 从 ``PlayerLyricsPanel`` 读当前行号 —— 全局只有一个歌词数据源，LRC 解析、偏移、联网结果天然同步。

        每行 ``setMinimumHeight(24)``：不设的话空行高度会塌到 0，歌词从三行变一行时整个窗口的布局会跳一下。
        居中对齐（``AlignHCenter``）：歌词是朗读性质的文本，居中比左对齐更稳。
        """
        box = QVBoxLayout()
        box.setContentsMargins(8, 2, 8, 0)
        box.setSpacing(0)
        self.lyric_labels: list[QLabel] = []
        for _ in range(LYRIC_LINES):
            label = QLabel("")
            label.setAlignment(Qt.AlignHCenter | Qt.AlignVCenter)
            label.setMinimumHeight(24)
            box.addWidget(label)
            self.lyric_labels.append(label)
        return box

    def _build_opacity_row(self) -> QHBoxLayout:
        """透明度行：说明文字 + 滑杆 + 百分比读数。

        范围 ``10..100``（不放到 0）：全透明等于窗口彻底消失且无法再点回来，用户会以为程序崩了。下限 10% 还能看见轮廓。

        两个连接刻意分开：``valueChanged`` → ``_on_opacity_changed`` 即时生效（拖动时实时看效果），``sliderReleased`` → ``_persist_opacity`` 只在松手时写盘。若把落盘也挂在 ``valueChanged`` 上，拖一次滑杆会触发几十次 ``settings.save()``。

        滑杆固定 110 px：透明度是「调完就不太动」的设置项，不该按比例吃掉宽度。
        """
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(6)
        self.opacity_label = QLabel(i18n.tr("ui_mini_opacity"))
        self.opacity_label.setObjectName("miniHint")
        font = QFont(self.opacity_label.font())
        font.setPixelSize(10)
        self.opacity_label.setFont(font)
        self.opacity_slider = QSlider(Qt.Horizontal)
        self.opacity_slider.setObjectName("miniOpacity")
        self.opacity_slider.setRange(OPACITY_MIN, OPACITY_MAX)
        self.opacity_slider.setValue(OPACITY_DEFAULT)
        self.opacity_slider.setFixedWidth(110)
        self.opacity_slider.valueChanged.connect(self._on_opacity_changed)
        self.opacity_slider.sliderReleased.connect(self._persist_opacity)
        self.opacity_value = QLabel(f"{OPACITY_DEFAULT}%")
        self.opacity_value.setObjectName("miniHint")
        self.opacity_value.setFont(font)
        row.addWidget(self.opacity_label)
        row.addWidget(self.opacity_slider)
        row.addWidget(self.opacity_value)
        row.addStretch(1)
        return row

    # ------------------------------------------------------------ 播放控制

    def _on_play_clicked(self) -> None:
        """播放键：按当前状态决定发播放还是暂停。

        只有 ``PLAYING`` 才算「正在播」，其余（``IDLE`` / ``PAUSED`` / ``STOPPED`` /``LOADING``）都发 ``playRequested`` —— 暂停后再按要能继续，``LOADING``（正在开流）时再按一次也应该继续等待而不是取消。
        """
        if self._state == "PLAYING":
            self.pauseRequested.emit()
        else:
            self.playRequested.emit()

    def _on_seek_jump(self, value: int) -> None:
        """点击进度条：先把本地位置**立即**改成目标值再发信号。

        顺序不能颠倒。``seekRequested`` 是异步的：引擎要重开解码器、输出缓冲要重新填充，从发出到 ``positionChanged`` 回报可能几十毫秒。
        不作本地预置，用户会看到滑杆「跳过去又弹回原处再跳过去」。
        """
        self._position_ms = int(value)
        self._refresh_progress()
        self.seekRequested.emit(int(value))

    def _on_slider_pressed(self) -> None:
        """开始拖动：置位闸门。

        拖动期间 ``_refresh_progress`` 会跳过 ``setValue``，否则播放器每 100 ms 回报一次真实位置，会把用户正拖着的 handle 拽回去 —— 手感上像滑杆在「打架」。
        """
        self._dragging_slider = True

    def _on_slider_released(self) -> None:
        """松手：解除闸门并发出最终位置。

        闸门先置 ``False`` 再发信号，这样紧跟其后的位置回报就能正常刷新滑杆。
        这里发的是松手时的实测 ``value``（用户可能拖动过程中没经过 ``jumpRequested``），与点击跳转走同一条 ``seekRequested`` 通路。
        """
        self._dragging_slider = False
        self.seekRequested.emit(int(self.progress.value()))

    def _on_volume_slider(self, value: int) -> None:
        """音量滑杆 → dB 并外发。

        滑杆整数除以 ``VOLUME_SCALE`` 得到 dB，浮点运算放在这里做一次 —— 滑杆本身只能存整数，若把 dB 直接映射成整数刻度，1 dB 的步进会覆盖很宽的一段像素，微调时手感很糙。
        """
        db = float(value) / float(VOLUME_SCALE)
        self._volume_db = db
        self.volumeChanged.emit(db)

    def _toggle_mute(self) -> None:
        """静音键：在 0 dB 与 -60 dB 之间来回切。

        **不用 0 / -∞**：滑杆下界就是 -60 dB，写 -∞ 会让滑杆被迫夹到边界，读数与按钮状态对不上。而且 0 dB 在本项目里是「旁路」（不经过增益级），不是「最大音量」—— 拿它当静音对照值语义就错了。

        判据用 ``<= -59.5`` 而非 ``== -60``：滑杆换算回 dB 有浮点误差，严格等于会漏判，按钮图标就卡在「静音」状态回不去。
        """
        if self._volume_db <= -59.5:
            self.set_volume(0.0)
            self.volumeChanged.emit(0.0)
        else:
            self.set_volume(-60.0)
            self.volumeChanged.emit(-60.0)

    def cycle_mode(self) -> None:
        """循环切换播放模式：顺序 → 随机 → 单曲 → 列表 → 顺序。

        ``MODES.index`` 包在 ``try/except ValueError`` 里：``self._mode`` 可能被外部赋成后端返回的未知值（配置来自旧版本），此时退回从头开始，而不是抛异常把整个界面拖崩。
        """
        try:
            index = MODES.index(self._mode)
        except ValueError:
            index = 0
        self.set_mode(MODES[(index + 1) % len(MODES)])
        self.modeChanged.emit(self._mode)

    # ------------------------------------------------------------ 状态同步（主窗口调用）

    def set_state(self, state: str) -> None:
        """同步播放态（主窗口的 ``stateChanged`` 会调到这里）。

        ``LOADING`` 也算「正在播」：正在开流时按钮应该显示暂停图标 —— 此时按下去的真实含义是「别等了」，而显示播放图标会让人以为按下无效。

        改 ``icon_key`` 后必须 ``update()``：自绘控件不认识「属性变了」这件事，没有这次重绘，图标要等下一个偶发重绘才换。

        ``spin_cover.set_spinning(playing)`` 让转盘跟随播放态 —— 这是迷你窗唯一的「动效即状态」反馈，比按钮图标更容易被余光捕捉到。
        """
        self._state = str(state or "IDLE")
        playing = self._state in ("PLAYING", "LOADING")
        self.btn_play.icon_key = "pause" if playing else "play"
        self.btn_play.setToolTip(i18n.tr("ui_mini_pause" if playing else "ui_mini_play"))
        self.btn_play.update()
        # 转盘跟随播放态：播放中匀速旋转，暂停/停止/无曲目缓停（v1.8.2）
        self.spin_cover.set_spinning(playing)
        self._refresh_enabled()

    def set_track(self, track: Optional[dict]) -> None:
        """切换当前曲目：更新标题、总时长、转盘封面。

        标题的三级降级：``title`` 标签 → 文件名（从 ``path`` 剥目录与扩展名）→
        「未在播放」。两种目录分隔符都切一遍（反斜杠与 ``/``），因为标签里的
        路径可能来自另一台机器的 Windows 或 macOS。

        tooltip 拼 ``标题 · 艺术家 · 专辑``，空字段直接过滤掉，不留「 · 」这种空串。

        时长兼容两种字段：``duration_ms`` 优先，回退到浮点秒 ``duration`` ×1000
        —— 主窗口的曲目字典历史上有过两种写法，这里两种都认。

        封面直接取字典里的 ``cover`` 字节（主窗口在 ``trackChanged`` 里已从内嵌图
        读出，与 ``PlayerBar`` 同源同拍）。拿不到就给 ``None``，转盘自己画默认纹理
        —— 这里不做 IO，否则切歌会在 UI 线程上读文件。
        """
        self._track = dict(track) if isinstance(track, dict) else None
        if self._track:
            title = str(self._track.get("title") or "").strip()
            if not title:
                path_text = str(self._track.get("path") or "")
                title = path_text.rsplit("\\", 1)[-1].rsplit("/", 1)[-1]
                title = title.rsplit(".", 1)[0] if "." in title else title
            artist = str(self._track.get("artist") or "").strip()
            album = str(self._track.get("album") or "").strip()
            self.title_label.setText(title or i18n.tr_text("未在播放"))
            self.title_label.setToolTip(" · ".join(p for p in (title, artist, album) if p))
            duration_ms = int(self._track.get("duration_ms") or 0)
            if duration_ms <= 0:
                duration_ms = int(round(float(self._track.get("duration") or 0.0) * 1000.0))
            self._total_ms = max(0, duration_ms)
            # 转盘封面：主窗口在 trackChanged 里已把内嵌封面字节放进 "cover"
            # （与 PlayerBar 同源同拍），拿不到就画默认唱片纹理
            cover = self._track.get("cover")
            self.spin_cover.set_cover(cover if isinstance(cover, (bytes, bytearray)) else None)
        else:
            self.title_label.setText(i18n.tr_text("未在播放"))
            self.title_label.setToolTip("")
            self._total_ms = 0
            self._position_ms = 0
            self.spin_cover.set_cover(None)
        self._refresh_progress()
        self._refresh_enabled()

    def set_position(self, ms: int, total: Optional[int] = None) -> None:
        """更新播放位置（由 ``positionChanged`` 驱动）。

        ``total`` 是可选参数：多数回报会同时给总长，但停止/切歌瞬间可能只给位置。
        只在 ``total > 0`` 时才覆盖 —— 有解码器对未知长度会报 0，直接采纳会把进度条压成 ``max == 0`` 然后弹回起点。

        ``max(0, ms)`` 防负值：某些输出后端在 seek 瞬间会回报一个负的已播帧数。
        """
        if total is not None and int(total) > 0:
            self._total_ms = int(total)
        self._position_ms = max(0, int(ms or 0))
        self._refresh_progress()

    def set_volume(self, db: float) -> None:
        """同步音量到滑杆（不反向触发信号）。

        ``blockSignals`` 是必须的：``setValue`` 会发 ``valueChanged``，不屏蔽就会把主窗口刚下发的值再发回去，形成一个回声环，而且拖动时会把引擎的平滑音量斜坡打断。

        按钮图标按 ``<= -59.5`` 切换 volume/mute，判据与 ``_toggle_mute`` 保持一致 —— 两处阈值不同步的话，按一下静音键图标不会变。
        """
        self._volume_db = float(db)
        self.volume_slider.blockSignals(True)
        self.volume_slider.setValue(int(round(self._volume_db * VOLUME_SCALE)))
        self.volume_slider.blockSignals(False)
        self.btn_volume.icon_key = "mute" if self._volume_db <= -59.5 else "volume"
        self.btn_volume.update()

    def set_volume_mode(self, mode: str) -> None:
        """记录音量模式（``bypass`` / ``integer`` 等）。

        这里只存不用：迷你窗没有增益级的展示位，但主窗口在切回主界面时会读它，用来判断是否需要提示「整数通路下 EQ 已旁路」。
        """
        self._volume_mode = str(mode or "bypass")

    def set_mode(self, mode: str) -> None:
        """设置播放模式：更新图标与 tooltip。

        非法值一律归到 ``sequential`` —— 模式来自配置或后端回声，历史配置里可能有已下线的模式名，直接拿去索引 ``_MODE_ICON`` 会 ``KeyError``。
        """
        value = str(mode or "sequential")
        if value not in MODES:
            value = "sequential"
        self._mode = value
        self.btn_mode.icon_key = _MODE_ICON[value]
        self.btn_mode.setToolTip(i18n.tr(f"ui_mini_mode_{value}"))
        self.btn_mode.update()

    def set_playback_enabled(self, enabled: bool) -> None:
        """总开关：有没有可播放的曲目/引擎就绪。

        与 ``set_nav_enabled`` 分开，因为两者来源不同：这个由引擎状态决定，那个由「当前列表里有没有下一首/上一首」决定。合成一个布尔会让单曲列表也点亮上下首按钮，按下去没反应。
        """
        self._enabled = bool(enabled)
        self._refresh_enabled()

    def set_nav_enabled(self, enabled: bool) -> None:
        """上下首按钮是否可用（取决于列表里是否真有相邻曲目）。

        两者最终在 ``_refresh_enabled`` 里按「与」合成 —— 拆开保存是因为它们的更新时机完全不同，外部每次只会改其中一个。
        """
        self._nav_enabled = bool(enabled)
        self._refresh_enabled()

    def current_state(self) -> str:
        """读当前播放态。

        主窗口在切回主界面时会用它对齐主条的按钮图标 —— 迷你窗里暂停了、切回去主条也该显示播放图标，不能各记一份。
        """
        return self._state

    def current_mode(self) -> str:
        """读当前模式。

        同理：迷你窗切过模式后主条的图标要跟上，以最后一次操作为准。
        """
        return self._mode

    def volume_db(self) -> float:
        """读当前音量（dB）。

        切回主界面时用它回填主条滑杆 —— 迷你窗是「同一个播放器的另一张脸」，音量状态必须两边一致。
        """
        return self._volume_db

    def _refresh_progress(self) -> None:
        """按本地缓存的位置/总长刷新滑杆与时间文本。

        ``total = max(1, self._total_ms)``：``setMaximum(0)`` 会让滑杆进入「无范围」状态、handle 消失，看着像坏了。给 1 至少能显示一个空槽。

        拖动期间跳过 ``setValue``（``_dragging_slider`` 闸门）—— 否则播放器每 100 ms 一次的位置回报会把用户正拖着的 handle 拽回去。

        ``min(max(0, pos), total)`` 双重钳制：seek 瞬间位置可能略超总长，不夹住 handle 会甩到槽外。

        时间文本无论是否拖动都刷 —— 它是读数，不该因为拖动而冻结。
        """
        total = max(1, self._total_ms)
        self.progress.setMaximum(total)
        if not self._dragging_slider:
            self.progress.setValue(min(max(0, self._position_ms), total))
        self.time_label.setText(
            f"{format_mmss(self._position_ms)} / {format_mmss(self._total_ms)}"
        )

    def _refresh_enabled(self) -> None:
        """按当前状态统一刷新所有控件的可用性（唯一的收口点）。

        五组判据刻意不同：

        * 播放键：只看总开关（暂停中也要能按）；
        * 停止键：总开关 **且** 不在 ``IDLE`` —— 没有曲目时停止是无意义操作；
        * 上下首：总开关 **且** 列表里真有相邻曲目；
        * 进度条：总开关 **且** 当前有曲目；
        * 音量：只看总开关（没曲目也该能预调音量）。

        集中在单个方法里算，是为了避免「三个地方各改一个按钮」导致状态打架 —— ``set_state`` / ``set_track`` / ``set_playback_enabled`` / ``set_nav_enabled`` 全都只改字段然后调这里。
        """
        playable = self._enabled
        self.btn_play.setEnabled(playable)
        self.btn_stop.setEnabled(playable and self._state not in ("IDLE", ""))
        for button in (self.btn_prev, self.btn_next):
            button.setEnabled(playable and self._nav_enabled)
        self.progress.setEnabled(playable and self._track is not None)
        self.volume_slider.setEnabled(playable)

    # ------------------------------------------------------------ 透明度

    def apply_opacity(self, value: int) -> None:
        """设置窗口透明度（0–100 的整数百分比）。

        先钳制到 ``OPACITY_MIN..OPACITY_MAX``：配置里可能存着 0（旧版本允许），直接设 0 会让窗口彻底不可见且无法再点开设置。

        回填滑杆时 ``blockSignals`` 包住 ``setValue``，否则会递归触发 ``_on_opacity_changed`` → ``apply_opacity`` → ``setValue``。

        ``setWindowOpacity`` 包在 ``try/except`` 里：个别平台/合成器对整窗透明支持不完整，调用可能失败。透明度是装饰功能，不该因为平台差异把整个构造路径打断 —— 所以这里吞掉异常，退化成不透明也能用。
        """
        value = max(OPACITY_MIN, min(OPACITY_MAX, int(value)))
        self._opacity = value
        self.opacity_slider.blockSignals(True)
        self.opacity_slider.setValue(value)
        self.opacity_slider.blockSignals(False)
        self.opacity_value.setText(f"{value}%")
        try:
            self.setWindowOpacity(value / 100.0)
        except Exception:  # noqa: BLE001 - 个别平台不支持，不能因此崩
            pass

    def _on_opacity_changed(self, value: int) -> None:
        """滑杆回调：直接转给 ``apply_opacity``。

        单独留一层而不是把 ``apply_opacity`` 直连信号，是为了让「外部调用」和「用户拖动」走同一条入口 —— 这样 ``apply_opacity`` 里的 ``blockSignals`` 回填逻辑只需要维护一份。
        """
        self.apply_opacity(int(value))

    def _persist_opacity(self) -> None:
        """把透明度写进设置（只在滑杆松手时调）。

        不挂在 ``valueChanged`` 上：拖一次滑杆会发几十次信号，每次都 ``settings.save()`` 就是把配置文件反复重写几十遍。

        ``OSError`` 吞掉：只读目录、磁盘满、权限不足都可能让落盘失败，但透明度存不进去不该弹窗打断用户听歌。
        """
        try:
            self.settings.playback_mini_opacity = int(self._opacity)
            self.settings.save()
        except OSError:
            pass

    # ------------------------------------------------------------ 歌词

    def update_lyrics(self) -> None:
        """从歌词面板同步三行歌词（当前行居中）。

        数据源是 ``PlayerLyricsPanel._lines / _current`` —— **同一个对象**，不是拷贝。迷你窗和主界面共用一份歌词状态，LRC 解析、偏移、联网结果天然一致，不需要任何同步逻辑。

        三行的映射是 ``row = current - 1 + index``：当前行画在**中间**，上一行在上、下一行在下，形成「正在唱的那句居中」的卡拉 OK 式排版。
        ``0 <= row < len(lines)`` 越界时给空串 —— 首行时上一行为空、末行时下一行为空，两侧自然留白。

        无歌词时第一行显示「暂无歌词」并置 ``muted``，其余清空：只在首行留提示，三行都写提示会显得很吵。
        """
        lines = list(getattr(self.lyrics_panel, "_lines", []) or [])
        current = int(getattr(self.lyrics_panel, "_current", -1) or -1)
        if not lines:
            self.lyric_labels[0].setText(i18n.tr("lyr_mini_empty"))
            self._style_lyric(self.lyric_labels[0], active=False, muted=True)
            for label in self.lyric_labels[1:]:
                label.setText("")
            return
        for index, label in enumerate(self.lyric_labels):
            row = current - 1 + index
            text = str(lines[row][1] or "♪") if 0 <= row < len(lines) else ""
            label.setText(text)
            self._style_lyric(label, active=(row == current and row >= 0))

    def _style_lyric(self, label: QLabel, *, active: bool, muted: bool = False) -> None:
        """给单行歌词上样式：当前行加粗放大 + 强调色，其余退灰。

        三档颜色对应三种角色：``muted``（无歌词占位）→ ``FG_MUTE`` 最淡；``active``（正在唱）→ ``ACCENT`` 主题色；其余 → ``FG_DIM``。

        字号 13 / 11 px 配合加粗：当前行靠「更大更亮更粗」三重对比跳出来，只改颜色在浅色主题下对比度不够。

        样式表里带 ``background:transparent`` —— 不带的话 ``QLabel`` 会刷上默认背景色，在自绘卡片上留下一块方块。
        """
        font = QFont(label.font())
        font.setBold(active)
        font.setPixelSize(13 if active else 11)
        label.setFont(font)
        if muted:
            color = theme.FG_MUTE
        elif active:
            color = theme.ACCENT
        else:
            color = theme.FG_DIM
        label.setStyleSheet(f"color:{color}; background:transparent;")

    # ------------------------------------------------------------ 主题 / 语言

    def refresh_theme(self) -> None:
        """整窗重上色（切主题时由主窗口调用）。

        QSS 只管三件事：滑杆的 groove/handle 尺寸与配色、几个文字标签的颜色。卡片圆角与按钮圆底都在各自的 ``paintEvent`` 里画，**QSS 管不到**，所以要另外手动通知：

        * ``_shadow.setColor(_glow_color(120))`` —— 发光颜色跟着主题走；
        * ``card.update()`` + 每个 ``_IconButton`` 的 ``update()`` —— 自绘控件只认重绘命令，不改数据不会自己刷新。

        滑杆 handle 用负 ``margin``（``-4px 0`` / ``-3px 0``）把圆点撑出 3 px 高的细槽，做出「细轨大珠」的 HIFI 质感；不设 margin 的话 handle 会被限制在槽高内，看起来像根竖条。

        末尾 ``update_lyrics()``：歌词颜色是在 ``_style_lyric`` 里按主题常量直接拼的样式表，QSS 刷新不会重跑它。
        """
        self.setStyleSheet(
            f"""
            QWidget#miniPlayer {{ background: transparent; }}
            QLabel#miniTitle {{ color: {theme.FG}; }}
            QLabel#miniTime {{ color: {theme.FG_MUTE}; }}
            QLabel#miniHint {{ color: {theme.FG_MUTE}; }}
            QSlider#miniProgress::groove:horizontal {{
                height: 3px; background: {theme.LINE_SOFT}; border-radius: 1px;
            }}
            QSlider#miniProgress::sub-page:horizontal {{
                background: {theme.ACCENT}; border-radius: 1px;
            }}
            QSlider#miniProgress::handle:horizontal {{
                width: 9px; margin: -4px 0; border-radius: 4px; background: {theme.CYAN};
            }}
            QSlider#miniVolume::groove:horizontal {{
                height: 3px; background: {theme.LINE_SOFT}; border-radius: 1px;
            }}
            QSlider#miniVolume::sub-page:horizontal {{
                background: {theme.CYAN}; border-radius: 1px;
            }}
            QSlider#miniVolume::handle:horizontal {{
                width: 8px; margin: -3px 0; border-radius: 4px; background: {theme.FG_DIM};
            }}
            QSlider#miniOpacity::groove:horizontal {{
                height: 3px; background: {theme.LINE_SOFT}; border-radius: 1px;
            }}
            QSlider#miniOpacity::sub-page:horizontal {{
                background: {theme.ACCENT_DIM}; border-radius: 1px;
            }}
            QSlider#miniOpacity::handle:horizontal {{
                width: 8px; margin: -3px 0; border-radius: 4px; background: {theme.FG_DIM};
            }}
            """
        )
        self._shadow.setColor(self._glow_color(120))
        self.card.update()
        for button in (
            self.btn_view, self.btn_prev, self.btn_play, self.btn_stop,
            self.btn_next, self.btn_mode, self.btn_volume,
            self.btn_min, self.btn_max, self.btn_close,
        ):
            button.update()
        self.update_lyrics()

    def refresh_texts(self) -> None:
        """重刷全部文案（切语言时由主窗口调用）。

        这个项目没有 ``retranslateUi``，所有文本都是构造时一次性写进去的，所以切语言必须手动把每一处重新 ``tr`` 一遍 —— 包括窗口标题、十个 tooltip、透明度标签。

        末尾要重放 ``set_state`` / ``set_mode``：这两处的提示文字是按状态拼的（``ui_mini_pause`` / ``ui_mini_play``、``ui_mini_mode_*``），不走静态列表，只能靠重入一次让它们用新语言重算。

        最后 ``update_lyrics()`` 再补一次：无歌词时的占位文案也是 ``tr`` 出来的。
        """
        self.setWindowTitle(i18n.tr("ui_mini_title"))
        self.btn_view.setToolTip(i18n.tr("ui_view_main"))
        self.btn_prev.setToolTip(i18n.tr("ui_mini_prev"))
        self.btn_next.setToolTip(i18n.tr("ui_mini_next"))
        self.btn_stop.setToolTip(i18n.tr("ui_mini_stop"))
        self.btn_volume.setToolTip(i18n.tr("ui_mini_volume"))
        self.btn_min.setToolTip(i18n.tr("ui_mini_minimize"))
        self.btn_max.setToolTip(i18n.tr("ui_mini_maximize"))
        self.btn_close.setToolTip(i18n.tr("ui_mini_close"))
        self.opacity_label.setText(i18n.tr("ui_mini_opacity"))
        self.set_state(self._state)
        self.set_mode(self._mode)
        self.update_lyrics()

    # ------------------------------------------------------------ 生命周期

    def showEvent(self, event) -> None:  # noqa: N802
        """窗口显示：恢复透明度、启动呼吸发光、让转盘续转。

        **透明度必须在这里重设一次**：某些平台（尤其带合成器的桌面）在窗口隐藏再显示后会把 ``windowOpacity`` 重置成 1.0，用户会发现「迷你窗切回去变成完全不透明了」。同样包 ``try`` 兜住不支持的平台。

        ``if self._glow.state() != Running`` 才 ``start()``： ``showEvent`` 可能连续触发，重复 ``start`` 会打断当前动画，发光变成一抽一抽的。

        ``spin_cover.resume()`` 与 ``hideEvent`` 里的 ``suspend()`` 成对：
        隐藏期间停表省 CPU，重新可见时只有仍在播放才续转（``resume`` 内部自己判 ``_target_speed``）。
        """
        super().showEvent(event)
        try:
            self.setWindowOpacity(self._opacity / 100.0)
        except Exception:  # noqa: BLE001
            pass
        if self._glow.state() != QPropertyAnimation.Running:
            self._glow.start()
        # 转盘：窗口重新可见且在播放时恢复旋转（隐藏期间定时器已停）
        self.spin_cover.resume()

    def hideEvent(self, event) -> None:  # noqa: N802
        """窗口隐藏：停发光、收回阴影、停转盘定时器。

        ``_glow.stop()`` 是必须的：``QPropertyAnimation`` 在窗口不可见时**照旧跑**，白白唤醒事件循环。

        ``setBlurRadius(18.0)`` 把半径归位到静态值：呼吸动画停在 12–30 之间的随机一处，不收回去的话下次显示前那张卡片会带着一个偏大或偏小的光晕。

        ``spin_cover.suspend()`` 只停表、**不清角度** —— 恢复时从原角度接着转，不会看到转盘「跳一下位置」。
        """
        self._glow.stop()
        self._shadow.setBlurRadius(18.0)
        # 转盘停表：窗口不可见时不必重绘（恢复显示时按播放态续转）
        self.spin_cover.suspend()
        super().hideEvent(event)

    # ------------------------------------------------------------ 拖动

    def mousePressEvent(self, event) -> None:  # noqa: N802
        """无边框窗口的拖动起点（左键按住卡片空白处移动窗口）。

        **先判子控件**：点在按钮/滑杆/下拉框上时必须交回基类，否则一按音量滑杆就变成拖窗口，滑杆永远拖不动。这个判断是 ``childAt`` 逐个比对 —— 不能用 ``event.position()`` 是否落在某个矩形里，因为控件之间可能重叠。

        ``_drag_origin`` 记的是「鼠标全局坐标 − 窗口左上角」这个**偏移量**，而不是鼠标坐标本身。移动时用「当前全局坐标 − 偏移量」，窗口才不会在按下瞬间跳到鼠标中心。
        """
        if event.button() == Qt.LeftButton:
            child = self.childAt(event.position().toPoint())
            if isinstance(child, (QAbstractButton, QAbstractSlider, QComboBox)):
                super().mousePressEvent(event)
                return
            self._dragging = True
            self._drag_origin = event.globalPosition().toPoint() - self.pos()
            event.accept()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        """拖动中：按偏移量移动窗口。

        条件里带 ``event.buttons() & Qt.LeftButton``：只用 ``_dragging`` 一个布尔判断的话，拖到窗口外松开、或在别处松开导致 ``mouseReleaseEvent`` 没收到，鼠标再划过窗口时它会自己跟着跑。查实时按键状态能自愈这种情况。
        """
        if self._dragging and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_origin)
            event.accept()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        """松手：结束拖动。

        无条件清 ``_dragging``（不判按键）—— 松手就是要停，留着 ``True`` 会让下一次单纯的鼠标移动把窗口带走。
        """
        self._dragging = False
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802
        """双击卡片空白处 → 切回主窗口。

        同样先排除子控件：双击播放键是「连按两次播放」，不能被解释成切窗口。
        双击的目标区域必须是卡片空白（``childAt`` 不是按钮/滑杆/下拉框），这样「拖标题栏双击」这个通用手势才成立。
        """
        if event.button() == Qt.LeftButton:
            child = self.childAt(event.position().toPoint())
            if not isinstance(child, (QAbstractButton, QAbstractSlider, QComboBox)):
                self.viewModeToggled.emit()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)


__all__ = [
    "MiniPlayerWindow",
    "MINI_WIDTH",
    "MINI_HEIGHT",
    "CARD_MARGIN",
    "CARD_RADIUS",
    "OPACITY_MIN",
    "OPACITY_MAX",
    "OPACITY_DEFAULT",
    "SPIN_COVER_SIZE",
    "SPIN_SPEED_DPS",
    "SPIN_TICK_MS",
]
