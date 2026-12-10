"""pytest 全局夹具：QApplication 单例 + 每个用例后的强制复位。

为什么需要这个文件
------------------
这套测试大量是 ``unittest.TestCase`` 风格，各文件在自己的 ``setUpClass`` 里
``create_app([])``，语言与主题则由用例直接改全局状态（``i18n.set_locale``、
``theme.apply_theme``）。一旦某个用例改了却不复位，后面的用例就会在
「上一条的语言/主题」下断言，表现为「单独跑通过、一起跑失败」——这类
污染定位成本极高，而且会让失败看起来像源码缺陷。

这里用三层防线把状态恢复从「每个用例自觉」变成「框架强制」：

1. **QApplication 单例**：Qt 一个进程只允许一个 ``QApplication``，重复创建
   会直接崩。这里在会话开始时确保有一个，并暴露给需要它的用例。
2. **语言复位**：每条用例结束后无条件 ``set_locale("zh_CN")``。复位放在
   ``finally`` 语义里（yield 之后的代码一定执行），用例抛异常也照样恢复。
3. **迟延删除兜底**：GUI 用例若漏了 ``deleteLater`` 派发，这里再补一次，
   避免窗口在进程内累积（累积到一定数量会让 QApplication 级事件过滤器
   进入 Qt 内部死循环，症状是整份文件静默挂死）。

只作用于 pytest 调用路径；直接 ``python -m unittest`` 时本文件不参与，
那套既有行为保持不变。
"""

from __future__ import annotations

import os

# 必须早于任何 Qt 导入：离屏平台插件让 GUI 用例在无桌面环境也能跑，
# 且不会真的弹窗抢焦点。
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _qt_app():
    """会话级 QApplication 单例。

    用例自己的 ``setUpClass`` 里通常也会 ``create_app([])``，而 ``create_app``
    内部是「有就复用、没有才建」，所以这里先建一个不会与它们冲突，反而保证
    了「第一条用例之前 QApplication 一定存在」。
    """
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    created = app is None
    if created:
        app = QApplication([])
    yield app
    # 会话结束不再销毁 QApplication：Qt 在进程退出时自会清理，
    # 提前销毁反而会让仍被引用的控件访问悬空指针。
    del created


@pytest.fixture(autouse=True)
def _reset_global_state():
    """每条用例结束后强制复位语言，并补一次迟延删除派发。

    为什么是「结束后」而不是「开始前」：开始前复位只能救那些老实排队的用例，
    真正需要兜住的是「上一条用例把状态改坏」。结束时复位等于替下一条用例
    准备好干净起点。

    为什么语言要复位到 ``zh_CN`` 而不是「恢复到进入时的值」：源码里多处
    ``tr()`` 缺词条时回退到 ``zh_CN``，本项目的断言基线也是简体中文；
    统一钉死到 ``zh_CN`` 比「恢复现场」更可预期 —— 现场本身可能就是脏的。

    为什么只「派发队列」而不主动回收顶层窗口：不少用例在 ``setUpClass``
    里建一个类级共享窗口，用例结束时不隐藏它。这里若按「还可见的顶层窗口」
    一律 deleteLater，同一类的下一条用例就会拿到已销毁的窗口，反而制造崩溃。
    所以这里只做一件事：把用例自己排进队列的 ``deleteLater`` 真正执行掉。
    真正的泄漏修复在各文件的 ``tearDown`` / ``tearDownClass`` 里。
    """
    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    yield

    from seqaudio.ui import i18n

    try:
        i18n.set_locale("zh_CN")
    except Exception:  # noqa: BLE001 - 复位失败不该让用例结果变红
        pass

    # 界面密度同样是全局可变状态：某条用例把它改成 0.88 而忘了复位，
    # 后面所有几何断言（行高 34、播放条 56、可见行数）都会莫名其妙地失败。
    # ``test_ui_density.py`` 自己用 ``addCleanup`` 兜住了，但 ``setUpClass``
    # 里改过密度的用例 ``addCleanup`` 覆盖不到，必须在全局兜一层。
    try:
        from seqaudio.ui import density

        density.reset()
    except Exception:  # noqa: BLE001
        pass

    app = QApplication.instance()
    if app is not None:
        # DeferredDelete 必须显式指定：``sendPostedEvents(None, 0)`` 只处理
        # 默认事件类型，排了队的 deleteLater 会一直躺着不执行。
        try:
            app.sendPostedEvents(None, QEvent.DeferredDelete)
            app.processEvents()
        except Exception:  # noqa: BLE001
            pass


@pytest.fixture(autouse=True)
def _stub_writable_probe(monkeypatch):
    """让 ``paths._writable()`` 恒为真，跳过「写探针文件再删掉」的真探测。

    为什么必须统一 stub
    -------------------
    ``MainWindow.__init__`` → ``data_dir()`` → ``_writable()`` 每次构造都会
    写一个 ``.write_test_<pid>`` 再 ``unlink()``。本机沙箱有护栏：**单个回合
    累计删除满 50 个文件后，任何 ``unlink()`` 都会抛
    ``SAFE_DELETE_BULK_CONFIRM_REQUIRED`` / ``SystemExit(1)``**。

    于是出现一种极难定位的失败：某个 GUI 用例单独跑一定通过，跑进全量却
    在 ``MainWindow(...)`` 构造处直接 SystemExit —— 因为前面的用例已经把
    删除配额吃满了，与被测行为毫无关系。

    作用域为什么是全局 autouse 而不是只包 GUI 用例
    ----------------------------------------------
    受限的不只是 ``MainWindow``：``PresetStore`` / ``data_dir`` 的任何调用方
    都会走到探针。如果只给「已知会建窗口的文件」打补丁，下一个新增的 GUI
    用例又会踩同一个坑，而且失败现场（构造处 SystemExit）根本指不出原因。

    覆盖面影响：本仓库目前**没有**任何用例验证 ``_writable`` 的探测逻辑本身
    （只有两处 GUI 测试为了绕开探针而 patch 它），所以统一 stub 不会遮蔽
    既有断言。这个「``paths`` 无可写性测试」的缺口记在 v1.9.0 待办里。
    将来若新增此类用例，在用例内部重新 patch 即可覆盖回来。
    """
    monkeypatch.setattr("seqaudio.core.paths._writable", lambda directory: True)
