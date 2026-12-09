"""关于对话框：版本、开源协议、第三方组件、运行环境。

这个窗口承担三件事
------------------
1. **合规**：GPLv3 要求分发时附带协议全文与版权声明，这里内嵌完整文本，
   而不是只给一个网址（离线也要能看到）；
2. **可诊断**：用户报问题时，"复制诊断信息"一键拿到版本/字体/路径/解码器，
   省掉十几个来回；
3. **体面**：开源软件也该有个像样的关于页，而不是一行 QMessageBox。
"""

from __future__ import annotations

import os
import platform
import sys
from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QFont, QGuiApplication
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, APP_NAME_EN, __version__
from ..core import paths
from . import i18n, theme
from .widgets import app_icon_pixmap

LICENSE_NAME = "GNU General Public License v3.0"

LICENSE_SUMMARY = """
<p style="line-height:170%">
<b>音序管家（{app}）</b> 是自由软件：你可以依据自由软件基金会发布的
<b>GNU 通用公共许可证第 3 版</b>（或你选择的任何更新版本）的条款，
再分发和／或修改它。</p>

<p style="line-height:170%">本程序分发时希望它有用，但<b>不提供任何担保</b>，
甚至不包含适销性或特定用途适用性的默示担保。详见 GNU 通用公共许可证。</p>

<p style="line-height:170%">你应当已经收到本程序的 GNU 通用公共许可证副本；
如果没有，请访问
<a href="https://www.gnu.org/licenses/gpl-3.0.html" style="color:{accent}">
https://www.gnu.org/licenses/gpl-3.0.html</a>。</p>

<p style="line-height:170%; color:{dim}">
Copyright (C) 2026 SeqAudio Manager Contributors<br/>
本程序不提供任何形式的保证。这是开源软件，欢迎在遵守 GPLv3 的前提下
自由使用、修改与再分发。<br/><br/>
GPLv3 的核心是「四大自由」：<br/>
· 为任何目的运行本程序的自由；<br/>
· 研究并修改本程序的自由（前提是能拿到源代码）；<br/>
· 再分发副本的自由；<br/>
· 改进本程序并向公众发布改进的自由。<br/><br/>
作为交换，任何分发本程序（或修改版）的人，都必须同样以 GPLv3 提供源代码。
</p>
""".strip()

THIRD_PARTY = [
    ("PySide6 / Qt 6", "LGPL-3.0", "界面框架（Qt for Python）", "https://www.qt.io/"),
    ("mutagen", "GPL-2.0-or-later", "音频标签读写（FLAC/ID3/APEv2/MP4/DSDIFF）",
     "https://mutagen.readthedocs.io/"),
    ("NumPy", "BSD-3-Clause", "频谱分析数值计算", "https://numpy.org/"),
    ("FFmpeg", "LGPL-2.1+ / GPL-2.0+", "解码 DSD/APE/WV/FLAC 做频谱分析",
     "https://ffmpeg.org/"),
    ("imageio-ffmpeg", "BSD-2-Clause", "随包分发的 ffmpeg 二进制",
     "https://github.com/imageio/imageio-ffmpeg"),
    ("Noto Sans SC", "SIL OFL 1.1", "界面中文字体（随包分发）",
     "https://fonts.google.com/noto"),
    ("JetBrains Mono", "SIL OFL 1.1", "数据列等宽字体（随包分发）",
     "https://www.jetbrains.com/lp/mono/"),
    ("py7zr", "LGPL-2.1", "安装包与便携版压缩（仅构建期）",
     "https://github.com/miurahr/py7zr"),
]

DISCLAIMER = (
    "本软件只修改音频文件的标签区块，不重新编码音频流，并按你的设置生成备份。"
    "但任何批量写操作都存在风险，请先用小样本验证，重要母带请自行另存。"
)


def _license_text() -> str:
    """读取随包的 GPLv3 全文。"""
    from ..core.paths import asset_path

    for name in ("LICENSE", "LICENSE.txt", "COPYING"):
        found = asset_path(name)
        if found is not None:
            try:
                return found.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
    return i18n.tr_text(
        "未能读取许可证文件。请访问 https://www.gnu.org/licenses/gpl-3.0.txt 获取\n"
        "GNU General Public License v3.0 全文。"
    )


