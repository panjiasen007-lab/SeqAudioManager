"""主题背景：用 QPainter 画出每套主题专属的氛围笔触。

不引入外部图片资源，所有背景都由调色板 + 程序化笔触生成并缓存为
QPixmap。这样主题切换、窗口缩放都不会反复解析大图，也不会增加安装包体积。

每套主题对应一种 ``pattern``：

* 深空 stars —— 星点、星云、星座连线
* 黑胶 vinyl —— 唱片纹路与暖色高光
* 春 blossom —— 花瓣与枝影
* 夏 sun —— 日光晕与射线
* 秋 leaves —— 落叶与暖色弧线
* 冬 snow —— 六角冰晶与雪点
* 海岸 waves —— 海浪曲线与浪花
* 暮光 dusk —— 晚霞色带与星点
* 太极 taiji —— 极淡的阴阳圆弧
* 纸白 paper —— 纸张纤维与颗粒
* 黑白极简 grid —— 细网格与对角线
"""

from __future__ import annotations

import math
import random
from typing import Optional

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from . import theme


def _alpha(color: str, value: int) -> QColor:
    """给颜色串套一个不透明度，返回新的 ``QColor``。

    背景笔触全部用同一套「实色 + alpha」表达强度，集中成一个函数方便统一调
    浓淡 —— 想让星空更含蓄只需改这里的传入值，不用逐处改三元组。
    """
    result = QColor(color)
    result.setAlpha(value)
    return result


