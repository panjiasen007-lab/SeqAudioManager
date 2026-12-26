"""应用入口：高 DPI、字体、主题、免责声明、异常兜底。"""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path

#: 关闭 ASIO 的命令行开关（与 ``run.py`` 保持同一份语义）
_ASIO_OFF_FLAGS = ("--no-asio", "--no_asio")
#: ``SEQAUDIO_NO_ASIO`` 认这些值
_ASIO_OFF_TEXT = ("1", "true", "yes", "on")
#: 启动期异常日志文件名（写进 ``data/logs/``）
_STARTUP_ERROR_LOG = "startup_error.log"
#: 无法写进程序目录时的兜底日志文件名（写进 ``%TEMP%``）
_STARTUP_ERROR_FALLBACK_LOG = "seqaudio_startup_error.log"
#: GUI 异常钩子是否已安装；安装后由它统一弹窗+写日志，启动兜底不重复处理
_GUI_EXCEPTHOOK_INSTALLED = False


def _startup_log_path() -> Path:
    """只用标准库算出启动错误日志路径（绝不 import Qt 或业务模块）。

    优先 ``<程序目录>/data/logs/startup_error.log``（绿色版与安装版的数据目录
    约定）；该目录不存在就尝试创建，不可写则退回
    ``%TEMP%/seqaudio_startup_error.log``。兜底路径自身也失败时返回 TEMP 下的
    名义路径，由调用方吞掉 IO 异常。
    """
    base = (
        Path(sys.executable).resolve().parent
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parents[2]
    )
    primary_dir = base / "data" / "logs"
    try:
        primary_dir.mkdir(parents=True, exist_ok=True)
        probe = primary_dir / f".startup_probe_{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return primary_dir / _STARTUP_ERROR_LOG
    except BaseException:  # noqa: BLE001 - 只读/被占用/沙箱 SystemExit 时一律退回 TEMP，绝不盖掉原始异常
        pass
    return Path(tempfile.gettempdir()) / _STARTUP_ERROR_FALLBACK_LOG


def _show_native_error(title: str, message: str) -> None:
    """用 user32.MessageBoxW 弹原生错误框：不依赖 Qt（Qt 插件失败时也可用）。

    ``MB_ICONERROR = 0x10``。非 Windows 平台或弹窗本身失败时静默跳过，
    日志已经落盘，不能因为弹窗异常把真正的错误盖掉。
    """
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(0, message, title, 0x10)
    except Exception:  # noqa: BLE001
        pass