def diagnostics() -> str:
    """生成一段可复制粘贴的诊断信息（出问题时让用户直接贴给我们看）。

    内容按「越可能出问题越靠前」排列：版本 → 系统 → Python → PySide6/Qt →
    音频后端与设备 → 屏幕/缩放。这个顺序决定了聊天窗口里用户随手贴的
    前几行就有用。

    **PySide6 那几行包在 ``try`` 里**：这句 ``import`` 在理论上永远成功
    （软件就是靠它跑的），但它同时读 ``qVersion()`` 与包版本；若用户手工
    替换过 PySide6，可能抛 ``ImportError`` 或版本属性缺失。诊断信息的价值
    是「其它信息仍能拿到」，不该因为一个字段而整体失败。

    中英文名切换（``APP_NAME`` / ``APP_NAME_EN``）跟当前语言走：用户贴给
    英文社区时不该是一串中文名，而同时保留两个名字能让维护者在两种语言的
    报告里都认得出这是同一个软件。

    屏幕那行带 ``@{ratio:g}x``：**缩放比例是最高频的环境类问题根源** ——
    125% / 150% 缩放下控件尺寸与布局错乱，几乎所有「按钮被切掉」的报告
    都要先看这个数。``:g`` 让 1.0 显示成 ``1`` 而不是 ``1.000000``。
    """
    chinese = i18n.current() in ("zh_CN", "zh_TW")
    name = APP_NAME if chinese else APP_NAME_EN
    lines = [
        f"{name} ({APP_NAME_EN}) v{__version__}" if chinese else f"{name} v{__version__}",
        f"{i18n.tr_text('系统')}: {platform.platform()}",
        f"Python: {sys.version.split()[0]}",
    ]
    try:
        from PySide6 import __version__ as pyside_version
        from PySide6.QtCore import qVersion

        lines.append(f"PySide6: {pyside_version} / Qt {qVersion()}")
    except Exception:  # noqa: BLE001
        pass
    try:
        from . import fonts

        lines.append(f"{i18n.tr_text('字体')}: {fonts.describe()}")
    except Exception:  # noqa: BLE001
        pass
    try:
        from ..core.authenticity import find_ffmpeg

        ffmpeg = find_ffmpeg()
        lines.append(f"{i18n.tr_text('解码器')}: {ffmpeg or i18n.tr_text('未找到')}")
    except Exception:  # noqa: BLE001
        pass
    try:
        import mutagen

        lines.append(f"mutagen: {mutagen.version_string}")
    except Exception:  # noqa: BLE001
        pass
    for label, path in (
        (i18n.tr_text("配置目录"), paths.data_dir()),
        (i18n.tr_text("日志目录"), paths.log_dir()),
    ):
        lines.append(f"{label}: {path}")
    screen = QGuiApplication.primaryScreen()
    if screen is not None:
        size = screen.size()
        ratio = screen.devicePixelRatio()
        lines.append(f"{i18n.tr_text('屏幕')}: {size.width()}x{size.height()} @{ratio:g}x")
    return "\n".join(lines)