class BackdropWidget(QWidget):
    """铺满窗口的程序化主题背景；子控件全部叠在它上面。"""

    def __init__(self, parent: Optional[QWidget] = None):
        """建背景层：记住当前主题、置空两级缓存，并声明「不透明」。

        ``WA_OpaquePaintEvent`` 必须开：背景铺满整窗且画满每个像素，告诉 Qt
        「不用先擦成系统底色」，省掉一次全窗填充 —— 在 4K 下这是明显的一笔。

        两级缓存（``_cache`` 全尺寸 / ``_thumb`` 缩略）都在这里初始化：
        ``paintEvent`` 与 ``render_thumb`` 都靠「缓存为 None 就重建」来工作。
        """
        super().__init__(parent)
        self._theme_name = theme.CURRENT
        self._cache: Optional[QPixmap] = None
        self._cache_key: tuple = ()
        self._thumb: Optional[QPixmap] = None
        self._thumb_key: tuple = ()
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

    def set_theme(self, name: str) -> None:
        """切主题：清空两级缓存并重绘。

        缓存必须一起清 —— 全尺寸图与缩略图都绑了主题名，只清一个会让玻璃面板
        用上旧主题的低频像素，表现为「面板颜色换了但磨砂底还是上一种底色」。
        未知主题名回退到当前主题，不抛：主题名可能来自配置文件。
        """
        if name not in theme.THEMES:
            name = theme.CURRENT
        self._theme_name = name
        self._cache = None
        self._thumb = None
        self.update()

    def resizeEvent(self, event) -> None:  # noqa: N802
        """窗口尺寸变化时清空两级缓存。

        清空而不是缩放旧图：背景是程序化生成的，笔触密度与位置都跟尺寸相关，
        把旧图拉伸会得到糊掉且比例错误的图案。
        """
        self._cache = None
        self._thumb = None
        super().resizeEvent(event)

    def render_thumb(self, width: int, height: int) -> Optional[QPixmap]:
        """给玻璃面板用的「背景低频图」：整窗渲染后缩到 ``width×height``。

        供 :mod:`seqaudio.ui.glass` 调用 —— 面板要把身下的背景**糊掉**再当
        自己的底，就需要一份整窗的低频像素。这里缓存的是缩小后的那张
        （160×90 级别，几十 KB），所以每次缩放窗口只多一次廉价的缩放，
        不会为每个面板各存一张大图。

        Returns:
            缩小后的背景缩略图；控件尺寸为 0 或尚未渲染过时返回 ``None``。
        """
        if width <= 0 or height <= 0 or self.width() <= 0 or self.height() <= 0:
            return None
        key = (self._theme_name, self.width(), self.height(), width, height)
        if self._thumb is not None and self._thumb_key == key:
            return self._thumb

        full = self._cache
        full_key = (
            self._theme_name,
            self.width(),
            self.height(),
            round(self.devicePixelRatioF(), 2),
        )
        if full is None or self._cache_key != full_key:
            full = self._render(self.width(), self.height())
            self._cache = full
            self._cache_key = full_key

        self._thumb = full.scaled(
            width, height, Qt.IgnoreAspectRatio, Qt.SmoothTransformation
        )
        self._thumb_key = key
        return self._thumb

    def paintEvent(self, event) -> None:  # noqa: N802
        """把缓存的背景图直接贴上去；缓存失效时重渲染一次。

        缓存键含 ``devicePixelRatioF()``：窗口被拖到另一块不同缩放的显示器上时，
        同一逻辑尺寸需要不同物理像素数，不带上这个比值，图会突然变糊或变锐。
        """
        width, height = self.width(), self.height()
        if width <= 0 or height <= 0:
            return
        key = (self._theme_name, width, height, round(self.devicePixelRatioF(), 2))
        if self._cache is None or self._cache_key != key:
            self._cache = self._render(width, height)
            self._cache_key = key
        painter = QPainter(self)
        painter.drawPixmap(0, 0, self._cache)
        painter.end()

    # ---------------------------------------------------------------- 渲染

    def _render(self, width: int, height: int) -> QPixmap:
        """按当前主题与尺寸渲染整窗背景，返回 pixmap。

        绘制顺序是分层的：底色渐变 → 右上角柔光 → 主题笔触 → 四周暗角。
        暗角放最后是必需的 —— 它要压住笔触边缘的亮度，让视线收在中间；
        提前画会被笔触盖掉，窗口边缘就会显得「脏」。

        ``pattern`` 用 ``getattr(self, f"_paint_{...}")`` 动态分派：主题表里只存
        一个字符串键，新增主题不必改这个函数。
        """
        palette = theme.THEMES.get(self._theme_name, theme.THEMES[theme.CURRENT])
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(
            max(1, int(round(width * ratio))),
            max(1, int(round(height * ratio))),
        )
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(QColor(palette.base))

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        rect = QRectF(0, 0, width, height)

        self._paint_base(painter, rect, width, height, palette)
        self._paint_glow(painter, width, height, palette)

        pattern = getattr(self, f"_paint_{palette.pattern}", None)
        if pattern is not None:
            pattern(painter, width, height, palette)
        self._paint_vignette(painter, rect, width, height, palette)
        painter.end()
        return pixmap

    @staticmethod
    def _paint_base(painter, rect, width, height, palette) -> None:
        """画底色：从左上偏向强调色的柔和渐变，到右下偏向青色的双端点。

        不用纯色：整窗纯色在 4K 大屏上会显得像「没加载完」，而两端各掺 5~10%
        的色相偏移几乎看不出来，却能让大面积底色有微弱的方向感。
        """
        gradient = QLinearGradient(0, 0, width * 0.9, height * 1.15)
        gradient.setColorAt(
            0.0, QColor(theme._mix(palette.base, palette.accent, 0.10))
        )
        gradient.setColorAt(0.46, QColor(palette.base))
        gradient.setColorAt(
            1.0, QColor(theme._mix(palette.base, palette.cyan, 0.05))
        )
        painter.fillRect(rect, gradient)

    @staticmethod
    def _paint_glow(painter, width, height, palette) -> None:
        """画右上角的柔光（模拟录音棚灯）。

        深色主题 alpha 28、浅色 12：浅底上同样强度的光会糊成一片白，
        必须明显减弱 —— 这是浅色主题最容易被做坏的一处。
        """
        radius = max(width, height) * 0.72
        glow = QRadialGradient(width * 0.82, height * 0.06, radius)
        alpha = 12 if palette.light else 28
        glow.setColorAt(0.0, _alpha(palette.accent, alpha))
        glow.setColorAt(0.45, _alpha(palette.accent, max(3, alpha // 3)))
        glow.setColorAt(1.0, _alpha(palette.accent, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(
            QRectF(
                width * 0.82 - radius,
                height * 0.06 - radius,
                radius * 2,
                radius * 2,
            )
        )

    @staticmethod
    def _paint_vignette(painter, rect, width, height, palette) -> None:
        """画四周暗角：中心透明、边缘压暗，把视觉重心收在窗口中部。

        深色 48 / 浅色 28：深色背景本身暗，暗角要让边缘几乎融进黑；浅色背景
        压太狠会变成「脏边」，所以强度减半。
        中间两档（0 与 0.62 都是全透明）是为了让暗角只作用在边缘 —— 
        单一线性渐变会让整个画面发灰。
        """
        radius = max(width, height) * 0.78
        vignette = QRadialGradient(width * 0.5, height * 0.42, radius)
        edge = 28 if palette.light else 48
        vignette.setColorAt(0.0, QColor(0, 0, 0, 0))
        vignette.setColorAt(0.62, QColor(0, 0, 0, 0))
        vignette.setColorAt(1.0, QColor(0, 0, 0, edge))
        painter.setPen(Qt.NoPen)
        painter.setBrush(vignette)
        painter.drawRect(rect)

    # ---------------------------------------------------------------- 笔触

    @staticmethod
    def _rng(name: str, width: int, height: int) -> random.Random:
        """按「主题名 + 尺寸」构造确定性随机源。

        种子必须确定性：背景是程序化笔触（星点、花瓣位置），若每次重绘都用真随机，
        窗口一缩放整片星空就会重新洗牌，看起来像在闪烁。
        绑定尺寸也是必需的 —— 不同尺寸下笔触密度不同，用同一个种子会在小窗里
        挤成一团。
        """
        return random.Random(f"{name}:{width}x{height}")

    def _paint_stars(self, painter, width, height, palette) -> None:
        """画星点：数量随面积增长（约每 24000 像素一颗，下限 28）。

        纵向只铺到 90% 高度：底部是表格与状态栏，星点在那里只会变成噪点。
        数量随面积缩放而非固定值 —— 4K 下固定 40 颗会显得太空。
        """
        rng = self._rng("stars", width, height)
        painter.setPen(Qt.NoPen)
        for _ in range(max(28, int(width * height / 24000))):
            x, y = rng.uniform(0, width), rng.uniform(0, height * 0.9)
            radius = rng.uniform(0.6, 1.9)
            color = palette.accent if rng.random() < 0.65 else palette.cyan
            painter.setBrush(_alpha(color, rng.randint(28, 110)))
            painter.drawEllipse(QPointF(x, y), radius, radius)

        for index in range(3):
            cx = rng.uniform(width * 0.05, width * 0.75)
            cy = rng.uniform(height * 0.08, height * 0.6)
            radius = rng.uniform(width * 0.12, width * 0.28)
            nebula = QRadialGradient(cx, cy, radius)
            color = palette.purple if index % 2 else palette.accent
            nebula.setColorAt(0.0, _alpha(color, 18))
            nebula.setColorAt(0.5, _alpha(color, 8))
            nebula.setColorAt(1.0, _alpha(color, 0))
            painter.setBrush(nebula)
            painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2, radius * 2))

        points = [
            (rng.uniform(width * 0.1, width * 0.7), rng.uniform(height * 0.08, height * 0.55))
            for _ in range(5)
        ]
        painter.setPen(QPen(_alpha(palette.cyan, 24), 1))
        for start, end in zip(points, points[1:]):
            painter.drawLine(QPointF(start[0], start[1]), QPointF(end[0], end[1]))

    def _paint_vinyl(self, painter, width, height, palette) -> None:
        """画黑胶主题的同心唱片纹与一道高光弧。

        纹路用等间距同心圆 + 极低 alpha：模拟唱片沟槽。高光弧的位置固定，
        模拟「灯从左上方打过来」的反光。
        """
        cx, cy = width * 0.80, height * 0.34
        radius = min(width, height) * 0.52
        painter.setBrush(Qt.NoBrush)
        for index in range(14):
            level = 0.20 + index * 0.055
            painter.setPen(QPen(_alpha(palette.accent, 6 + index), 1))
            painter.drawEllipse(QPointF(cx, cy), radius * level, radius * level)

        painter.setPen(QPen(_alpha(palette.cyan, 26), 2))
        painter.drawArc(
            QRectF(cx - radius * 0.62, cy - radius * 0.62, radius * 1.24, radius * 1.24),
            35 * 16,
            80 * 16,
        )
        painter.setPen(QPen(_alpha(palette.accent, 18), 6))
        painter.drawArc(
            QRectF(cx - radius * 0.94, cy - radius * 0.94, radius * 1.88, radius * 1.88),
            160 * 16,
            42 * 16,
        )

        glow = QRadialGradient(cx - radius * 0.2, cy - radius * 0.2, radius)
        glow.setColorAt(0.0, _alpha(palette.accent, 22))
        glow.setColorAt(1.0, _alpha(palette.accent, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(glow)
        painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2, radius * 2))

    def _paint_blossom(self, painter, width, height, palette) -> None:
        """画春日主题的花瓣：按确定性随机散布若干半透明椭圆。

        每个花瓣带轻微旋转与大小差异 —— 全部同尺寸同角度会看起来像贴图平铺，
        反而更假。
        """
        rng = self._rng("blossom", width, height)
        painter.setPen(QPen(_alpha(palette.cyan, 18), 2))
        for index in range(4):
            path = QPainterPath()
            start_x = width * (0.04 + index * 0.08)
            start_y = height * (0.9 - index * 0.12)
            path.moveTo(start_x, start_y)
            path.cubicTo(
                width * 0.24,
                height * 0.55,
                width * 0.12,
                height * 0.28,
                width * 0.42,
                height * 0.10,
            )
            painter.drawPath(path)

        for _ in range(16):
            x, y = rng.uniform(width * 0.05, width * 0.95), rng.uniform(0, height * 0.9)
            painter.save()
            painter.translate(x, y)
            painter.rotate(rng.uniform(0, 360))
            painter.setPen(Qt.NoPen)
            color = palette.purple if rng.random() < 0.45 else palette.accent
            painter.setBrush(_alpha(color, rng.randint(18, 42)))
            petal_w, petal_h = rng.uniform(7, 15), rng.uniform(3, 7)
            painter.drawEllipse(QRectF(-petal_w / 2, -petal_h / 2, petal_w, petal_h))
            painter.restore()

    def _paint_sun(self, painter, width, height, palette) -> None:
        """画夏日主题的太阳光斑：一个大的暖色径向渐变加几圈同心环。"""
        cx, cy = width * 0.80, height * 0.10
        radius = min(width, height) * 0.24
        sun = QRadialGradient(cx, cy, radius * 1.8)
        sun.setColorAt(0.0, _alpha(palette.accent, 32))
        sun.setColorAt(0.42, _alpha(palette.accent, 12))
        sun.setColorAt(1.0, _alpha(palette.accent, 0))
        painter.setPen(Qt.NoPen)
        painter.setBrush(sun)
        painter.drawEllipse(
            QRectF(cx - radius * 1.8, cy - radius * 1.8, radius * 3.6, radius * 3.6)
        )

        painter.setPen(QPen(_alpha(palette.cyan, 16), 2))
        for index in range(12):
            angle = index * math.pi / 6
            painter.drawLine(
                QPointF(cx + math.cos(angle) * radius, cy + math.sin(angle) * radius),
                QPointF(
                    cx + math.cos(angle) * radius * 2.6,
                    cy + math.sin(angle) * radius * 2.6,
                ),
            )

        haze = QLinearGradient(0, height * 0.55, 0, height)
        haze.setColorAt(0.0, _alpha(palette.accent, 0))
        haze.setColorAt(1.0, _alpha(palette.accent, 16))
        painter.setBrush(haze)
        painter.drawRect(QRectF(0, height * 0.55, width, height * 0.45))

    def _paint_leaves(self, painter, width, height, palette) -> None:
        """画秋日主题的落叶：散布的椭圆叶片，带朝向差异。"""
        rng = self._rng("leaves", width, height)
        for _ in range(12):
            x, y = rng.uniform(0, width), rng.uniform(0, height * 0.9)
            painter.save()
            painter.translate(x, y)
            painter.rotate(rng.uniform(-70, 70))
            color = palette.purple if rng.random() < 0.35 else palette.accent
            painter.setPen(QPen(_alpha(color, rng.randint(20, 45)), 1))
            painter.setBrush(_alpha(color, rng.randint(8, 24)))
            path = QPainterPath()
            path.moveTo(0, 0)
            path.cubicTo(10, -8, 22, 4, 30, 0)
            path.cubicTo(22, 8, 10, 8, 0, 0)
            painter.drawPath(path)
            painter.restore()

        painter.setPen(QPen(_alpha(palette.cyan, 16), 2))
        for index in range(3):
            path = QPainterPath()
            path.moveTo(width * 0.05, height * (0.7 + index * 0.08))
            path.cubicTo(
                width * 0.4,
                height * (0.5 + index * 0.08),
                width * 0.6,
                height * (0.3 + index * 0.06),
                width * 0.95,
                height * (0.18 + index * 0.04),
            )
            painter.drawPath(path)

    def _paint_snow(self, painter, width, height, palette) -> None:
        """画冬日主题的雪点：大小分三档，模拟远近层次。

        分档是廉价的景深暗示 —— 全部同尺寸的雪点看起来像噪点而不是雪。
        """
        rng = self._rng("snow", width, height)
        painter.setPen(Qt.NoPen)
        for _ in range(36):
            x, y = rng.uniform(0, width), rng.uniform(0, height)
            painter.setBrush(_alpha(palette.accent, rng.randint(16, 64)))
            radius = rng.uniform(0.8, 2.8)
            painter.drawEllipse(QPointF(x, y), radius, radius)

        painter.setPen(QPen(_alpha(palette.cyan, 26), 1.2))
        for _ in range(9):
            cx, cy = rng.uniform(0, width), rng.uniform(0, height * 0.85)
            radius = rng.uniform(6, 18)
            for arm in range(6):
                angle = arm * math.pi / 3
                painter.drawLine(
                    QPointF(cx + math.cos(angle) * radius, cy + math.sin(angle) * radius),
                    QPointF(cx - math.cos(angle) * radius, cy - math.sin(angle) * radius),
                )

    def _paint_waves(self, painter, width, height, palette) -> None:
        """画海岸主题的波浪：多条正弦曲线叠加，透明度递减模拟远近。"""
        painter.setBrush(Qt.NoBrush)
        for band in range(6):
            base_y = height * 0.70 + band * height * 0.045
            color = palette.cyan if band % 2 == 0 else palette.accent
            painter.setPen(QPen(_alpha(color, 10 + band * 3), 1.4))
            path = QPainterPath()
            for x in range(0, width + 8, 6):
                y = base_y + math.sin(x / 92 + band * 1.35) * (10 + band * 2)
                if x == 0:
                    path.moveTo(x, y)
                else:
                    path.lineTo(x, y)
            painter.drawPath(path)

        rng = self._rng("waves", width, height)
        painter.setPen(Qt.NoPen)
        for _ in range(28):
            x = rng.uniform(0, width)
            y = rng.uniform(height * 0.72, height * 0.96)
            radius = rng.uniform(1, 3.5)
            painter.setBrush(_alpha(palette.cyan, rng.randint(15, 40)))
            painter.drawEllipse(QPointF(x, y), radius, radius)

    def _paint_dusk(self, painter, width, height, palette) -> None:
        """画暮光主题的晚霞：竖向渐变叠几片横向云带。"""
        for index, (top, alpha) in enumerate(
            ((0.30, 12), (0.46, 18), (0.62, 24), (0.78, 14))
        ):
            band = QLinearGradient(0, height * top, 0, height * (top + 0.22))
            color = palette.purple if index % 2 == 0 else palette.accent
            band.setColorAt(0.0, _alpha(color, 0))
            band.setColorAt(0.5, _alpha(color, alpha))
            band.setColorAt(1.0, _alpha(color, 0))
            painter.setPen(Qt.NoPen)
            painter.setBrush(band)
            painter.drawRect(QRectF(0, height * top, width, height * 0.22))

        rng = self._rng("dusk", width, height)
        painter.setPen(Qt.NoPen)
        for _ in range(24):
            x, y = rng.uniform(0, width), rng.uniform(0, height * 0.5)
            radius = rng.uniform(0.5, 1.8)
            painter.setBrush(_alpha(palette.cyan, rng.randint(40, 120)))
            painter.drawEllipse(QPointF(x, y), radius, radius)

        painter.setPen(QPen(_alpha(palette.cyan, 30), 2))
        painter.drawLine(
            QPointF(0, height * 0.70), QPointF(width, height * 0.70)
        )

    def _paint_taiji(self, painter, width, height, palette) -> None:
        """画太极主题的阴阳鱼轮廓（极低 alpha 的大圆 + 两个半圆）。"""
        radius = min(width, height) * 0.36
        cx, cy = width * 0.82, height * 0.42
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(_alpha("#ffffff", 10), 1))
        painter.drawEllipse(QPointF(cx, cy), radius, radius)

        path = QPainterPath()
        path.moveTo(cx, cy - radius)
        path.arcTo(QRectF(cx - radius, cy - radius, radius * 2, radius * 2), 90, -180)
        path.arcTo(
            QRectF(cx, cy - radius, radius, radius), 90, 180
        )
        path.arcTo(
            QRectF(cx - radius, cy, radius, radius), 270, 180
        )
        painter.setBrush(_alpha("#ffffff", 7))
        painter.setPen(Qt.NoPen)
        painter.drawPath(path)

        painter.setBrush(_alpha("#000000", 18))
        painter.drawEllipse(QPointF(cx, cy + radius * 0.5), radius * 0.5, radius * 0.5)
        painter.setBrush(_alpha("#ffffff", 14))
        painter.drawEllipse(QPointF(cx, cy - radius * 0.5), radius * 0.5, radius * 0.5)

    def _paint_paper(self, painter, width, height, palette) -> None:
        """画纸张主题的纤维质感：细密短线散布，模拟纸浆纹理。"""
        rng = self._rng("paper", width, height)
        painter.setPen(Qt.NoPen)
        for _ in range(int(width * height / 9000)):
            x, y = rng.uniform(0, width), rng.uniform(0, height)
            radius = rng.uniform(0.3, 1.1)
            painter.setBrush(_alpha(palette.fg_dim, rng.randint(6, 16)))
            painter.drawEllipse(QPointF(x, y), radius, radius)

        painter.setPen(QPen(_alpha(palette.accent, 10), 1))
        for _ in range(16):
            x, y = rng.uniform(0, width), rng.uniform(0, height)
            length = rng.uniform(20, 90)
            painter.drawLine(QPointF(x, y), QPointF(x + length, y + rng.uniform(-4, 4)))

        for _ in range(3):
            cx, cy = rng.uniform(0, width), rng.uniform(0, height)
            radius = rng.uniform(width * 0.12, width * 0.3)
            stain = QRadialGradient(cx, cy, radius)
            stain.setColorAt(0.0, _alpha(palette.accent, 10))
            stain.setColorAt(0.55, _alpha(palette.accent, 4))
            stain.setColorAt(1.0, _alpha(palette.accent, 0))
            painter.setBrush(stain)
            painter.drawEllipse(QRectF(cx - radius, cy - radius, radius * 2, radius * 2))

    def _paint_grid(self, painter, width, height, palette) -> None:
        """画网格主题的等距细线网格（工程/仪表盘风格）。"""
        step = 54
        painter.setPen(QPen(_alpha(palette.fg_dim, 9), 1))
        for x in range(0, width + step, step):
            painter.drawLine(QPointF(x, 0), QPointF(x, height))
        for y in range(0, height + step, step):
            painter.drawLine(QPointF(0, y), QPointF(width, y))

        painter.setPen(QPen(_alpha(palette.accent, 14), 2))
        painter.drawLine(QPointF(0, height * 0.18), QPointF(width, height * 0.18))
        painter.drawLine(QPointF(width * 0.12, 0), QPointF(width * 0.12, height))
        painter.setPen(QPen(_alpha(palette.cyan, 10), 8))
        painter.drawLine(QPointF(0, height), QPointF(width * 0.34, 0))
