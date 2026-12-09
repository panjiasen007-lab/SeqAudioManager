"""玻璃拟态材质：把背景「磨砂」后当作面板底，而不是简单压一层半透明色。

为什么需要这个模块
------------------
半透明面板（``rgba(...)`` 的 QSS 背景）只是让背景色**透上来**，视觉上仍是
一层「有色塑料」：背景里的星点、光斑原样透出，边缘没有散射，看起来既不
「玻璃」也不「磨砂」。真正的玻璃拟态有两个物理特征：

1. **模糊**：透过面板看到的是背景的低频成分（大色块、光晕），不是锐利细节；
2. **边缘光**：面板四周有一圈比内部更亮的高光，来自玻璃厚边的折射。

Qt 没有「背景模糊」这种现成能力（``QGraphicsBlurEffect`` 只能作用于控件
自身的绘制内容，拿不到它背后的窗口像素）。所以这里自己做：

* 取窗口背景的**低频近似**——把背景图缩到 1/8~1/24 再放大，等价于一次
  低通滤波（缩放时 Qt 用双线性采样，缩得越小越糊）。这比逐像素做高斯卷积
  快两个数量级，且在纯色渐变背景上和真高斯几乎看不出差别；
* 按主题亮度决定「磨砂」的加色方式：深色主题往亮的方向提（模拟玻璃自身的
  漫反射），浅色主题往白的方向提；
* 面板用**圆角裁剪**，再沿边缘描一圈 1px 的高光与一圈更暗的外描边，形成
  玻璃的厚度感。

为什么不缓存整张模糊图
----------------------
每个面板尺寸不同、圆角不同，逐面板缓存模糊图会在窗口缩放时产生大量
QPixmap（4K 下轻松上百 MB）。所以这里缓存的是**按比例缩小后的背景缩略图**
（``_THUMB_DIVISOR`` 分之一，2560×1440 → 160×90），单张只有几十 KB，
面板绘制时按需放大 + 圆角裁剪，开销可忽略。
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import QWidget

from . import theme

#: 背景缩略图的分母：越大越模糊、越省内存。24 在 1440p 下仍能保住大色块层次。
_THUMB_DIVISOR = 24

#: 面板基色不透明度。玻璃要多透：太高（>0.5）磨砂就被盖死，变成实心塑料；
#: 太低（<0.2）文字会随着背景星点闪烁而读不清。
_TINT_ALPHA = 0.30

#: 磨砂霜层强度（0~1）。深色主题往白提亮 —— 否则玻璃和背景一样黑，
#: 看不出是一层「板」；浅色主题往烟灰压暗 —— 浅底上一味提亮会糊成白片。
_FROST_DARK = 0.30
_FROST_LIGHT = 0.26

#: 边缘高光强度（0~1）。玻璃厚边那一圈亮线：HIFI 器材的金属倒角感全在这里。
_EDGE = 0.46


def blur_source(widget: QWidget) -> Optional[QWidget]:
    """沿父链找到最底层的背景控件（``BackdropWidget``）。

    面板都是背景层的后代，像素位置一致；找不到就返回 ``None``，调用方
    退化成「只画半透明色」—— 和改造前一致，不会因为找不到背景而崩。
    """
    parent = widget.parentWidget()
    while parent is not None:
        if parent.objectName() == "appSurface":
            return parent
        parent = parent.parentWidget()
    return None


def low_frequency(source: QWidget, widget: QWidget) -> Optional[QPixmap]:
    """取 ``widget`` 所在区域对应的「背景低频图」，尺寸与 ``widget`` 相同。

    做法是让**背景控件**按缩略尺寸渲染一次（它自己会缓存整窗像素图，这里
    只是多一次缩放），再把这小幅图放大回 ``widget`` 的尺寸。
    """
    if source is None or widget is None:
        return None
    width, height = widget.width(), widget.height()
    if width <= 0 or height <= 0:
        return None

    # 面板在背景坐标系里的位置（两者像素对齐，直接取映射后的左上角）
    origin = widget.mapTo(source, widget.rect().topLeft())

    thumb_w = max(1, source.width() // _THUMB_DIVISOR)
    thumb_h = max(1, source.height() // _THUMB_DIVISOR)
    renderer = getattr(source, "render_thumb", None)
    if renderer is None:
        return None
    thumb = renderer(thumb_w, thumb_h)
    if thumb is None or thumb.isNull():
        return None

    # 窗口坐标 → 缩略图坐标
    scale_x = thumb_w / max(1, source.width())
    scale_y = thumb_h / max(1, source.height())
    crop_w = max(1, int(round(width * scale_x)))
    crop_h = max(1, int(round(height * scale_y)))
    crop_x = max(0, min(thumb_w - crop_w, int(round(origin.x() * scale_x))))
    crop_y = max(0, min(thumb_h - crop_h, int(round(origin.y() * scale_y))))

    piece = thumb.copy(crop_x, crop_y, crop_w, crop_h)
    if piece.isNull():
        return None
    # 放大回面板尺寸：双线性采样把小块撑开，得到平滑的低频底
    return piece.scaled(
        width,
        height,
        Qt.IgnoreAspectRatio,
        Qt.SmoothTransformation,
    )


def paint_glass(
    painter: QPainter,
    widget: QWidget,
    *,
    radius: float,
    tint: str,
    alpha: float = _TINT_ALPHA,
    fallback: str = "",
    source: Optional[QWidget] = None,
) -> None:
    """在 ``painter`` 上画一块玻璃面板（磨砂底 + 圆角裁剪 + 边缘高光）。

    Args:
        painter: 已在本控件上开启的画笔。
        widget: 要绘制的面板（用它定位背景区域、算圆角）。
        radius: 圆角半径（px）。
        tint: 面板基色（``#rrggbb``），会和磨砂底混合。
        alpha: 基色不透明度（0~1），越高越接近纯色、越不「透」。
        fallback: 拿不到背景时用的纯色（通常是调色板里的 panel/card）。
        source: 背景控件；``None`` 时自动沿父链查找。
    """
    rect = QRectF(widget.rect())
    path = QPainterPath()
    path.addRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)

    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(Qt.NoPen)

    background = low_frequency(source or blur_source(widget), widget)
    if background is not None:
        painter.setClipPath(path)
        # 1) 先把磨砂背景铺满 —— 这是「透过去看到的东西」
        painter.drawPixmap(0, 0, background)

        # 2) 再压一层很薄的面板基色。alpha 必须显著低于改造前的 0.78：
        #    0.78 会把背景彻底盖死，肉眼看不到任何磨砂，等于换了块实心塑料。
        #    玻璃的「透明感」来自高透光率，颜色只用来把冷暖调向主题。
        base = QColor(tint)
        base.setAlphaF(min(1.0, alpha))
        painter.fillPath(path, base)

        # 3) 磨砂霜层：这是玻璃拟态最关键的一步。
        #    深色主题往白提亮（玻璃内部散射让它比背景亮）；
        #    浅色主题反过来往**墨色**压一点（浅底上的玻璃看起来更像一层
        #    半透明的烟灰玻璃，必须比背景略暗才分得清层次，一味提亮会糊成
        #    一片白、和背景分不开）。上亮下暗（顶光）保留。
        light_theme = theme.is_light(theme.CURRENT)
        frost_strength = _FROST_LIGHT if light_theme else _FROST_DARK
        frost_color = QColor(90, 96, 110) if light_theme else QColor(255, 255, 255)
        frost = QLinearGradient(0.0, 0.0, 0.0, float(widget.height()))
        top = QColor(frost_color)
        top.setAlphaF(frost_strength)
        middle = QColor(frost_color)
        middle.setAlphaF(frost_strength * 0.52)
        bottom = QColor(frost_color)
        bottom.setAlphaF(frost_strength * 0.26)
        frost.setColorAt(0.0, top)
        frost.setColorAt(0.45, middle)
        frost.setColorAt(1.0, bottom)
        painter.fillPath(path, frost)
        painter.setClipping(False)
    else:
        # 找不到背景（例如对话框里的独立面板）：退化成纯色底，绝不留透明洞
        color = QColor(fallback)
        color.setAlphaF(min(1.0, alpha + 0.10))
        painter.fillPath(path, color)

    # 内描边高光：玻璃厚边的亮线，只画上/左半边更亮（光从左上打进来）
    edge = QLinearGradient(rect.topLeft(), rect.bottomRight())
    highlight = QColor(tint).lighter(160 if not theme.is_light(theme.CURRENT) else 118)
    highlight.setAlphaF(_EDGE)
    shadow_edge = QColor(theme.LINE_SOFT)
    shadow_edge.setAlphaF(0.55)
    edge.setColorAt(0.0, highlight)
    edge.setColorAt(0.5, highlight)
    edge.setColorAt(1.0, shadow_edge)
    pen = painter.pen()
    pen.setWidthF(1.0)
    pen.setBrush(edge)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    painter.drawPath(path)

    painter.restore()


def paint_soft_shadow(
    painter: QPainter,
    widget: QWidget,
    *,
    radius: float,
    spread: int = 3,
) -> None:
    """在面板外围画一圈柔和投影（无模糊 API 时的多层描边近似）。

    用 3~4 层逐渐变淡、逐渐外扩的圆角描边模拟高斯衰减：比 ``QGraphicsDropShadowEffect``
    便宜（后者会强制控件走离屏渲染，滚动表格时明显掉帧），也不影响布局。
    """
    if spread <= 0:
        return
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setBrush(Qt.NoBrush)
    for step in range(spread, 0, -1):
        color = QColor(0, 0, 0)
        color.setAlphaF(0.030 * (spread - step + 1) / spread)
        pen = painter.pen()
        pen.setColor(color)
        pen.setWidthF(1.4)
        painter.setPen(pen)
        inset = step * 0.6
        rect = QRectF(widget.rect()).adjusted(-inset, -inset + 1.2, inset, inset + 1.2)
        painter.drawRoundedRect(rect, radius + inset, radius + inset)
    painter.restore()


class GlassMixin:
    """给 QFrame 子类加上「磨砂玻璃底板」的最小混入。

    用法：继承时把 ``GlassMixin`` 放在 QFrame 前面，然后在 QSS 里把这个
    objectName 的 ``background`` 设为 ``transparent``，由本混入接管绘制。

    为什么不用 QSS 的 ``background: rgba(...)``
    -----------------------------------------
    QSS 的半透明底只是「让背景色透上来」，不模糊、不加边缘光，观感是塑料片。
    真正磨砂必须**读背景像素再糊掉**，这在 QSS 里做不到，只能在
    ``paintEvent`` 里用 QPainter 画（见 :func:`paint_glass`）。

    Attributes:
        glass_radius: 圆角半径（px），默认 14，与 QSS 里的 border-radius 对齐。
        glass_tint: 基色名（``theme`` 模块里的变量名，如 ``BG_CARD``）；
            用名字而不是色值，切换主题时才能跟着变。
        glass_alpha: 基色不透明度，``None`` 用模块默认值。
        glass_shadow: 是否在底板外围画柔和投影。
    """

    glass_radius: float = 14.0
    glass_tint: str = "BG_CARD"
    glass_alpha: Optional[float] = None
    glass_shadow: bool = False

    def paint_glass_background(self, painter: QPainter) -> None:
        """把玻璃底板画在 ``painter`` 上；供子类的 paintEvent 调用。"""
        raw = getattr(theme, self.glass_tint, theme.BG_CARD)  # type: ignore[attr-defined]
        # 调色板里的面板色是 ``rgba(r,g,b,a)`` 字符串，玻璃绘制要的是可直接
        # lighter()/setAlphaF() 的实色，所以先还原成 ``#rrggbb``。
        solid = theme._solid(raw)
        if self.glass_shadow:
            paint_soft_shadow(painter, self, radius=self.glass_radius, spread=3)
        paint_glass(
            painter,
            self,
            radius=self.glass_radius,
            tint=solid,
            alpha=self.glass_alpha if self.glass_alpha is not None else _TINT_ALPHA,
            fallback=solid,
        )