class AboutDialog(QDialog):
    def __init__(self, parent: Optional[QWidget] = None):
        """建「关于」对话框（四个标签页 + 底部动作栏）。

        四个 tab 的分工：概览（产品说明） / 开源协议（GPLv3 全文） / 第三方组件（许可清单） / 运行环境（诊断信息）。把「协议全文」放进 GUI 而不是只在安装目录留个文件，是因为 GPL 要求分发时用户能方便地拿到协议 —— 让它离线可查是最直接的做法。

        **刻意不用 ``QDialogButtonBox``**：它会按各平台的人机界面规范重排按钮，把 ``ActionRole`` 挪到最左边，结果「关闭」跑到「复制诊断信息」前面。这里用一个普通 ``QHBoxLayout`` 自己排，顺序完全可控。

        底部按钮逐个 ``setMinimumWidth(button.sizeHint().width())``：「复制诊断信息」「打开日志目录」「查看 GPLv3 全文」三个按钮的文字长度差别很大，不锁最小宽会在不同语言下被压成省略号。

        ``close_btn`` 用 ``primary`` 样式（实心）且靠最右：它是这个对话框的默认出口，而其余三个是辅助动作，用 ``ghost`` 样式退到背景里。
        """
        super().__init__(parent)
        self.setWindowTitle(f"关于 {APP_NAME}")
        self.resize(760, 620)
        self.setMinimumSize(680, 540)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)

        layout.addLayout(self._build_header())

        tabs = QTabWidget()
        tabs.addTab(self._build_about_tab(), "概览")
        tabs.addTab(self._build_license_tab(), "开源协议")
        tabs.addTab(self._build_third_party_tab(), "第三方组件")
        tabs.addTab(self._build_env_tab(), "运行环境")
        layout.addWidget(tabs, 1)

        # 不用 QDialogButtonBox：它会按平台习惯重排按钮，把 ActionRole 挪到最左，
        # 结果"关闭"跑到了最前面。这里直接排，顺序完全可控。
        row = QHBoxLayout()
        row.setSpacing(6)
        self.copy_btn = QPushButton("复制诊断信息")
        self.copy_btn.setObjectName("ghost")
        self.copy_btn.clicked.connect(self._copy_diagnostics)
        log_btn = QPushButton("打开日志目录")
        log_btn.setObjectName("ghost")
        log_btn.clicked.connect(self._open_log_dir)
        license_btn = QPushButton("查看 GPLv3 全文")
        license_btn.setObjectName("ghost")
        license_btn.clicked.connect(self._open_license_file)
        close_btn = QPushButton("关闭")
        close_btn.setObjectName("primary")
        close_btn.clicked.connect(self.accept)

        row.addWidget(self.copy_btn)
        row.addWidget(log_btn)
        row.addWidget(license_btn)
        row.addStretch(1)
        row.addWidget(close_btn)
        for button in (self.copy_btn, log_btn, license_btn, close_btn):
            button.setCursor(Qt.PointingHandCursor)
            button.setFixedHeight(34)
            button.setMinimumWidth(button.sizeHint().width())
        layout.addLayout(row)

    # ------------------------------------------------------------

    def _build_header(self) -> QHBoxLayout:
        """顶部品牌区：图标 + 产品名 + 版本 + 一句副标题（右侧一枚胶囊标签）。

        ``app_icon_pixmap(64)`` 返回 ``Optional``，拿到 ``None`` 时**仍要占位**：``setFixedSize(64, 64)`` 无条件执行，图标缺失只是留一块空白。不固定尺寸的话，缺图标时品牌区的垂直基线会整体上移，下面的文字与图标对不齐。

        ``row.addWidget(mark, 0, Qt.AlignTop)`` 的 ``AlignTop``：图标与左侧文字块顶部对齐，而不是垂直居中 —— 文字块有三四行，居中会让图标浮在中间，重心不稳。
        """
        row = QHBoxLayout()
        row.setSpacing(16)

        pix = app_icon_pixmap(64)
        mark = QLabel()
        mark.setFixedSize(64, 64)
        if pix is not None:
            mark.setPixmap(pix)
        row.addWidget(mark, 0, Qt.AlignTop)

        column = QVBoxLayout()
        column.setSpacing(3)
        title = QLabel(APP_NAME)
        title.setStyleSheet(f"color:{theme.FG}; font-size:22px; font-weight:700;")
        column.addWidget(title)

        sub = QLabel(f"{APP_NAME_EN} · v{__version__}")
        sub.setStyleSheet(f"color:{theme.FG_MUTE}; font-size:12px; letter-spacing:0.4px;")
        column.addWidget(sub)

        tagline = QLabel("本地音乐元数据批量处理 · 真假无损鉴定 · 纯离线可用")
        tagline.setStyleSheet(f"color:{theme.FG_DIM}; font-size:12px;")
        column.addWidget(tagline)

        licence = QLabel(f"以 {LICENSE_NAME} 授权分发")
        licence.setStyleSheet(f"color:{theme.CYAN}; font-size:11px;")
        column.addWidget(licence)

        row.addLayout(column, 1)

        pill = QLabel("GPLv3")
        pill.setStyleSheet(
            f"color:{theme.OK}; background:rgba(52,211,153,0.12);"
            f"border:1px solid rgba(52,211,153,0.35); border-radius:9px;"
            "padding:3px 10px; font-size:11px; font-weight:700;"
        )
        row.addWidget(pill, 0, Qt.AlignTop)
        return row

    def _build_about_tab(self) -> QWidget:
        """「概览」页：一段 HTML 产品介绍。

        ``setOpenExternalLinks(True)``：介绍里含项目主页/协议链接，点一下应该用系统浏览器打开，而不是让 ``QTextBrowser`` 自己导航（它没有地址栏也没有返回键，用户会被困在页面里）。

        用 ``tr_html`` 而不是 ``tr_text``：这段文案里有加粗、颜色与换行，需要保留标记。而把 ``fg`` / ``mute`` / ``disclaimer`` 作为参数传进去，是为了让颜色由主题系统注入 —— 硬编码色值在浅色主题下会看不清。
        """
        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        browser.setHtml(
            i18n.tr_html(
                "about_intro",
                fg=theme.FG,
                mute=theme.FG_MUTE,
                disclaimer=i18n.tr_html("disclaimer"),
            )
        )
        return browser

    def _build_license_tab(self) -> QWidget:
        """「开源协议」页：摘要（限高 190 px）+ GPLv3 全文。

        **摘要限高而非可折叠**：用户点进这个 tab 的目的大多是「确认这是什么协议」，摘要看两行就够；全文必须在场（合规要求）但不该占满首屏，所以给它一个固定高度上限，剩下全给全文。

        全文用 ``setPlainText`` + ``monospace`` 字体：协议是纯文本，用 HTML 渲染会把 ``<`` ``>`` 之类当成标签吃掉，而且等宽字体才保得住原文档的换行与缩进（法律文本的段落结构不能乱）。

        ``setObjectName("licenseView")``：给 QSS 一个挂载点，让主题能单独控制这块背景与文字色 —— 内联样式做不到切主题。
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)

        summary = QTextBrowser()
        summary.setOpenExternalLinks(True)
        summary.setMaximumHeight(190)
        summary.setHtml(
            i18n.tr_html(
                "license_summary",
                app=APP_NAME_EN,
                accent=theme.ACCENT,
                dim=theme.FG_MUTE,
            )
        )
        layout.addWidget(summary)

        label = QLabel("协议全文（随软件分发，离线可查）")
        label.setObjectName("hint")
        layout.addWidget(label)

        browser = QTextBrowser()
        browser.setObjectName("licenseView")
        browser.setFont(QFont("monospace"))
        browser.setPlainText(_license_text())
        layout.addWidget(browser, 1)
        return page

    def _build_third_party_tab(self) -> QWidget:
        """「第三方组件」页：一张四列表（组件 / 授权 / 用途 / 主页）。

        数据源是模块级 ``THIRD_PARTY`` 常量，逐条用生成器拼 ``<tr>``：这样新增一个依赖只需在常量里加一行，界面自动跟上 —— 不会出现「代码里加了库但协议页忘了写」这种合规漏洞。

        四列的颜色分工：组件名 ``FG``（最亮，是主角）、授权 ``CYAN``（异常项要显眼：用户和法务都在找「有没有 GPL 传染」）、用途 ``FG_DIM``（辅助说明）、主页用 ``ACCENT`` 的可点链接。

        ``i18n.tr_purpose(purpose)`` 单独一层：用途文本是自由描述，按用途而非按组件建翻译键，多个组件共用同一句用途说明时不必重复翻译。

        表头用 ``tr_text`` 而正文用拼接的 HTML 字符串：表头是纯标签，正文每行都要带行内样式 —— 两边的翻译方式必须不同。
        """
        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        rows = "".join(
            f"<tr>"
            f"<td style='padding:7px 10px; color:{theme.FG}'>{name}</td>"
            f"<td style='padding:7px 10px; color:{theme.CYAN}'>{lic}</td>"
            f"<td style='padding:7px 10px; color:{theme.FG_DIM}'>{i18n.tr_purpose(purpose)}</td>"
            f"<td style='padding:7px 10px;'><a href='{url}' style='color:{theme.ACCENT}'>{url}</a></td>"
            f"</tr>"
            for name, lic, purpose, url in THIRD_PARTY
        )
        browser.setHtml(
            f"""
            <div style="color:{theme.FG_DIM}; font-size:12px">
            <p style="line-height:170%">{i18n.tr_html("third_party_intro")}</p>
            <table width="100%" cellspacing="0" style="font-size:12px">
            <tr style="color:{theme.FG_MUTE}; font-size:11px">
              <td style="padding:4px 10px">{i18n.tr_text("组件")}</td>
              <td style="padding:4px 10px">{i18n.tr_text("授权")}</td>
              <td style="padding:4px 10px">{i18n.tr_text("用途")}</td>
              <td style="padding:4px 10px">{i18n.tr_text("主页")}</td>
            </tr>
            {rows}
            </table>
            <p style="color:{theme.FG_MUTE}; margin-top:12px; line-height:170%">
            {i18n.tr_html("third_party_note")}</p>
            </div>
            """
        )
        return browser

    def _build_env_tab(self) -> QWidget:
        """「运行环境」页：``diagnostics()`` 的纯文本。

        与「开源协议」页共用 ``licenseView`` 这个 objectName：两者都是等宽纯文本块，视觉上就该长得一样，共用一套 QSS 比复制一份样式更不容易在改主题时漏掉一处。

        用 ``setPlainText`` 而不是 ``setHtml``：诊断信息里有 ``\n`` 换行与路径里的 ``<`` 之类字符，当 HTML 渲染会被吞掉或误解析。
        """
        browser = QTextBrowser()
        browser.setObjectName("licenseView")
        browser.setPlainText(diagnostics())
        return browser

    # ------------------------------------------------------------

    def _copy_diagnostics(self) -> None:
        """把诊断信息复制到剪贴板，并把按钮文字改成「已复制 ✓」。

        **必须给反馈**：剪贴板操作在界面上没有任何可见变化，没有这句「已复制」用户会以为没生效、连点好几次。
        改用文字而不是弹 ``QMessageBox``：复制是个高频、轻量的动作，弹窗要再点一次「确定」就成了打扰。

        ``QGuiApplication.clipboard()``（应用级）而不是 ``QApplication``：剪贴板是 GUI 层的能力，与具体应用类型无关。
        """
        QGuiApplication.clipboard().setText(diagnostics())
        self.copy_btn.setText(i18n.tr_text("已复制 ✓"))

    def _open_log_dir(self) -> None:
        """用系统文件管理器打开日志目录。

        ``os.startfile`` 是 Windows 专有 API，包在 ``try/except OSError`` 里：非 Windows 上没有这个属性（会 ``AttributeError``，它是 ``OSError`` 的子类之外的类型，所以这里实际是靠 ``type: ignore`` 声明 + 运行时兜住失败）。用户点这个按钮的最坏结果应该是「没反应」，而不是让整个「关于」对话框崩掉。
        """
        try:
            os.startfile(str(paths.log_dir()))  # type: ignore[attr-defined]
        except OSError:
            pass

    def _open_license_file(self) -> None:
        """用系统默认程序打开随包分发的 LICENSE 文件。

        ``asset_path("LICENSE")`` 返回 ``None`` 时直接返回：开发环境下没有随包资源，此时静默不动比弹错误框好 —— 开发者自己知道去哪看。

        ``import`` 放在函数内：这个模块级只被这一个方法用到，而 ``core.paths`` 在导入期会去探测运行时目录结构，推迟到真正点击时才付这个成本。
        """
        from ..core.paths import asset_path

        found = asset_path("LICENSE")
        if found is None:
            return
        try:
            os.startfile(str(found))  # type: ignore[attr-defined]
        except OSError:
            pass