def _report_startup_failure(exc: BaseException, *, title: str = "音序管家启动失败") -> Path | None:
    """记录启动期异常全文并弹原生错误框；返回实际写入的日志路径。

    只用标准库：本函数在 Qt 导入失败、QApplication 创建失败等最坏情况下运行，
    任何 Qt 依赖都可能让错误再次消失（``--windowed`` 下 stderr 无控制台）。
    采用追加写，保留历次失败记录，便于用户把完整日志发回来。
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    version = getattr(sys.modules.get("seqaudio"), "__version__", "unknown")
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    body = (
        f"时间: {timestamp}\n"
        f"程序: {sys.executable}\n"
        f"版本: {version}\n"
        f"命令行: {' '.join(str(a) for a in sys.argv)}\n"
        f"异常摘要: {type(exc).__name__}: {exc}\n\n"
        f"{text}"
    )
    path: Path | None = None
    try:
        path = _startup_log_path()
        with path.open("a", encoding="utf-8") as handle:
            handle.write(body + "\n" + "-" * 72 + "\n")
    except BaseException:  # noqa: BLE001 - 写日志失败也不能盖掉原始启动异常
        path = None
    try:
        _show_native_error(
            title,
            f"启动失败：{type(exc).__name__}: {exc}\n\n详细信息已写入日志：\n{path}",
        )
    except Exception:  # noqa: BLE001
        pass
    if sys.stderr is not None:
        try:
            print(body, file=sys.stderr, flush=True)
        except Exception:  # noqa: BLE001
            pass
    return path


def _asio_disabled(argv) -> bool:
    """命令行或环境变量是否要求关闭 ASIO（``argv`` 为 ``None`` 时读 ``sys.argv``）。"""
    args = sys.argv if argv is None else list(argv)
    for token in args:
        if str(token).strip().lower() in _ASIO_OFF_FLAGS:
            return True
    return str(os.environ.get("SEQAUDIO_NO_ASIO", "")).strip().lower() in _ASIO_OFF_TEXT


def _bootstrap_asio(argv=None) -> bool:
    """在 import sounddevice 之前决定启用哪个 PortAudio 构建（幂等）。

    为什么必须在这里做
    ------------------
    sounddevice 在 **import 的瞬间** 就 dlopen 了某一个 PortAudio 二进制：
    环境里存在 ``SD_ENABLE_ASIO`` → ``libportaudio64bit-asio.dll``，否则 →
    ``libportaudio64bit.dll``。所以这一步必须早于本模块下面任何会一路 import 到
    sounddevice 的 ``from .`` 语句；``run.py`` 已经先做过一次（那是唯一真正
    赶得上的地方），这里再调一次是给「别人 import seqaudio.app」的路径兜底，
    幂等且无害。

    为什么不放 settings
    -------------------
    ``Settings.load()`` 要 import 一串模块并读磁盘，远晚于这个硬时限；而且
    配置里的开关只能"下次启动生效"，用户会以为当场就关了 —— 半生效等于说谎。
    所以开关只有命令行 ``--no-asio`` / 环境变量 ``SEQAUDIO_NO_ASIO``。

    Returns:
        是否要求 ASIO 构建。
    """
    log_ = logging.getLogger(__name__)
    if _asio_disabled(argv):
        # 必须删除而不是写 0：sounddevice 判的是 ``'SD_ENABLE_ASIO' in os.environ``
        os.environ.pop("SD_ENABLE_ASIO", None)
        # 再立一个标记：``devices.sounddevice()`` 的兜底会把缺省的变量补回来，
        # 而"用户关了"与"没人设过"在它眼里完全一样 —— 标记是两者唯一的区别。
        os.environ["SEQAUDIO_ASIO_DISABLED"] = "1"
        log_.debug("已按 --no-asio / SEQAUDIO_NO_ASIO 关闭 ASIO 构建")
        return False
    os.environ.pop("SEQAUDIO_ASIO_DISABLED", None)
    os.environ.setdefault("SD_ENABLE_ASIO", "1")
    return True


#: 模块导入即生效（必须早于下面所有 `from .` 语句，见 ``_bootstrap_asio``）
_bootstrap_asio()

# 导入期兜底：PyInstaller --windowed 下 import 失败没有任何 stderr 承接，
# 必须在 Qt/业务模块 import 之前就备好纯标准库的落盘 + 原生弹窗路径。
try:
    from PySide6.QtCore import QMetaObject, QObject, Qt, Signal, Slot
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QApplication, QMessageBox

    from . import APP_NAME, __version__
    from .core.config import Settings
    from .core.logging_setup import setup_logging
    from .ui import fonts, theme
    from .ui.disclaimer import DisclaimerDialog
    from .ui.main_window import MainWindow
    from .ui.theme import QSS
except BaseException as exc:  # noqa: BLE001 - 启动期任何导入失败都要可见
    _report_startup_failure(exc)
    raise

log = logging.getLogger(__name__)


def _install_excepthook(app: QApplication) -> None:
    """未捕获异常不静默退出，弹窗告知并写日志。"""

    def hook(exc_type, exc_value, exc_tb):
        """未捕获异常的总出口：写日志 + 弹一次说明框。

        闭包而非模块级函数，是为了能捕获到 ``app.py`` 里的 ``log`` 与导入进来的
        ``QMessageBox`` —— 这个钩子在最坏情况下运行（进程即将不可用），
        任何新导入都可能再次失败。

        ``KeyboardInterrupt`` 直接交还默认钩子：Ctrl+C 是用户主动中断开发中的
        进程，弹一个「程序遇到问题」的窗口只会挡住终端。

        弹窗本身也包在 try 里：Qt 已经销毁时（退出过程中抛异常）``QMessageBox``
        会再抛一次，那会把原始异常吞掉，日志里只剩一条无关的错。
        """
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        log.critical("未捕获异常：\n%s", text)
        try:
            from .ui import i18n

            QMessageBox.critical(
                None,
                i18n.tr_text("程序遇到问题"),
                i18n.tr_format(
                    "发生了未预期的错误，操作已中止。\n\n{error}\n\n详细信息已写入日志，可在「帮助 → 打开日志目录」中查看。",
                    error=str(exc_value),
                ),
            )
        except Exception:
            pass

    sys.excepthook = hook
    global _GUI_EXCEPTHOOK_INSTALLED
    _GUI_EXCEPTHOOK_INSTALLED = True


def _apply_density() -> None:
    """按**启动窗口高度**设一次界面密度（必须在 ``theme.apply_theme`` 之前调用）。

    为什么顺序卡得这么死
    --------------------
    ``theme.QSS`` 是**模块导入期**就 ``build_qss`` 好的，而 QSS 里的纵向 padding
    / min-height 要按密度缩。密度设晚了，首帧拿到的就是 1.0 的旧样式，用户会
    看到一次「先大后小」的跳变。

    为什么喂的是窗口高度而不是屏幕高度
    ----------------------------------
    启动高度由 ``initial_window_height`` 统一封顶到 880，大屏（1440P / 4K）也是
    这个值。纵向预算只跟窗口多高有关，跟屏幕多大无关 —— 同样 880 高在 1080P 和
    4K 上的可放行数完全一样。早期版本按屏幕高分档，导致 1440P 上出现「880 高 +
    不压缩」，实测只有 7 行，比改动前的 10 行还退步。这里改成喂窗口高度，
    与 ``MainWindow`` 实际拿到的尺寸同源，不会再漂移。

    为什么只在真机入口调
    --------------------
    密度默认 1.0，offscreen 自动化环境不需要也不该改它 —— 既有像素断言全部按
    1.0 写死。这里是唯一会真正改全局密度的地方。

    ``QApplication.primaryScreen()`` 在无头环境可能返回 ``None``，此时保持
    ``1.0``：量不到屏幕就不要擅自压缩界面。
    """
    from .ui import density
    from .ui.main_window import initial_window_height

    screen = QApplication.primaryScreen()
    if screen is None:
        density.reset()
        return
    platform_name = QApplication.platformName()
    # 与 MainWindow 启动时用的是同一个函数、同一个输入：两边不可能算出不一致的
    # 高度，密度与窗口尺寸永远配套。
    target = initial_window_height(
        screen.availableGeometry().height(), platform_name
    )
    density.set_scale(density.policy(target, platform_name))


def _platform_plugin_dirs() -> list[Path]:
    """候选 Qt 平台插件目录（开发期、PyInstaller onefile/onedir 全覆盖）。"""
    dirs: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        dirs.append(Path(meipass) / "PySide6" / "plugins" / "platforms")
        dirs.append(Path(meipass) / "plugins" / "platforms")
    try:
        import PySide6

        dirs.append(Path(PySide6.__file__).resolve().parent / "plugins" / "platforms")
    except Exception:  # noqa: BLE001
        pass
    exe_dir = Path(sys.executable).resolve().parent
    dirs.append(exe_dir / "PySide6" / "plugins" / "platforms")
    # PyInstaller 6.x onedir：应用代码与 PySide6 插件在 <exe_dir>/_internal 下
    dirs.append(exe_dir / "_internal" / "PySide6" / "plugins" / "platforms")
    return dirs


def _preflight_qt_platform() -> None:
    """在 QApplication 之前用纯标准库校验平台插件，把 qFatal 变成可捕获异常。

    Qt 在找不到平台插件时会以 C++ ``qFatal`` 直接弹原生 fatal 框并挂死或静默
    退出（实测 ``QT_QPA_PLATFORM=does_not_exist`` 下 Python 进程挂住、冻结版
    ``EXIT=127``），Python 的 ``try/except`` 根本接不到。这里先按文件名确认插件
    DLL 存在，缺失时抛普通 ``RuntimeError``，交给 ``main()`` 的启动兜底落盘 +
    弹原生错误框，让用户能看到真实原因。
    """
    platform = os.environ.get("QT_QPA_PLATFORM", "").strip()
    dirs = _platform_plugin_dirs()
    if sys.platform == "win32":
        suffix = ".dll"
        prefix = "q"
        default_name = "qwindows.dll"
    else:
        suffix = ".so"
        prefix = "libq"
        default_name = "libqxcb.so"
    # Qt 支持 ``offscreen:fontsmoothing=0`` 这类带冒号参数的写法，插件名只取第一段
    wanted = f"{prefix}{platform.split(':', 1)[0]}{suffix}" if platform else default_name
    # 非 Windows 且未指定平台时不做硬性校验（无 X11 的服务器由调用方设 offscreen）
    if not platform and sys.platform != "win32":
        return
    for directory in dirs:
        if (directory / wanted).is_file():
            return
    searched = ", ".join(str(directory) for directory in dirs)
    hint = f"QT_QPA_PLATFORM={platform!r}" if platform else "默认 Windows 平台"
    raise RuntimeError(f"Qt 平台插件不可用：{hint}，找不到 {wanted}（已查：{searched}）")


def create_app(argv: list[str] | None = None) -> QApplication:
    # 复用已存在的实例：Qt 同一进程只允许一个 QApplication，
    # 测试与嵌入式调用常常已经建好了实例
    """创建（或复用）QApplication 并设好全局身份与样式。

    复用已有实例：Qt 一个进程只允许一个 QApplication，测试与嵌入式调用
    常常已经建好了。写 ``QApplication.instance() or QApplication(...)``
    而不是无脑新建，才不会在测试里直接崩。

    ``setStyle("Fusion")`` 不能省：Windows 原生样式用自己的绘制逻辑，
    会把 QSS 的圆角、配色、内边距全部覆盖掉，界面立刻退回系统默认长相。
    """
    if QApplication.instance() is None:
        _preflight_qt_platform()
    app = QApplication.instance() or QApplication(argv if argv is not None else sys.argv)
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName("SeqAudio")

    # Fusion 是唯一完全遵循 QSS 的内置样式；Windows 原生样式会用自己的绘制逻辑，
    # 把圆角、配色、内边距全部覆盖掉，界面立刻"回退"成系统默认长相
    app.setStyle("Fusion")

    # Qt6 默认已启用高 DPI 缩放，这里统一圆整策略，避免 125%/150% 下控件错位
    try:
        app.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    except Exception:
        pass

    # 先注册随包的开源字体（Noto Sans SC / JetBrains Mono），
    # 再设默认字体 —— 顺序反了会拿到系统默认字体，QSS 里写的族名也就白写了
    from .ui import fonts, i18n

    fonts.load_application_fonts()
    app.setFont(fonts.ui_font(13))
    app.setStyleSheet(QSS)
    i18n.install_localizer(app)

    from .core.paths import asset_path

    icon_path = asset_path("app.ico")
    if icon_path is not None:
        app.setWindowIcon(QIcon(str(icon_path)))
    return app


def _selftest() -> int:
    """`--selftest`：无人值守自检，把结果写到临时文件。

    打包成 --windowed 后没有控制台，只能靠文件回读来确认
    「内置 ffmpeg 是否被正确打进 EXE、鉴定链路是否可用」。
    """
    import json
    import tempfile

    report: dict = {"version": __version__}
    try:
        from .core.authenticity import ffmpeg_available, find_ffmpeg

        report["ffmpeg_available"] = ffmpeg_available()
        report["ffmpeg_path"] = find_ffmpeg() or ""
        if report["ffmpeg_path"]:
            report["ffmpeg_exists"] = Path(report["ffmpeg_path"]).exists()
            report["ffmpeg_size_mb"] = round(
                Path(report["ffmpeg_path"]).stat().st_size / 1024 / 1024, 1
            )
    except Exception as exc:  # noqa: BLE001
        report["ffmpeg_error"] = str(exc)
    try:
        import mutagen

        report["mutagen"] = mutagen.version_string
    except Exception as exc:  # noqa: BLE001
        report["mutagen_error"] = str(exc)
    try:
        from .core.probe import SUPPORTED_EXTS

        report["formats"] = len(SUPPORTED_EXTS)
    except Exception as exc:  # noqa: BLE001
        report["formats_error"] = str(exc)
    try:
        from .core.sacd import find_sacd_extract

        tool = find_sacd_extract() or ""
        report["sacd_extract"] = tool
        report["sacd_extract_exists"] = bool(tool and Path(tool).exists())
    except Exception as exc:  # noqa: BLE001
        report["sacd_error"] = str(exc)
    # 数据目录：顺带确认可写，并在「卸载时保留过数据」的情况下完成回迁。
    # 排查用户问题时第一句总是问「你的 data 在哪」，自检里直接给出来。
    try:
        from .core.paths import data_dir

        folder = data_dir()
        report["data_dir"] = str(folder)
        report["data_dir_exists"] = folder.exists()
    except Exception as exc:  # noqa: BLE001
        report["data_dir_error"] = str(exc)
    # v1.6 播放链路：sounddevice 本体是纯 Python 模块，PyInstaller 会打进 PYZ
    # 归档——文件级检查查不到它；PortAudio DLL 则靠 --add-binary 显式带上。
    # 这条必须在打包后的 exe 里**真跑一次 import**：漏带的症状是「启动正常、
    # 一点播放就 OSError」，源码环境永远复现不了，所以并入无人值守自检。
    try:
        import sounddevice as _sd

        report["sounddevice"] = _sd.__version__
        report["audio_hostapis"] = [api["name"] for api in _sd.query_hostapis() if api["name"]]
        report["output_devices"] = sum(
            1 for d in _sd.query_devices() if d["max_output_channels"] > 0
        )
    except Exception as exc:  # noqa: BLE001
        report["sounddevice_error"] = f"{type(exc).__name__}: {exc}"

    target = Path(tempfile.gettempdir()) / "seqaudio_selftest.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def _audio_smoke(src: str, mode: str = "", device: str = "") -> int:
    """`--audio-smoke <音频文件>`：真实播放 3 秒并落盘结果（发版冒烟用）。

    校验脚本查不到 PYZ 归档里的 sounddevice 模块，「DLL 漏带」的症状又是
    启动正常、一播才炸——所以发版前必须让打包后的 exe **真的出一次声**。
    输出 JSON 到临时目录，字段齐全与否直接判定发版放行与否。

    ``--device=<名称>`` 可选：本机默认输出若是 8 声道环绕（如某些主板把
    「扬声器 7.1」设为默认），WASAPI 双声道流会被设备直接拒绝，冒烟就会
    报 ``play_accepted=false`` —— 那是设备选错了，不是包有问题。指定一台
    支持立体声的设备即可把「包能否出声」和「默认设备能否开流」分开判断。
    """
    import json
    import tempfile
    import time as _time

    report: dict = {"version": __version__, "source": src}
    try:
        from .core.config import Settings
        from .core.probe import probe
        from .player.engine import PlayerEngine
        from .player.session import clear_session

        info = probe(Path(src), with_cue=False)
        settings = Settings()
        report["requested_mode"] = mode or settings.playback_output_mode
        if device:
            settings.playback_device = str(device)
            report["requested_device"] = str(device)
        if mode:
            # 冒烟专用：强制 WASAPI + 指定模式，让"独占到底成没成"变成可判定的事实
            settings.playback_output_backend = "wasapi"
            settings.playback_output_mode = mode
            if mode == "exclusive_strict":
                settings.playback_int_pipeline = True
        engine = PlayerEngine(settings, on_event=None)
        ok = engine.play(info)  # probe 直接返回 Track，不要取 .original（那是 Tags）
        report["play_accepted"] = bool(ok)
        if ok:
            _time.sleep(3.0)
            snap = engine.snapshot()
            report.update(
                state=snap.get("state"),
                rate=snap.get("rate"),
                channels=snap.get("channels"),
                position_ms=snap.get("position_ms"),
                underruns=snap.get("output", {}).get("underruns"),
                signal_summary=snap.get("signal_summary"),
                # v1.7：独占冒烟要能回答"到底拿到独占没有"
                output_mode=snap.get("output_mode"),
                output_mode_requested=snap.get("output_mode_requested"),
                exclusive=snap.get("exclusive"),
                system_mix_rate=snap.get("system_mix_rate"),
                wording_level=snap.get("wording_level"),
                mode_note=snap.get("mode_note"),
                error=snap.get("error"),
            )
            engine.stop()
        engine.shutdown()
        clear_session()
    except Exception as exc:  # noqa: BLE001
        report["error"] = f"{type(exc).__name__}: {exc}"
        report["ok"] = False
    else:
        rate_ok = report.get("rate") in (44100, 48000, 88200, 96000, 176400, 192000)
        report["ok"] = bool(
            report.get("play_accepted") is True
            and report.get("underruns") == 0
            and rate_ok
        )
        if mode.startswith("exclusive"):
            # 显式要求独占时，"降级成共享"不算通过（否则冒烟就是在自欺欺人）
            report["ok"] = bool(report["ok"] and report.get("exclusive") is True)
            if not report.get("exclusive"):
                report.setdefault(
                    "error",
                    "请求独占但实际未取得独占：" + str(report.get("mode_note") or "设备不支持"),
                )
    target = Path(tempfile.gettempdir()) / "seqaudio_audio_smoke.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if report.get("ok") else 1


def _selftest_file(target: str) -> int:
    """`--selftest-file <路径>`：对指定文件跑一遍完整鉴定链路并落盘结果。

    用于验证「打包后的 EXE 真的能解码并分析」，而不只是「ffmpeg 文件存在」。
    """
    import json
    import tempfile

    report: dict = {"input": target}
    try:
        from .core.authenticity import analyze
        from .core.probe import probe

        path = Path(target)
        track = probe(path, with_cue=False)
        info = track.info
        report["probe"] = {
            "fmt": info.fmt,
            "spec": info.spec_text,
            "lossless": info.lossless,
            "duration": info.duration,
        }
        if path.suffix.lower() == ".iso" and track.cue is not None:
            # SACD ISO：镜像本身不能做频谱鉴定，改为报告曲目表/文本解析结果
            report["sacd"] = {
                "tracks": len(track.cue.tracks),
                "album": track.cue.album,
                "artist": track.cue.performer,
                "date": track.cue.date,
                "titles": [entry.title for entry in track.cue.tracks],
            }
            report["verdict"] = "SACD ISO 镜像"
        else:
            result = analyze(path, info)
            report["verdict"] = result.verdict
            report["score"] = result.score
            report["cutoff_hz"] = result.cutoff_hz
            report["nyquist_hz"] = result.nyquist_hz
            report["effective_bit_depth"] = result.bit_depth_effective
            report["reasons"] = result.reasons
            report["error"] = result.error
    except Exception as exc:  # noqa: BLE001
        report["exception"] = f"{type(exc).__name__}: {exc}"

    out = Path(tempfile.gettempdir()) / "seqaudio_selftest_file.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def _selftest_scan(target: str) -> int:
    """`--selftest-scan <路径>`：用真实的 ScanWorker 扫描并落盘结果。

    用于验证打包后的 GUI 导入链路（QThread + probe + cue 展开），
    比只调 ``probe`` 更接近用户点击「添加文件/文件夹」的真实路径。
    """
    import json
    import tempfile

    from PySide6.QtCore import QCoreApplication, QTimer

    from .ui.worker import ScanWorker

    app = QCoreApplication.instance() or QCoreApplication([])
    report: dict = {"input": target}
    worker = ScanWorker([Path(target)], recursive=False)
    worker.finishedScan.connect(
        lambda tracks: (report.update(tracks=len(tracks), items=[
            {
                "status": track.status.value,
                "title": track.title,
                "duration": track.duration_text,
                "notes": track.notes,
            }
            for track in tracks[:12]
        ]), app.quit())
    )
    worker.failed.connect(lambda message: (report.update(error=message), app.quit()))
    worker.start()
    QTimer.singleShot(60000, app.quit)
    app.exec()

    out = Path(tempfile.gettempdir()) / "seqaudio_selftest_scan.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def _selftest_dedup(target: str) -> int:
    """`--selftest-dedup <目录>`：在**冻结环境**里跑一遍去重全链路。

    为什么需要单独的入口
    --------------------
    源码环境里 ``pytest tests/test_dedup.py`` 能过，并不代表打包后的 exe 能跑：
    去重的 D2 档要 ``numpy`` 的 STFT（``numpy.fft._pocketfft``）和**包内**的
    ffmpeg 子进程，两者都可能在 PyInstaller 收包时漏掉。漏了的症状不是崩溃，
    而是 ``fingerprint()`` 静默返回 ``None``，用户看到「所有歌都不一样」。
    单元测试跑在源码环境，抓不到这类问题，只有让 exe 自己算一次才算数。

    因此这里刻意走**和 UI 完全相同**的入口：``find_dedup_groups`` +
    ``DedupOptions.from_settings``，而不是自己拼参数。落盘结果含每组档位、
    成员、保留项与 ffmpeg 实际路径，便于人工核对。
    """
    import json
    import tempfile

    from .core.config import Settings
    from .core.dedup import DedupOptions, find_dedup_groups
    from .core.probe import scan_folder

    report: dict = {"input": target}
    folder = Path(target)
    if not folder.is_dir():
        report["error"] = f"目录不存在：{target}"
        out = Path(tempfile.gettempdir()) / "seqaudio_selftest_dedup.json"
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0

    tracks = scan_folder(folder)
    options = DedupOptions.from_settings(Settings())
    report["tracks"] = len(tracks)
    report["ffmpeg"] = options.ffmpeg
    report["threshold"] = options.threshold

    result = find_dedup_groups(tracks, options)
    report["ffmpeg_missing"] = result.ffmpeg_missing
    report["unreadable"] = result.unreadable
    report["elapsed"] = round(result.elapsed, 3)
    report["groups"] = [
        {
            "gid": group.gid,
            "tier": group.tier,
            "mixed": group.mixed,
            "reclaimable": group.reclaimable_bytes,
            "keep": group.keep_item.path.name if group.keep_item else None,
            "items": [
                {
                    "tier": item.tier,
                    "confidence": round(item.confidence, 4),
                    "name": item.path.name,
                    "keep": bool(item.keep),
                    "fp_empty": item.fingerprint is None
                    or item.fingerprint.is_empty(),
                }
                for item in group.items
            ],
        }
        for group in result.groups
    ]
    # 明确写出指纹是否真的算出来了 —— 这是冻结环境最容易静默失败的一步
    report["fingerprints_ok"] = any(
        item.fingerprint is not None and not item.fingerprint.is_empty()
        for group in result.groups
        for item in group.items
    )

    out = Path(tempfile.gettempdir()) / "seqaudio_selftest_dedup.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


def _uninstall_flow(silent: bool = False, keep_data: bool = True) -> int:
    """`--uninstall`：由「应用和功能」或开始菜单调用。

    两段询问：先确认要卸载，再单独问 data/ 怎么处理 —— 备份目录里可能是用户
    唯一的母带副本，绝不能在"卸载程序"这一步顺手删掉。

    ``--uninstall --silent`` 走无人值守：不弹任何窗口，按 ``--purge`` 决定
    data/ 去留（默认保留）。企业部署、脚本卸载和自动化验收都用这条路径 ——
    GUI 版本没法在测试里点按钮，静默入口同时也让卸载可被断言验证。
    """
    from PySide6.QtWidgets import QMessageBox as Box

    from .core.paths import app_dir
    from .core.uninstall import install_dir_from_registry, run_uninstall

    if silent:
        install_dir = install_dir_from_registry() or app_dir()
        ok = run_uninstall(install_dir, keep_data=keep_data)
        log.info(
            "静默卸载：%s（保留数据=%s，成功=%s）", install_dir, keep_data, ok
        )
        return 0 if ok else 1

    app = create_app([])
    install_dir = install_dir_from_registry() or app_dir()

    box = Box()
    box.setWindowTitle("卸载音序管家")
    box.setIcon(Box.Question)
    box.setText("确定要卸载音序管家吗？")
    box.setInformativeText(f"安装位置：{install_dir}\n\n卸载会删除程序文件、快捷方式与注册表项。")
    yes = box.addButton("卸载", Box.DestructiveRole)
    no = box.addButton("取消", Box.RejectRole)
    box.setDefaultButton(no)
    box.exec()
    if box.clickedButton() is not yes:
        return 0

    data_dir = install_dir / "data"
    keep_data = True
    if data_dir.exists():
        second = Box()
        second.setWindowTitle("配置与备份")
        second.setIcon(Box.Warning)
        second.setText("安装目录里有配置、日志与备份数据。")
        second.setInformativeText(
            "「保留」会先把 data/ 移动到 %APPDATA%\\SeqAudioManager，"
            "以后重装还能接着用；\n「全部删除」会连备份的原始音频一起删掉，无法恢复。"
        )
        keep = second.addButton("保留数据", Box.AcceptRole)
        wipe = second.addButton("全部删除", Box.DestructiveRole)
        second.addButton("取消", Box.RejectRole)
        second.setDefaultButton(keep)
        second.exec()
        if second.clickedButton() is wipe:
            # 删除备份是不可逆操作，再问一次
            third = Box()
            third.setWindowTitle("确认删除备份")
            third.setIcon(Box.Critical)
            third.setText("备份目录里的原始音频也会被删除，且无法恢复。")
            third.setInformativeText("确定继续吗？")
            sure = third.addButton("确定全部删除", Box.DestructiveRole)
            third.addButton("保留数据", Box.AcceptRole)
            third.exec()
            keep_data = third.clickedButton() is not sure
        elif second.clickedButton() is not keep:
            return 0

    if not run_uninstall(install_dir, keep_data=keep_data):
        Box.critical(None, "卸载失败", "无法启动卸载进程，请手动删除安装目录。")
        return 1
    log.info("已启动卸载：%s（保留数据=%s）", install_dir, keep_data)
    app.processEvents()
    return 0


#: 单实例锁端口（仅回环地址）。双开会各自起播放引擎，两首歌同时出声 ——
#: 这正是用户反馈"播另一首原来的还在播"的另一半来源（引擎侧防重叠已修，
#: 这里把"两个程序实例"这条路也堵死）。
_SINGLE_INSTANCE_PORT = 43157
#: 唤醒请求令牌：第二个实例连上锁端口后发这个 token，要求已有实例恢复主窗口
_WAKE_TOKEN = b"WAKE"
#: 唤醒请求超时（秒）
_WAKE_TIMEOUT = 1.5


class _WakeRelay(QObject):
    """主线程 QObject：把后台监听线程收到的 WAKE 安全投递到 Qt 主线程。

    禁止在子线程里直接调 ``restore_from_tray()``（QWidget 不是线程安全的）。
    ``QMetaObject.invokeMethod(..., QueuedConnection)`` 会把 ``_emit_woken``
    排到本对象所属线程（创建它的主线程）的事件队列，信号再在主线程发出。
    """

    woken = Signal()

    def request(self) -> None:
        """任意线程可调用：排队投递一次唤醒信号。"""
        QMetaObject.invokeMethod(
            self, "_emit_woken", Qt.ConnectionType.QueuedConnection
        )

    @Slot()
    def _emit_woken(self) -> None:
        """在主线程发出唤醒信号（由 ``request`` 排队触发）。"""
        self.woken.emit()


def _wake_existing_instance(timeout: float = _WAKE_TIMEOUT) -> bool:
    """向已持有单实例锁的进程发送 ``WAKE``；成功返回 ``True``。"""
    import socket as _socket

    try:
        with _socket.create_connection(
            ("127.0.0.1", _SINGLE_INSTANCE_PORT), timeout=timeout
        ) as conn:
            conn.settimeout(timeout)
            conn.sendall(_WAKE_TOKEN)
            return True
    except OSError:
        return False


def _start_single_instance_listener(sock, wake_callback) -> None:
    """起守护线程监听 ``WAKE``，收到后通过 ``wake_callback`` 切回主线程唤起窗口。

    ``sock`` 关闭时 ``accept()`` 抛 ``OSError``，线程自然结束，不需要额外停止标志。
    """
    import threading

    def _loop() -> None:
        while True:
            try:
                conn, _addr = sock.accept()
            except OSError:
                return
            try:
                conn.settimeout(_WAKE_TIMEOUT)
                try:
                    data = conn.recv(64)
                except OSError:
                    data = b""
                if data.strip().upper() == _WAKE_TOKEN:
                    wake_callback()
                    try:
                        conn.sendall(b"OK")
                    except OSError:
                        pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    thread = threading.Thread(
        target=_loop, name="seqaudio-single-instance-wake", daemon=True
    )
    thread.start()


#: 允许使用无头自检路由的环境变量开关。
#:
#: 为什么需要这道闸
#: ---------------
#: ``--selftest-file <路径>`` / ``--selftest-scan <路径>`` / ``--selftest-dedup <目录>``
#: / ``--audio-smoke <文件>`` 都是发版验收工具：它们接受**任意路径**、读文件、
#: 在临时目录写结果、``--audio-smoke`` 还会真的打开音频设备出声。
#: 发布版是带 GUI 的 exe，谁能双击运行它，谁就能用这些参数让程序去读任意目录、
#: 探测任意文件、占用声卡 —— 与「播放器」该有的能力边界不符。
#:
#: 因此加一道闸：**冻结环境（打包后）必须显式设置该环境变量**才放行；
#: 源码环境（含 CI 直接跑 .py）不设限，开发与测试照旧。
#: 发版脚本与 ``tools/check_installer.py`` 在自己的进程里 preset 这个变量即可。
_UNSAFE_ROUTES_ENV = "SEQAUDIO_ALLOW_SELFTEST"

#: 走那道路由的参数（按出现顺序匹配）
_HEADLESS_ROUTES = (
    "--selftest",
    "--selftest-file",
    "--selftest-scan",
    "--selftest-dedup",
    "--audio-smoke",
)


def _frozen() -> bool:
    """当前是否运行在打包后的冻结环境里。"""
    return bool(getattr(sys, "frozen", False) or "__compiled__" in globals())


def _headless_allowed() -> bool:
    """无头自检路由是否放行。

    源码环境放行；冻结环境必须显式声明（见 :data:`_UNSAFE_ROUTES_ENV`）。
    """
    if not _frozen():
        return True
    return str(os.environ.get(_UNSAFE_ROUTES_ENV, "")).strip().lower() in _ASIO_OFF_TEXT


def _pick_target(args: list[str], flag: str) -> str:
    """取出 ``--flag <路径>`` 里的路径；缺失或为空返回空串。

    旧写法 ``args[index + 1]`` 在 ``--flag`` 是最后一个参数时会抛 IndexError，
    在 ``--flag --other`` 时会把下一个开关当成路径（于是去扫一个叫
    ``--other`` 的目录，报一句莫名其妙的"目录不存在"）。
    """
    try:
        index = args.index(flag)
    except ValueError:
        return ""
    if index + 1 >= len(args):
        return ""
    candidate = args[index + 1]
    return "" if str(candidate).startswith("--") else candidate


def _acquire_single_instance():
    """绑定本机回环端口做单实例锁；拿不到说明已有实例在跑，返回 None。"""
    import socket as _socket

    sock = _socket.socket(_socket.AF_INET, _socket.SOCK_STREAM)
    try:
        sock.bind(("127.0.0.1", _SINGLE_INSTANCE_PORT))
        sock.listen(1)
        return sock
    except OSError:
        try:
            sock.close()
        except OSError:
            pass
        return None


def main(argv: list[str] | None = None) -> int:
    """进程入口：分发无头路由或启动 GUI，并对启动期异常做纯标准库兜底。

    ``--windowed`` 下导入失败 / Qt 平台插件失败不会有任何 stderr 承接，用户
    看到的就是「双击没反应」。最外层兜底只处理两类异常：

    1. ``_install_excepthook`` 安装**之前**的失败：写 ``startup_error.log`` +
       原生 ``MessageBoxW``，返回 1；
    2. GUI 异常钩子安装之后的失败：直接 ``raise``，交给已装好的 Qt 钩子统一
       写正常日志并弹一次说明框，避免重复弹窗与重复写日志。
    """
    try:
        return _run_main(argv)
    except KeyboardInterrupt:
        raise
    except BaseException as exc:  # noqa: BLE001 - 启动兜底必须接住一切
        if _GUI_EXCEPTHOOK_INSTALLED:
            raise
        _report_startup_failure(exc)
        return 1


def _run_main(argv: list[str] | None = None) -> int:
    """实际启动流程（异常兜底见 :func:`main`）。"""
    args = list(argv if argv is not None else sys.argv)

    if any(flag in args for flag in _HEADLESS_ROUTES) and not _headless_allowed():
        # 不弹窗、不走 GUI：这段可能在无桌面的自动化里跑，弹窗会卡死
        print(
            f"无头自检路由已禁用。发布版如需使用，请设置环境变量 "
            f"{_UNSAFE_ROUTES_ENV}=1 后重试。",
            file=sys.stderr,
        )
        return 2

    if "--selftest" in args:
        return _selftest()
    if "--audio-smoke" in args:
        target = _pick_target(args, "--audio-smoke")
        # 可选的 --mode=shared|exclusive|exclusive_strict（T06 独占冒烟）
        mode = ""
        for token in args:
            if token.startswith("--mode="):
                mode = token.split("=", 1)[1].strip()
        # 可选的 --device=<名称>（默认设备不支持 WASAPI 双声道时指定一台）
        device = ""
        for token in args:
            if token.startswith("--device="):
                device = token.split("=", 1)[1].strip()
        return _audio_smoke(target, mode=mode, device=device)
    if "--selftest-file" in args:
        return _selftest_file(_pick_target(args, "--selftest-file"))
    if "--selftest-scan" in args:
        return _selftest_scan(_pick_target(args, "--selftest-scan"))
    if "--selftest-dedup" in args:
        return _selftest_dedup(_pick_target(args, "--selftest-dedup"))
    if "--uninstall" in args:
        setup_logging()
        return _uninstall_flow(
            silent="--silent" in args,
            keep_data="--purge" not in args,
        )

    setup_logging()
    log.info("启动 %s v%s", APP_NAME, __version__)

    # 单实例（PRD FR-SYS-005 简版）：拿到锁才继续；无头参数（selftest/smoke）
    # 在前面已 return，不受锁影响。拿不到锁时先发 WAKE 唤起已有实例（常见于
    # 主窗口收缩到托盘、托盘图标又被折叠的场景），失败才退回提示框。
    _instance_lock = _acquire_single_instance()
    if _instance_lock is None:
        if _wake_existing_instance():
            log.info("已唤醒已有实例，本实例退出")
            return 0
        app = create_app(argv)
        QMessageBox.information(
            None,
            APP_NAME,
            "音序管家已经在运行了。\n请在已打开的窗口里操作（两个实例同时播放会叠音）。",
        )
        log.info("已有实例在运行，本实例退出")
        return 0
    app = create_app(argv)
    _install_excepthook(app)

    settings = Settings.load()
    # 语言要在任何窗口（免责声明/主窗口）出现前生效，否则首屏会残留上一次语言
    from .ui import i18n

    i18n.set_locale(getattr(settings, "language", "zh_CN") or "zh_CN")
    _apply_density()
    # 免责声明/首个窗口出现前就套用用户选择的字体与主题
    fonts.configure(settings.ui_font, settings.mono_font, settings.font_scale)
    app.setFont(fonts.ui_font(13))
    app.setStyleSheet(theme.apply_theme(settings.theme))

    if not DisclaimerDialog.is_accepted(settings.accepted_disclaimer):
        dialog = DisclaimerDialog()
        if dialog.exec() != DisclaimerDialog.Accepted:
            log.info("用户未同意条款，退出")
            return 0
        settings.accepted_disclaimer = DisclaimerDialog.acceptance_stamp()
        settings.save()

    window = MainWindow(settings)
    window.show()
    # 排到事件循环里再弹：此刻窗口刚 show，直接 exec() 一个 QMessageBox 会在
    # 主窗口完成首帧布局之前抢走焦点 —— 离屏/远程会话下表现成对话框跑到窗口
    # 后面的观感。singleShot(0) 让它排在首帧之后，用户先看到窗口再看到询问。
    from PySide6.QtCore import QTimer

    QTimer.singleShot(0, window.resume_unfinished_task)
    # 已有实例监听 WAKE：子线程只做 accept/recv，经主线程 _WakeRelay 调用
    # restore_from_tray()，保证 show()/raise_()/activateWindow() 都在主线程执行。
    relay = _WakeRelay()
    relay.woken.connect(window.restore_from_tray)
    _start_single_instance_listener(_instance_lock, relay.request)
    return app.exec()
